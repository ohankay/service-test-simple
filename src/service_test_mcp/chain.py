"""Chained requests: a value from one response goes into the next request, and so on.

* ``extract`` on send_request takes values from the response and names them::

      {"token": "access_token"}                               a field of the body (same paths as assertions)
      {"session": "Envelope.Body.LoginResponse.LoginResult.SessionKey"}
      {"location": "header Location"}                         a response header
      {"code": "status"}                                      the HTTP status
      {"otp": "regex Code: (\\d{6})"}                         the first group of a regular expression on the raw text

* Templates use them in any later request - URL, headers, query, body, auth - and in assertions::

      {{token}}                 a value taken with extract (or set with the variables tool)
      {{token.part}}            a field inside it, when it is an object
      {{r3.Field.Sub}}          straight from the body of response r3 (r3.status, r3.header.Name, r3.raw too)
      {{last.Field}}            the same from the last response

  A template that is a whole value keeps its type (a number stays a number); inside text it becomes text.
* Cookies a server sets are kept and sent back on later requests to it, like a browser does.

Everything is shown: each result says which values were put into the request and which were taken from the response.
"""

from __future__ import annotations

import json
import re
import threading
from typing import Any, Callable

from requests.cookies import RequestsCookieJar

from .checks import resolve
from .config import ConfigError

_TEMPLATE = re.compile(r"\{\{\s*([A-Za-z_][\w.\-\[\]]*)\s*\}\}")


class Chain:
    def __init__(self) -> None:
        self.variables: dict[str, Any] = {}
        self.cookies = RequestsCookieJar()
        self._lock = threading.Lock()

    def clear(self) -> None:
        with self._lock:
            self.variables.clear()
            self.cookies.clear()

    # -- templates ------------------------------------------------------------------------------------------------
    def render(self, value: Any, responses: Callable[[str], dict[str, Any] | None], used: dict[str, Any]) -> Any:
        """Fill {{...}} recursively; every value put in is recorded in ``used``."""
        if isinstance(value, str):
            whole = _TEMPLATE.fullmatch(value.strip())
            if whole:
                found = self._lookup(whole.group(1), responses)
                used[whole.group(1)] = found
                return found

            def repl(m: re.Match) -> str:
                found = self._lookup(m.group(1), responses)
                used[m.group(1)] = found
                return found if isinstance(found, str) else json.dumps(found, ensure_ascii=False, default=str)
            return _TEMPLATE.sub(repl, value)
        if isinstance(value, dict):
            return {k: self.render(v, responses, used) for k, v in value.items()}
        if isinstance(value, list):
            return [self.render(v, responses, used) for v in value]
        return value

    def _lookup(self, name: str, responses: Callable[[str], dict[str, Any] | None]) -> Any:
        head, _, rest = name.partition(".")
        stored = responses(head) if re.fullmatch(r"r\d+|last", head) else None
        if stored is not None:
            return _from_response(stored, rest, name)
        if head in self.variables:
            if not rest:
                return self.variables[head]
            values = resolve(self.variables[head], rest)
            if not values:
                raise ConfigError(f"'{{{{{name}}}}}': '{rest}' is not in the value of '{head}'")
            return values[0] if len(values) == 1 else values
        known = ", ".join(sorted(self.variables)) or "none yet"
        raise ConfigError(f"'{{{{{name}}}}}' is not known. Variables: {known}. Take values with extract on "
                          "send_request, set them with the variables tool, or use r<N>.<path> / last.<path> for an "
                          "earlier response.")

    # -- extract ---------------------------------------------------------------------------------------------------
    def extract(self, spec: dict[str, str] | None, stored: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        """Take the named values from a response; returns (taken, problems). Taken values become variables."""
        taken: dict[str, Any] = {}
        problems: list[str] = []
        if not spec:
            return taken, problems
        if "response" not in stored:
            return taken, [f"{name}: no response to take it from (the request failed)" for name in spec]
        for name, path in spec.items():
            try:
                taken[str(name)] = _from_response(stored, str(path), str(path), extract=True)
            except ConfigError as exc:
                problems.append(f"{name}: {exc}")
        with self._lock:
            self.variables.update(taken)
        return taken, problems


def _from_response(stored: dict[str, Any], path: str, label: str, extract: bool = False) -> Any:
    response = stored.get("response") or {}
    text = stored.get("text") or ""
    path = path.strip()
    low = path.lower()
    if low == "status":
        return response.get("status")
    if low in ("raw", "text"):
        return text
    m = re.match(r"^(?:header|headers)[ .](.+)$", path, re.IGNORECASE)
    if m:
        headers = {str(k).lower(): v for k, v in (response.get("headers") or {}).items()}
        if m.group(1).strip().lower() not in headers:
            raise ConfigError(f"'{label}': the response has no header '{m.group(1).strip()}'")
        return headers[m.group(1).strip().lower()]
    if extract and low.startswith("regex "):
        try:
            found = re.search(path[6:].strip(), text)
        except re.error as exc:
            raise ConfigError(f"'{label}': invalid pattern: {exc}") from None
        if not found:
            raise ConfigError(f"'{label}': the pattern does not match the response text")
        return found.group(1) if found.groups() else found.group(0)
    body_path = path[5:] if low.startswith("body.") else ("" if low == "body" else path)
    values = resolve(response.get("body"), body_path)
    if not values:
        raise ConfigError(f"'{label}': '{body_path}' is not in the response")
    return values[0] if len(values) == 1 else values
