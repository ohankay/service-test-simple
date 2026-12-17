"""Chained requests: a value of one response goes into the next request, whose response feeds the one after."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from service_test_mcp import server

from .conftest import call

SOAP = ('<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>{}</s:Body></s:Envelope>')


class _Flow(BaseHTTPRequestHandler):
    """A three-step flow (each step needs a value of the previous response) and a cookie session."""

    def log_message(self, *a):
        pass

    def _json(self, status, data, headers=None):
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        parts = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(parts.query).items()}
        if parts.path == "/start":
            return self._json(200, {"flow": {"id": 41, "next": "/step2"}})
        if parts.path == "/step2":
            ok = q.get("id") == "41"
            return self._json(200 if ok else 400, {"ticket": "T-41-x", "note": "Code: 735901"} if ok else {})
        if parts.path == "/step3":
            ok = self.headers.get("X-Ticket") == "T-41-x" and q.get("code") == "735901"
            return self._json(200 if ok else 400, {"done": ok})
        if parts.path == "/login":
            return self._json(200, {"ok": True}, {"Set-Cookie": "sid=abc123; Path=/"})
        if parts.path == "/me":
            return self._json(200, {"cookie": self.headers.get("Cookie")})
        return self._json(404, {})


@pytest.fixture(scope="module")
def flow():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Flow)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_soap_and_rest_chain(base):
    """SOAP Login -> token -> SOAP GetBakiye -> account number -> REST account detail with the same token."""
    login = ('<Login xmlns="http://tempuri.org/"><kullaniciAdi>demo</kullaniciAdi><sifre>Demo123!</sifre></Login>')
    r = call(server.send_request("POST", f"{base}/HesapServisi.svc", text_body=SOAP.format(login),
                                 extract={"token": "Envelope.Body.LoginResponse.LoginResult.Token",
                                          "customer": "Envelope.Body.LoginResponse.LoginResult.MusteriNo"}))
    assert r["extracted"]["customer"] == "1000001" and len(r["extracted"]["token"]) == 32
    token = r["extracted"]["token"]
    balance = ('<GetBakiye xmlns="http://tempuri.org/"><token>{{token}}</token><musteriNo>{{customer}}</musteriNo>'
               '</GetBakiye>')
    r = call(server.send_request("POST", f"{base}/HesapServisi.svc", text_body=SOAP.format(balance),
                                 extract={"account": "Envelope.Body.GetBakiyeResponse.GetBakiyeResult.Hesaplar.Hesap[0]"
                                                     ".HesapNo"},
                                 assertions=["status = 200", "Envelope.Body.GetBakiyeResponse.GetBakiyeResult"
                                                             ".MusteriNo = {{customer}}"]))
    assert r["result"] == "passed", r
    assert f"<token>{token}</token>" in r["request"]["body"]               # what really went out
    assert r["variables_used"] == {"token": token, "customer": "1000001"}
    assert r["assertions"][1]["check"] == "Envelope.Body.GetBakiyeResponse.GetBakiyeResult.MusteriNo = 1000001"
    r = call(server.send_request("GET", f"{base}/api/hesaplar/{{{{account}}}}", auth={"type": "bearer",
                                                                                      "token": "{{token}}"},
                                 assertions=["status = 200", "hesapNo = {{account}}", "musteri.musteriNo = "
                                             "{{customer}}"]))
    assert r["result"] == "passed", r
    assert r["request"]["url"].endswith("/api/hesaplar/1000001-1")
    assert r["request"]["headers"]["Authorization"] == f"Bearer {token}"


def test_each_response_feeds_the_next(flow):
    r = call(server.send_request("GET", f"{flow}/start", extract={"flow": "flow"}))
    assert r["extracted"] == {"flow": {"id": 41, "next": "/step2"}}
    r = call(server.send_request("GET", f"{flow}{{{{flow.next}}}}", query={"id": "{{flow.id}}"},
                                 extract={"ticket": "ticket", "code": r"regex Code: (\d+)"},
                                 assertions=["status = 200"]))
    assert r["result"] == "passed" and r["extracted"] == {"ticket": "T-41-x", "code": "735901"}
    assert r["request"]["url"].endswith("/step2?id=41")
    r = call(server.send_request("GET", f"{flow}/step3", headers={"X-Ticket": "{{ticket}}"},
                                 query={"code": "{{code}}"}, assertions=["status = 200", "done = true"]))
    assert r["result"] == "passed", r
    # straight from an earlier response, without extract
    r = call(server.send_request("GET", f"{flow}/step2", query={"id": "{{r1.flow.id}}"},
                                 assertions=["ticket = {{r2.ticket}}", "status = {{last.status}}"]))
    assert r["result"] == "passed", r
    # a whole-value template keeps the type
    r = call(server.send_request("GET", f"{flow}/start", extract={"n": "flow.id"}))
    assert isinstance(r["extracted"]["n"], int)


def test_cookies_are_kept_between_requests(flow):
    call(server.send_request("GET", f"{flow}/login"))
    r = call(server.send_request("GET", f"{flow}/me", assertions=["cookie = sid=abc123"]))
    assert r["result"] == "passed" and r["request"]["headers"]["Cookie"] == "sid=abc123"
    v = call(server.variables())
    assert v["cookies"][0]["name"] == "sid" and v["cookies"][0]["value"] == "abc123"
    call(server.variables(clear=True))
    r = call(server.send_request("GET", f"{flow}/me", assertions=["cookie = null"]))
    assert r["result"] == "passed" and "Cookie" not in r["request"]["headers"]


def test_problems_are_said_plainly(flow):
    r = call(server.send_request("GET", f"{flow}/x/{{{{nope}}}}"))
    assert r["success"] is False and "'{{nope}}' is not known" in r["error"]["message"]
    call(server.variables(set={"start": "/start"}))
    r = call(server.send_request("GET", f"{flow}{{{{start}}}}", extract={"missing": "flow.nothing", "id": "flow.id"}))
    assert r["extracted"] == {"id": 41} and r["problem"].startswith("could not take from the response - missing:")
    v = call(server.variables())
    assert v["variables"] == {"start": "/start", "id": 41} and v["responses"][-1]["status"] == 200


def test_trace_file_shows_the_chain(flow):
    call(server.send_request("GET", f"{flow}/start", extract={"flow": "flow"}))
    r = call(server.send_request("GET", f"{flow}/step2", query={"id": "{{flow.id}}"}, extract={"t": "ticket"}))
    saved = json.loads(Path(r["trace_file"]).read_text("utf-8"))
    assert saved["variables_used"] == {"flow.id": 41} and saved["extracted"] == {"t": "T-41-x"}
