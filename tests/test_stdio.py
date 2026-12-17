"""The server as VS Code and agents see it: over stdio, over HTTP with a token, and from the standalone agent."""

from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from service_test_mcp.server import TOOL_NAMES

from .conftest import clean_env, free_port


async def _session(env, fn):
    params = StdioServerParameters(command=sys.executable, args=["-m", "service_test_mcp"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return await fn(session)


async def _call(session, name, **args):
    res = await session.call_tool(name, args)
    return json.loads(res.content[0].text)


def test_tools_over_stdio(tmp_path, base):
    async def scenario(s):
        tools = (await s.list_tools()).tools
        assert {t.name for t in tools} == set(TOOL_NAMES)
        # one copy of each result: no outputSchema / structuredContent
        assert all(t.outputSchema is None for t in tools)
        by = {t.name: t for t in tools}
        assert by["assert_response"].annotations.readOnlyHint is True
        assert by["send_request"].annotations.openWorldHint is True
        raw = await s.call_tool("send_request", {"method": "GET", "url": f"{base}/api/",
                                                 "assertions": ["status = 200"]})
        assert raw.structuredContent is None and len(raw.content) == 1
        res = json.loads(raw.content[0].text)
        assert res["result"] == "passed" and res["response_id"] == "r1"
        res = await _call(s, "send_request", method="POST", url=f"{base}/api/auth/token",
                          json_body={"username": "demo", "password": "Demo123!"},
                          assertions=["status = 200", "access_token is not empty"])
        assert res["result"] == "passed" and res["request"]["body"]["password"] == "Demo123!"
        res = await _call(s, "assert_response", assertions=["token_type = Basic"])
        assert res["result"] == "failed" and res["assertions"][0]["actual"] == "Bearer"
    env = clean_env(STM_HOME=str(tmp_path))
    asyncio.run(_session(env, scenario))


def test_http_transport_with_token(tmp_path, base):
    from service_test_mcp.agent.core import AgentConfig, mcp_session
    from service_test_mcp.agent.llm import LLMConfig

    port = free_port()
    proc = subprocess.Popen([sys.executable, "-m", "service_test_mcp", "--transport", "http", "--port", str(port)],
                            env=clean_env(STM_HOME=str(tmp_path), STM_HTTP_TOKEN="t0ken-123"),
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        import httpx

        assert httpx.post(f"http://127.0.0.1:{port}/mcp", json={}).status_code == 401

        async def go():
            cfg = AgentConfig(llm=LLMConfig(base_url="http://unused", model="x"),
                              mcp_url=f"http://127.0.0.1:{port}/mcp", mcp_token="t0ken-123")
            async with mcp_session(cfg) as s:
                res = await _call(s, "send_request", method="GET", url=f"{base}/api/", assertions=["status = 200"])
                assert res["result"] == "passed"
        asyncio.run(go())
    finally:
        proc.terminate()
        proc.wait(10)


class _FakeLLM(BaseHTTPRequestHandler):
    """An OpenAI-compatible LLM that calls send_request once and then reports the assertions."""
    calls: list = []
    base = ""

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        _FakeLLM.calls.append(body)
        last = body["messages"][-1]
        if last["role"] == "user":
            msg = {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "send_request", "arguments": json.dumps(
                    {"method": "POST", "url": f"{_FakeLLM.base}/api/auth/token",
                     "json_body": {"username": "demo", "password": "Demo123!"},
                     "assertions": ["status = 200", "token_type = Bearer"]})}}]}
        else:
            result = json.loads(last["content"])
            lines = [f"{a['check']}: {'PASS' if a['passed'] else 'FAIL'}" for a in result["assertions"]]
            msg = {"role": "assistant", "content": "; ".join(lines)}
        data = json.dumps({"choices": [{"message": msg}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def test_standalone_agent(tmp_path, base):
    import argparse

    from service_test_mcp.agent.cli import build_config
    from service_test_mcp.agent.core import run_prompts

    _FakeLLM.base = base
    llm = ThreadingHTTPServer(("127.0.0.1", 0), _FakeLLM)
    threading.Thread(target=llm.serve_forever, daemon=True).start()
    args = argparse.Namespace(base_url=f"http://127.0.0.1:{llm.server_port}/v1", model="fake", api_key_env=None,
                              system_prompt=None, temperature=0.0, mcp_url=None, max_steps=5)
    cfg = build_config(args)
    cfg.server_env = clean_env(STM_HOME=str(tmp_path))
    events = []
    answers = asyncio.run(run_prompts(cfg, ["demo login'ini test et"], lambda k, d: events.append(k)))
    llm.shutdown()
    assert answers == ["status = 200: PASS; token_type = Bearer: PASS"]
    assert "tool_call" in events and "tool_result" in events
    first = _FakeLLM.calls[0]
    assert {t["function"]["name"] for t in first["tools"]} == set(TOOL_NAMES)
    assert "send_request" in first["messages"][0]["content"]               # shared agent instructions


def test_agent_files_are_in_sync_with_the_prompt_source():
    import importlib.util

    root = Path(__file__).resolve().parent.parent
    spec = importlib.util.spec_from_file_location("sync_agent_files", root / "scripts" / "sync_agent_files.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for target in mod.TARGETS:
        assert target.read_text(encoding="utf-8") == mod.render(), \
            f"{target.name} is stale: run python scripts/sync_agent_files.py"
