"""Sends one HTTP request to any API or service and returns exactly what went out and what came back.

* Nothing is hidden: passwords, tokens and every header are shown as they were sent.
* Bodies: ``json_body`` (any JSON value), ``text_body`` (raw text - e.g. a SOAP envelope) or ``form`` (form fields).
* Auth: basic, bearer, api_key, ntlm, windows (the logged-on Windows user, no password).
* Responses: JSON is parsed; XML (SOAP) is turned into fields (namespaces dropped, attributes as ``@name``), so
  assertions use the same paths for both; the raw text is kept for ``body contains ...``.
"""

from __future__ import annotations

import json
import sys
import time
import xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import urlsplit

import requests

from .config import ConfigError, check_host, env_setting, tls_setting
from .normalize import parse_json_text
from .trace import classify

METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
MAX_TEXT = 2_000_000


# -- auth ---------------------------------------------------------------------------------------------------------
class _HeaderAuth(requests.auth.AuthBase):
    def __init__(self, name: str, value: str) -> None:
        self.name, self.value = name, value

    def __call__(self, r: requests.PreparedRequest) -> requests.PreparedRequest:
        r.headers[self.name] = self.value
        return r


def _auth(spec: dict[str, Any] | None) -> Any:
    if not spec:
        return None
    kind = str(spec.get("type") or "").lower()
    if kind == "basic":
        return requests.auth.HTTPBasicAuth(str(spec.get("user") or ""), str(spec.get("password") or ""))
    if kind == "bearer":
        return _HeaderAuth("Authorization", f"Bearer {spec.get('token') or ''}")
    if kind == "api_key":
        return _HeaderAuth(str(spec.get("header") or "X-Api-Key"), str(spec.get("value") or ""))
    if kind == "ntlm":
        from requests_ntlm import HttpNtlmAuth

        return HttpNtlmAuth(str(spec.get("user") or ""), str(spec.get("password") or ""))
    if kind == "windows":
        if sys.platform != "win32":
            raise ConfigError("auth type 'windows' (the logged-on Windows user) works only on Windows; use 'ntlm' "
                              "with user and password elsewhere")
        from requests_negotiate_sspi import HttpNegotiateAuth

        return HttpNegotiateAuth()
    raise ConfigError(f"unknown auth type '{kind}': basic, bearer, api_key, ntlm or windows")


# -- proxy --------------------------------------------------------------------------------------------------------
def _proxy_setup(session: requests.Session, url: str, proxy: str | None) -> str:
    """Returns a short description of where the proxy choice came from."""
    choice = (proxy or env_setting("STM_PROXY") or "").strip()
    if not choice:
        return "system (HTTPS_PROXY / Windows fixed proxy)"
    if choice.lower() in ("none", "direct", "off"):
        session.trust_env = False
        return "none (direct)"
    if choice.lower() == "auto":
        from . import winproxy

        decision = winproxy.decision(url)
        if decision and decision.get("proxies"):
            session.proxies = {"http": decision["proxies"][0], "https": decision["proxies"][0]}
        elif decision and decision.get("route") == "direct":
            session.trust_env = False
        return f"auto (Windows / browser decision: {decision.get('raw') if decision else 'not on Windows'})"
    session.proxies = {"http": choice, "https": choice}
    return "given"


# -- responses ----------------------------------------------------------------------------------------------------
def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def xml_to_fields(element: ET.Element) -> Any:
    children = list(element)
    attrs = {f"@{_local(k)}": v for k, v in element.attrib.items() if not k.startswith("{http://www.w3.org/2000")}
    text = (element.text or "").strip()
    if not children and not attrs:
        return text if text else None
    out: dict[str, Any] = dict(attrs)
    for child in children:
        name = _local(child.tag)
        value = xml_to_fields(child)
        if name in out:
            out[name] = out[name] if isinstance(out[name], list) else [out[name]]
            out[name].append(value)
        else:
            out[name] = value
    if text:
        out["#text"] = text
    return out


def parse_body(text: str, content_type: str) -> Any:
    stripped = text.lstrip()
    if not stripped:
        return None
    if "json" in content_type or stripped[:1] in ("{", "["):
        try:
            return parse_json_text(text)
        except ValueError:
            pass
    if "xml" in content_type or stripped.startswith("<"):
        try:
            root = ET.fromstring(stripped.encode("utf-8"))
            return {_local(root.tag): xml_to_fields(root)}
        except ET.ParseError:
            pass
    return text


# -- sending ------------------------------------------------------------------------------------------------------
def send(method: str, url: str, headers: dict[str, Any] | None = None,
         query: dict[str, Any] | None = None, json_body: Any = None, text_body: str | None = None,
         form: dict[str, Any] | None = None, auth: dict[str, Any] | None = None, timeout_s: float | None = None,
         proxy: str | None = None, verify_tls: Any = None, follow_redirects: bool = True,
         cookies: Any = None) -> dict[str, Any]:
    method = (method or "GET").upper()
    if method not in METHODS:
        raise ConfigError(f"method must be one of {', '.join(METHODS)}")
    if sum(x is not None for x in (json_body, text_body, form)) > 1:
        raise ConfigError("give only one of json_body, text_body, form")
    headers, query = headers or {}, query or {}
    parts = urlsplit(str(url))
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError(f"'{url}' is not an http(s) address")
    check_host(parts.hostname)
    timeout = float(timeout_s if timeout_s is not None else env_setting("STM_TIMEOUT_S", default="30") or 30)
    if timeout <= 0:
        raise ConfigError(f"timeout_s must be more than 0 seconds (got {timeout_s})")
    send_headers = {str(k): str(v) for k, v in headers.items()}
    lower = {k.lower() for k in send_headers}
    data: Any = None
    if json_body is not None:
        data = json.dumps(json_body, ensure_ascii=False, default=str).encode("utf-8")
        if "content-type" not in lower:
            send_headers["Content-Type"] = "application/json; charset=utf-8"
    elif text_body is not None:
        data = str(text_body).encode("utf-8")
        if "content-type" not in lower and str(text_body).lstrip().startswith("<"):
            send_headers["Content-Type"] = "text/xml; charset=utf-8"
    elif form:
        data = {str(k): str(v) for k, v in form.items()}
    session = requests.Session()
    if cookies is not None:                       # kept between requests, like a browser (chained sessions)
        session.cookies = cookies
    try:
        session.verify = tls_setting(verify_tls)
        session.headers.update({"User-Agent": "service-test-mcp"})
        proxy_source = _proxy_setup(session, str(url), proxy)
        prepared = session.prepare_request(requests.Request(method, str(url), params=query or None,
                                                            headers=send_headers or None, data=data,
                                                            auth=_auth(auth)))
        settings = session.merge_environment_settings(prepared.url, {}, None, session.verify, None)
        proxies = settings.get("proxies") or {}
        used_proxy = proxies.get(parts.scheme) or proxies.get("all")
        sent_body = json_body if json_body is not None else (text_body if text_body is not None else form)
        result: dict[str, Any] = {"request": {"method": method, "url": prepared.url,
                                              "headers": dict(prepared.headers), "body": sent_body,
                                              "timeout_s": timeout, "proxy": used_proxy or None,
                                              "proxy_source": proxy_source, "verify_tls": settings.get("verify")}}
        started = time.perf_counter()
        try:
            resp = session.send(prepared, timeout=timeout, allow_redirects=follow_redirects, **settings)
        except Exception as exc:  # noqa: BLE001 - a connection error is a result, not a crash
            detail = classify(exc, prepared.url or str(url), timeout, used_proxy)
            result["error"] = {**detail, "message": str(exc)[:1500]}
            result["duration_ms"] = round((time.perf_counter() - started) * 1000, 1)
            return result
        duration = round((time.perf_counter() - started) * 1000, 1)
        content_type = resp.headers.get("Content-Type", "")
        text = resp.content.decode(resp.encoding or "utf-8", "replace")[:MAX_TEXT] if resp.content else ""
        result["response"] = {"status": resp.status_code, "reason": resp.reason, "headers": dict(resp.headers),
                              "body": parse_body(text, content_type.lower()), "duration_ms": duration}
        if resp.history:
            result["response"]["redirects"] = [f"{r.status_code} {r.headers.get('Location', '')}" for r in resp.history]
        result["text"] = text
        return result
    finally:
        session.close()
