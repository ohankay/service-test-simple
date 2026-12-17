"""Shared fixtures: the local demo services on a free port, a clean environment for every test."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import threading

import pytest


@pytest.fixture(scope="session")
def demo_port():
    from service_test_mcp import demo

    server = demo.start(0)
    yield server.server_port
    server.shutdown()


@pytest.fixture()
def base(demo_port):
    return f"http://127.0.0.1:{demo_port}"


@pytest.fixture(autouse=True)
def _clean(tmp_path, monkeypatch):
    """No STM_* setting leaks in from the machine; traces go to the test's folder; the server forgets everything."""
    from service_test_mcp import server

    for key in [k for k in os.environ if k.startswith("STM_")]:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("STM_HOME", str(tmp_path / "home"))
    server.reset()
    yield
    server.reset()


def clean_env(**extra: str) -> dict[str, str]:
    """Environment for a server started as a subprocess."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("STM_")}
    env.update(extra)
    return env


def call(coro) -> dict:
    return json.loads(asyncio.run(coro))


def silent_server() -> socket.socket:
    """Accepts connections and never answers (timeouts)."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(8)
    held = []
    threading.Thread(target=lambda: [held.append(sock.accept()) for _ in range(8)], daemon=True).start()
    return sock


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port
