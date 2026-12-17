"""MCP server: an AI agent sends requests to any API or service through it and lets it evaluate assertions.

Tools:
* ``send_request``     one HTTP request (REST, SOAP, anything over HTTP) - what went out, what came back, and the
                       result of every assertion given with it
* ``assert_response``  assertions on a response received earlier (by its response_id, default the last one)
* ``check_connection`` where the way to an address breaks: DNS, proxy, TCP, TLS, HTTP
* ``variables``        the values chained requests use ({{name}}) and the cookies kept between requests

Assertions are evaluated here, in the MCP server, deterministically; the agent only gets their results.
stdio for VS Code, or streamable HTTP for other agents.
"""

from __future__ import annotations

import difflib
import json
import logging
import re
import threading
import traceback
from collections import OrderedDict
from typing import Any, Callable

import anyio
from mcp.server.fastmcp import FastMCP
from mcp.types import TextContent, ToolAnnotations

from . import checks, client, connection, trace
from .chain import Chain
from .config import ConfigError, env_setting
from .normalize import json_ready

log = logging.getLogger("service_test_mcp")

INSTRUCTIONS = """\
Tools to send requests to APIs and services (REST, SOAP, anything over HTTP) and to check their responses. Never use
a terminal, PowerShell, curl or Invoke-WebRequest for these calls - use these tools.
- send_request(method, url, headers, query, json_body | text_body | form, auth, assertions): sends one request and
  returns the request as it went out, the response (status, headers, body, duration) and a response_id. A SOAP call
  is a POST with the envelope as text_body; XML responses are turned into fields (namespaces dropped).
- Assertions are lines evaluated by the server (not by you): status = 200 | status < 400 | duration < 2 s |
  header Content-Type contains json | body contains X | Field = value | count List >= 1 | X is not empty |
  X matches ^TR | X between a and b | X contains y | X exists | X missing | for each LIST: A <= B.
  Paths are field names joined with dots; lists are walked automatically.
  Give them with send_request(assertions=[...]) or later with assert_response(assertions, response_id).
  Every assertion comes back with check, passed, expected, actual: report each one, not only the overall result.
- Chained requests (a value of one response goes into the next request): give send_request extract={"name": path}
  (a body path, "header Name", "status" or "regex <pattern>"), then write {{name}} in any later request or
  assertion; {{r1.Field}} / {{last.Field}} read an earlier response directly. Cookies are kept between requests.
  variables() shows / sets / clears the values and cookies. Results show variables_used and extracted.
- Nothing is hidden: passwords, tokens and headers are shown as they were sent and received.
- When a request fails: show the 'problem' line, the error 'phase', the cause 'chain' and 'likely_causes', and the
  trace_file path - never only "an error occurred". Timeouts / connection errors -> check_connection(url).
- A long result is shortened (the response body first); the complete request and response are in trace_file.
"""

class _Server(FastMCP):
    """FastMCP that refuses parameters a tool does not have (they would otherwise be dropped without a word, e.g.
    'body' instead of 'json_body') and takes a single assertion line given as text instead of a list."""

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        tool = self._tool_manager.get_tool(name)
        if tool is not None and isinstance(arguments, dict):
            known = list((tool.parameters or {}).get("properties") or {})
            unknown = [k for k in arguments if k not in known]
            if unknown:
                hints = {k: difflib.get_close_matches(k, known, n=2, cutoff=0.4) or None for k in unknown}
                if "body" in hints:
                    hints["body"] = ["json_body", "text_body", "form"]
                error = {"success": False, "error": {
                    "type": "UnknownParameter",
                    "message": f"{name} has no parameter {', '.join(repr(k) for k in unknown)}; nothing was sent",
                    "did_you_mean": {k: v for k, v in hints.items() if v}, "parameters": known}}
                return [TextContent(type="text", text=json.dumps(error, ensure_ascii=False))]
            if isinstance(arguments.get("assertions"), str):
                arguments = {**arguments, "assertions": [arguments["assertions"]]}
        return await super().call_tool(name, arguments)


mcp = _Server("service-test-simple", instructions=INSTRUCTIONS)
RESULT_LIMIT = int(env_setting("STM_RESULT_CHARS", "STM_SONUC_SINIR", "8000") or 8000)
KEPT_RESPONSES = 100
READ = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
CALL = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True)

_lock = threading.Lock()
_responses: "OrderedDict[str, dict[str, Any]]" = OrderedDict()   # response_id -> what came back (real values)
_counter = [0]
_chain = Chain()                  # variables taken with extract, and the cookies servers set


def reset() -> None:
    """Forget the responses, variables and cookies of this server (tests)."""
    _chain.clear()
    with _lock:
        _responses.clear()
        _counter[0] = 0


def _keep(stored: dict[str, Any]) -> str:
    with _lock:
        _counter[0] += 1
        rid = f"r{_counter[0]}"
        _responses[rid] = stored
        while len(_responses) > KEPT_RESPONSES:
            _responses.popitem(last=False)
        return rid


def _response(rid: str) -> dict[str, Any] | None:
    with _lock:
        if rid == "last":
            return _responses[next(reversed(_responses))] if _responses else None
        return _responses.get(rid)


def _render(value: Any, used: dict[str, Any]) -> Any:
    return _chain.render(value, _response, used)


_NEAR_TEMPLATE = re.compile(r"\$\{\s*([A-Za-z_][\w.\-\[\]]*)\s*\}|(?<![{])\{\s*([A-Za-z_][\w.\-\[\]]*)\s*\}(?![}])")


def _template_warnings(value: Any) -> list[str]:
    """Variables written as {name} or ${name} instead of {{name}}: they would go out as plain text."""
    found: list[str] = []

    def walk(v: Any) -> None:
        if isinstance(v, str):
            for m in _NEAR_TEMPLATE.finditer(v):
                name = m.group(1) or m.group(2)
                head = name.split(".", 1)[0]
                if head in _chain.variables or re.fullmatch(r"r\d+|last", head):
                    text = f"'{m.group(0)}' went out as plain text; write {{{{{name}}}}} to put in the value"
                    if text not in found:
                        found.append(text)
        elif isinstance(v, dict):
            for item in v.values():
                walk(item)
        elif isinstance(v, list):
            for item in v:
                walk(item)
    walk(value)
    return found


def _target(stored: dict[str, Any]) -> dict[str, Any]:
    response = stored.get("response") or {}
    return {**response, "text": stored.get("text") or ""}


def _view(obj: Any) -> Any:
    return json_ready(obj)


def _size(obj: Any) -> int:
    return len(json.dumps(json_ready(obj), ensure_ascii=False, default=str))


def _assertion_block(lines: list[str] | None, stored: dict[str, Any], short: bool = True) -> dict[str, Any]:
    if not lines:
        return {}
    if "response" not in stored:
        return {"assertions": [{"check": str(x), "passed": False, "actual": None,
                                "message": "no response to check: the request failed"} for x in lines],
                "assertion_summary": {"total": len(lines), "passed": 0, "failed": len(lines)}, "result": "failed"}
    records = checks.run([str(x) for x in lines], _target(stored))
    if short:                              # the result for the agent; the trace file keeps the whole values
        for r in records:
            r["actual"] = trace.shorten(r.get("actual"), 300)
    counts = checks.summary(records)
    return {"assertions": records, "assertion_summary": counts, "result": "failed" if counts["failed"] else "passed"}


def _problem(out: dict[str, Any]) -> str | None:
    if out.get("error"):
        e = out["error"]
        return f"no response: {e.get('phase')} [{e.get('kind')}]"
    if out.get("extract_problems"):
        return "could not take from the response - " + "; ".join(out["extract_problems"])
    failed = [a for a in out.get("assertions") or [] if not a["passed"]]
    if failed:
        a = failed[0]
        return (f"{len(failed)} of {len(out['assertions'])} assertions failed; first: {a['check']} (expected "
                f"{a.get('expected')}, actual {json.dumps(json_ready(a.get('actual')), ensure_ascii=False)[:200]})"
                + (f" - {a['message']}" if a.get("message") else ""))
    return None


def _fit(out: dict[str, Any]) -> dict[str, Any]:
    """Within the limit: the response body is shortened first (in shape), then the headers; never the assertions."""
    for limit in (4000, 1500, 500, 150):
        if _size(out) <= RESULT_LIMIT:
            break
        if isinstance(out.get("response"), dict):
            out["response"]["body"] = trace.shorten(out["response"].get("body"), limit)
            out["body_note"] = "The response body is shortened here; the whole of it is in trace_file."
        if isinstance(out.get("request"), dict):
            out["request"]["body"] = trace.shorten(out["request"].get("body"), limit)
    if _size(out) > RESULT_LIMIT:
        for side in ("request", "response"):
            if isinstance(out.get(side), dict):
                out[side].pop("headers", None)
        out["body_note"] = "Shortened here (bodies and headers); the complete request and response are in trace_file."
    return out


def _error(exc: BaseException) -> dict[str, Any]:
    if isinstance(exc, (ConfigError, ValueError)):
        return {"success": False, "error": {"type": type(exc).__name__, "message": str(exc)}}
    log.debug("tool error", exc_info=exc)
    return {"success": False, "error": {
        "type": type(exc).__name__, "message": str(exc)[:3000], "chain": trace.cause_chain(exc),
        # unexpected: where it happened in the server code, so nothing is a black box
        "location": [f"{f.filename.replace(chr(92), '/').rsplit('/service_test_mcp/', 1)[-1]}:{f.lineno} {f.name}: "
                     f"{(f.line or '').strip()[:120]}" for f in traceback.extract_tb(exc.__traceback__)[-8:]]}}


async def _call(fn: Callable[[], dict[str, Any]]) -> str:
    def guarded() -> Any:
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - reported to the model as a structured error
            return _view(_error(exc))

    result = await anyio.to_thread.run_sync(guarded)
    return json.dumps(json_ready(result), ensure_ascii=False, default=str, separators=(",", ":"))


# -- tools ----------------------------------------------------------------------------------------------------------
@mcp.tool(annotations=CALL, structured_output=False)
async def send_request(method: str, url: str, headers: dict[str, Any] | None = None,
                       query: dict[str, Any] | None = None, json_body: Any = None, text_body: str | None = None,
                       form: dict[str, Any] | None = None, auth: dict[str, Any] | None = None,
                       assertions: list[str] | None = None, timeout_s: float | None = None,
                       proxy: str | None = None, verify_tls: bool | str | None = None,
                       follow_redirects: bool = True, extract: dict[str, str] | None = None) -> str:
    """Send one HTTP request to any API or service and get back exactly what went out and what came back.

    method: GET, POST, PUT, PATCH, DELETE, HEAD, OPTIONS. url: the full address (http/https).
    Body: json_body (any JSON value), text_body (raw text, e.g. a SOAP envelope - Content-Type text/xml is set
    when it starts with '<' and no Content-Type is given) or form (form fields). query: query string parameters.
    auth: {"type": "basic", "user": .., "password": ..} | {"type": "bearer", "token": ..} |
    {"type": "api_key", "header": "X-Api-Key", "value": ..} | {"type": "ntlm", "user": "DOMAIN\\\\u", "password": ..}
    | {"type": "windows"} (the logged-on Windows user).
    assertions: lines the server evaluates on the response, e.g. ["status = 200", "count Items >= 1"].
    Chained requests: extract takes values from this response and names them, e.g. {"token": "access_token",
    "session": "Envelope.Body.LoginResponse.LoginResult.SessionKey", "next": "header Location",
    "code": "regex Code: (\\d+)"}; later requests (and assertions) use them as {{token}} anywhere - URL, headers,
    query, body, auth. {{r1.Field}} / {{last.Field}} take a value straight from an earlier response. Cookies the
    server sets are sent back on later requests. The result shows the values put in (variables_used) and taken
    (extracted).
    timeout_s (default 30), proxy (an address, "none" = direct, "auto" = like the browser), verify_tls
    (true / false / CA bundle path) override the server's defaults for this request.
    Returns response_id (for assert_response), request, response (status, reason, headers, body, duration_ms),
    or error (kind, phase, chain, likely_causes); assertions with assertion_summary and result; trace_file."""
    def run() -> dict[str, Any]:
        used: dict[str, Any] = {}
        r_url, r_headers, r_query, r_json, r_text, r_form, r_auth, r_assertions = _render(
            [url, headers, query, json_body, text_body, form, auth, assertions], used)
        warnings = _template_warnings([r_url, r_headers, r_query, r_json, r_text, r_form, r_auth])
        stored = client.send(method, r_url, r_headers, r_query, r_json, r_text, r_form, r_auth, timeout_s, proxy,
                             verify_tls, follow_redirects, cookies=_chain.cookies)
        out: dict[str, Any] = {"success": "response" in stored, "response_id": _keep(stored)}
        if warnings:
            out["warnings"] = warnings
        if used:
            out["variables_used"] = used
        taken, problems = _chain.extract(extract, stored)
        if taken:
            out["extracted"] = taken
        if problems:
            out["extract_problems"] = problems
        out.update(_assertion_block(r_assertions, stored))
        for key in ("request", "response", "error"):
            if key in stored:
                out[key] = stored[key]
        problem = _problem(out)
        head = {k: out[k] for k in ("success", "result") if k in out}
        if problem:
            head["problem"] = problem
        if warnings:
            head["warnings"] = warnings
        out = {**head, **out}
        # the trace file: everything, nothing shortened - the assertions with their whole values, the raw response
        record = _view({**out, **_assertion_block(r_assertions, stored, short=False)})
        if "response" in record:
            record["response"]["raw"] = stored.get("text")
        path = trace.write_file(record, f"{(method or 'GET').upper()}-{trace.short_url(str(url)).rsplit('/', 1)[-1]}")
        if path:
            out["trace_file"] = path
        return _fit(_view(out))
    return await _call(run)


@mcp.tool(annotations=READ, structured_output=False)
async def assert_response(assertions: list[str], response_id: str | None = None) -> str:
    """Evaluate assertions on a response received earlier with send_request (response_id; default: the last one).
    Lines such as "status = 200", "duration < 2 s", "header Content-Type contains json", "Field = value",
    "count List >= 1", "for each List: A <= B". Every assertion comes back with check, passed, expected, actual."""
    def run() -> dict[str, Any]:
        if not assertions:
            raise ValueError("give at least one assertion, e.g. [\"status = 200\"]")
        with _lock:
            if not _responses:
                raise ValueError("no response yet: send a request with send_request first")
            rid = response_id or next(reversed(_responses))
            stored = _responses.get(rid)
        if stored is None:
            raise ValueError(f"no response '{rid}' (the last {KEPT_RESPONSES} responses are kept)")
        used: dict[str, Any] = {}
        lines = _render(list(assertions), used)
        out: dict[str, Any] = {"success": True, "response_id": rid,
                               "request": f"{stored['request']['method']} {stored['request']['url']}",
                               "status": (stored.get("response") or {}).get("status")}
        if used:
            out["variables_used"] = used
        out.update(_assertion_block(lines, stored))
        problem = _problem(out)
        head = {k: out[k] for k in ("success", "result") if k in out}
        if problem:
            head["problem"] = problem
        out = {**head, **out}
        path = trace.write_file(_view({**out, **_assertion_block(lines, stored, short=False)}),
                                f"assert-{rid}")
        if path:
            out["trace_file"] = path
        return _view(out)
    return await _call(run)


@mcp.tool(annotations=READ, structured_output=False)
async def check_connection(url: str, proxy: str | None = None, verify_tls: bool | str | None = None,
                           timeout_s: float | None = None) -> str:
    """Connection diagnosis when a request times out or cannot connect. Tries every route to the address - the one
    requests use now, direct, and the proxy Windows / the browser would use (PAC) - each step by step (DNS, TCP,
    TLS, one HTTP GET) with timings. 'routes' shows which works, 'suggestion' what to change. Sends no business
    request."""
    def run() -> dict[str, Any]:
        result = connection.check(url, proxy, verify_tls, timeout_s)
        path = trace.write_file(_view(result), "check_connection")
        return _view({"success": result["success"], **connection.summary(result), "details_file": path})
    return await _call(run)


@mcp.tool(annotations=CALL, structured_output=False)
async def variables(set: dict[str, Any] | None = None, clear: bool = False) -> str:
    """The values chained requests use: those taken with extract, those set here, and the cookies servers set.
    set = {"name": value} adds or changes variables (e.g. a base address, a customer number) for {{name}};
    clear = true forgets every variable and cookie (a fresh start for a new flow)."""
    def run() -> dict[str, Any]:
        if clear:
            _chain.clear()
        if set:
            _chain.variables.update(set)
        cookies = [{"name": c.name, "value": c.value, "domain": c.domain, "path": c.path} for c in _chain.cookies]
        with _lock:
            responses = [{"response_id": rid, "request": f"{s['request']['method']} {s['request']['url']}",
                          "status": (s.get("response") or {}).get("status")} for rid, s in _responses.items()]
        return _view({"success": True, "variables": dict(_chain.variables), "cookies": cookies,
                      "responses": responses[-20:]})
    return await _call(run)


TOOL_NAMES = ("send_request", "assert_response", "check_connection", "variables")


def run_stdio() -> None:
    mcp.run("stdio")


def run_http(host: str, port: int, token: str | None) -> None:
    """Streamable HTTP transport (endpoint /mcp) for agents outside VS Code. Bearer token required if set."""
    import uvicorn
    from mcp.server.transport_security import TransportSecuritySettings

    local = host in ("127.0.0.1", "localhost", "::1")
    if not local:
        if not token:
            raise SystemExit("Listening on a non-local address needs a token: set STM_HTTP_TOKEN (clients send "
                             "'Authorization: Bearer <token>').")
        # Remote clients use the machine's name in the Host header; the bearer token protects the endpoint.
        mcp.settings.transport_security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    mcp.settings.host, mcp.settings.port = host, port
    app = mcp.streamable_http_app()
    if token:
        inner = app

        async def guarded(scope, receive, send):  # type: ignore[no-untyped-def]
            if scope["type"] == "http":
                headers = dict(scope.get("headers") or [])
                if headers.get(b"authorization", b"").decode() != f"Bearer {token}":
                    await send({"type": "http.response.start", "status": 401,
                                "headers": [(b"content-type", b"application/json")]})
                    await send({"type": "http.response.body", "body": b'{"error":"unauthorized"}'})
                    return
            await inner(scope, receive, send)

        app = guarded  # type: ignore[assignment]
    uvicorn.run(app, host=host, port=port, log_level="warning")

