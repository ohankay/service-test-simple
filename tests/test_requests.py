"""send_request / assert_response / check_connection: what the agent gets back from the MCP server."""

from __future__ import annotations

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from service_test_mcp import server

from .conftest import call, free_port, silent_server

SOAP_LOGIN = ('<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>'
              '<Login xmlns="http://tempuri.org/"><kullaniciAdi>demo</kullaniciAdi><sifre>Demo123!'
              '</sifre></Login></s:Body></s:Envelope>')


class _Echo(BaseHTTPRequestHandler):
    """Answers with what it received: method, path, query, headers, body."""

    def log_message(self, *a):
        pass

    def _answer(self):
        parts = urlsplit(self.path)
        if parts.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/echo?moved=1")
            self.end_headers()
            return
        if parts.path == "/big":
            data = json.dumps({"Items": [{"Id": i, "Text": "x" * 200} for i in range(400)]}).encode()
        else:
            length = int(self.headers.get("Content-Length") or 0)
            data = json.dumps({"method": self.command, "path": parts.path, "query": parse_qs(parts.query),
                               "headers": dict(self.headers),
                               "body": self.rfile.read(length).decode() if length else None}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_DELETE = _answer


@pytest.fixture(scope="module")
def echo():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Echo)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_rest_flow_with_assertions(base):
    r = call(server.send_request("POST", f"{base}/api/auth/token",
                                 json_body={"username": "demo", "password": "Demo123!"},
                                 assertions=["status = 200", "token_type = Bearer", "expires_in > 0"]))
    assert list(r)[:2] == ["success", "result"] and r["result"] == "passed"
    assert r["assertion_summary"] == {"total": 3, "passed": 3, "failed": 0}
    assert r["request"]["body"]["password"] == "Demo123!"                     # nothing is hidden
    token = r["response"]["body"]["access_token"]
    r = call(server.send_request("GET", f"{base}/api/hesaplar/1000001-1", auth={"type": "bearer", "token": token},
                                 assertions=["status = 200", "durum = AKTIF", "count hareketler >= 5",
                                             "bakiye between 1000 and 2000"]))
    assert r["result"] == "failed" and r["success"] is True
    assert r["problem"].startswith("1 of 4 assertions failed; first: count hareketler >= 5 (expected count >= 5, "
                                   "actual 2)")
    assert [a["passed"] for a in r["assertions"]] == [True, True, False, True]
    assert r["request"]["headers"]["Authorization"] == f"Bearer {token}"
    # later assertions on the same response, by id or the last one
    later = call(server.assert_response(["count hareketler = 2", "header Content-Type contains json"]))
    assert later["result"] == "passed" and later["response_id"] == r["response_id"]
    first = call(server.assert_response(["status = 200"], response_id="r1"))
    assert first["request"].startswith("POST ") and first["result"] == "passed"
    missing = call(server.assert_response(["status = 200"], response_id="r99"))
    assert missing["success"] is False and "no response 'r99'" in missing["error"]["message"]


def test_soap_request_and_xml_fields(base):
    r = call(server.send_request("POST", f"{base}/HesapServisi.svc", text_body=SOAP_LOGIN,
                                 headers={"SOAPAction": "http://tempuri.org/IHesapServisi/Login"},
                                 assertions=["status = 200", "Envelope.Body.LoginResponse.LoginResult.Basarili = true",
                                             "Envelope.Body.LoginResponse.LoginResult.Token is not empty",
                                             "body contains MusteriNo"]))
    assert r["result"] == "passed", r
    assert r["request"]["headers"]["Content-Type"] == "text/xml; charset=utf-8"
    assert "<sifre>Demo123!</sifre>" in r["request"]["body"]
    wrong = SOAP_LOGIN.replace("Demo123!", "wrong")
    r = call(server.send_request("POST", f"{base}/HesapServisi.svc", text_body=wrong,
                                 assertions=["status = 500", "Envelope.Body.Fault.faultcode contains Client"]))
    assert r["result"] == "passed", r


def test_query_form_redirect_and_methods(echo):
    r = call(server.send_request("GET", f"{echo}/echo", query={"from": "2026-10-01", "page": 2},
                                 headers={"X-Trace": "abc"}, assertions=["query.page = 2", "headers.X-Trace = abc"]))
    assert r["result"] == "passed", r
    assert r["request"]["url"].endswith("/echo?from=2026-10-01&page=2")
    r = call(server.send_request("PUT", f"{echo}/echo", form={"a": "1", "b": "x y"},
                                 assertions=["method = PUT", "body.body = a=1&b=x+y"]))
    assert r["result"] == "passed", r
    r = call(server.send_request("GET", f"{echo}/redirect", assertions=["status = 200", "query.moved = 1"]))
    assert r["result"] == "passed" and r["response"]["redirects"] == ["302 /echo?moved=1"]
    r = call(server.send_request("GET", f"{echo}/redirect", follow_redirects=False, assertions=["status = 302"]))
    assert r["result"] == "passed"


def test_auth_is_shown_as_sent(echo):
    r = call(server.send_request("GET", f"{echo}/echo", auth={"type": "basic", "user": "u1", "password": "Pw-12345"},
                                 assertions=["headers.Authorization exists"]))
    sent = "Basic " + base64.b64encode(b"u1:Pw-12345").decode()
    assert r["request"]["headers"]["Authorization"] == sent and r["result"] == "passed"
    r = call(server.send_request("GET", f"{echo}/echo", auth={"type": "api_key", "header": "X-Key", "value": "k-1"},
                                 assertions=["headers.X-Key = k-1"]))
    assert r["request"]["headers"]["X-Key"] == "k-1" and r["result"] == "passed"


def test_host_guard(echo, monkeypatch):
    monkeypatch.setenv("STM_BLOCKED_HOSTS", "127.0.0.*")
    r = call(server.send_request("GET", f"{echo}/echo"))
    assert r["success"] is False and "is blocked" in r["error"]["message"]
    monkeypatch.delenv("STM_BLOCKED_HOSTS")
    monkeypatch.setenv("STM_ALLOWED_HOSTS", "*.example.com")
    r = call(server.send_request("GET", f"{echo}/echo"))
    assert r["success"] is False and "not in STM_ALLOWED_HOSTS" in r["error"]["message"]
    r = call(server.send_request("GET", "ftp://example.com/x"))
    assert r["success"] is False and "not an http(s) address" in r["error"]["message"]


def test_timeout_says_where_it_broke():
    sock = silent_server()
    try:
        r = call(server.send_request("POST", f"http://127.0.0.1:{sock.getsockname()[1]}/login", json_body={"a": 1},
                                     timeout_s=1, proxy="none", assertions=["status = 200"]))
    finally:
        sock.close()
    assert r["success"] is False and r["result"] == "failed"
    assert r["problem"].startswith("no response: connected and the request was sent; "
                                   "the server did not answer in 1.0 s")
    assert r["error"]["kind"] == "ReadTimeout" and r["error"]["likely_causes"] and r["error"]["chain"]
    assert r["assertions"][0]["message"] == "no response to check: the request failed"
    assert r["request"]["body"] == {"a": 1} and r["request"]["timeout_s"] == 1.0
    saved = json.loads(Path(r["trace_file"]).read_text("utf-8"))
    assert saved["error"]["kind"] == "ReadTimeout"


def test_tls_handshake_timeout_is_not_called_a_slow_server():
    sock = silent_server()
    try:
        r = call(server.send_request("GET", f"https://127.0.0.1:{sock.getsockname()[1]}/", timeout_s=1, proxy="none"))
    finally:
        sock.close()
    assert "the TLS handshake did not complete in 1.0 s; the request was never sent" in r["error"]["phase"]


def test_connection_refused():
    r = call(server.send_request("GET", f"http://127.0.0.1:{free_port()}/", proxy="none"))
    assert r["success"] is False and "connection refused" in r["error"]["phase"]


def test_long_responses_fit_and_assertions_stay(echo, monkeypatch):
    monkeypatch.setattr(server, "RESULT_LIMIT", 4000)
    r = call(server.send_request("GET", f"{echo}/big", assertions=["count Items = 400", "Items[399].Id = 399"]))
    assert len(json.dumps(r, ensure_ascii=False)) <= 4000 and r["result"] == "passed"
    assert [a["passed"] for a in r["assertions"]] == [True, True] and "trace_file" in r["body_note"]
    saved = json.loads(Path(r["trace_file"]).read_text("utf-8"))
    assert len(saved["response"]["body"]["Items"]) == 400            # the whole body is in the trace file


def test_check_connection(base):
    r = call(server.check_connection(f"{base}/api/", proxy="none"))
    assert r["success"] and r["result"] == "reachable"
    assert [s["step"] for s in r["routes"][0]["steps"]] == ["DNS", "TCP connection", "HTTP request"]
    assert Path(r["details_file"]).exists()
    r = call(server.check_connection(f"http://127.0.0.1:{free_port()}/", proxy="none"))
    assert not r["success"] and "TCP connection" in r["result"]


def test_check_connection_tries_direct_when_the_proxy_hangs(base, monkeypatch):
    proxy = silent_server()
    for key in ("NO_PROXY", "no_proxy", "HTTPS_PROXY", "https_proxy"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{proxy.getsockname()[1]}")
    try:
        r = call(server.check_connection(f"{base}/api/", timeout_s=1))
    finally:
        proxy.close()
    assert not r["success"] and [route["works"] for route in r["routes"]] == [False, True]
    assert 'proxy="none"' in r["suggestion"]


def test_everything_is_traceable(base, echo):
    """Nothing hidden, nothing lost: the trace file has the request with its password, the raw response, every
    assertion with its whole value; assert_response is written too; old trace files are kept."""
    r = call(server.send_request("POST", f"{base}/HesapServisi.svc", text_body=SOAP_LOGIN,
                                 headers={"SOAPAction": "http://tempuri.org/IHesapServisi/Login"},
                                 assertions=["Envelope.Body.LoginResponse.LoginResult.Token is not empty"]))
    assert "<sifre>Demo123!</sifre>" in r["request"]["body"]
    saved = json.loads(Path(r["trace_file"]).read_text("utf-8"))
    assert "<sifre>Demo123!</sifre>" in saved["request"]["body"]
    assert saved["response"]["raw"].startswith("<s:Envelope") and saved["assertions"][0]["passed"] is True
    big = call(server.send_request("GET", f"{echo}/big", assertions=["Items.Text is not empty"]))
    assert len(json.dumps(big["assertions"][0]["actual"])) < 1000                     # short in the result
    full = json.loads(Path(big["trace_file"]).read_text("utf-8"))
    assert len(full["assertions"][0]["actual"]) == 400                                # whole in the trace file
    later = call(server.assert_response(["status = 200"]))
    assert json.loads(Path(later["trace_file"]).read_text("utf-8"))["assertions"][0]["check"] == "status = 200"
    folder = Path(r["trace_file"]).parent
    for i in range(205):
        (folder / f"00000000-old-{i:03d}.json").write_text("{}", encoding="utf-8")
    call(server.send_request("GET", f"{echo}/echo"))
    assert len(list(folder.glob("00000000-old-*.json"))) == 205                       # nothing is deleted
