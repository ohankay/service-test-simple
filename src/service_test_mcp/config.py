"""Settings - all optional, from environment variables (set them in the "env" of mcp.json).

    STM_HOME              data folder (default %USERPROFILE%\\.service-test-mcp): trace files
    STM_ALLOWED_HOSTS     comma separated host patterns (fnmatch) requests may go to; empty = any host
    STM_BLOCKED_HOSTS     comma separated host patterns requests may never go to (e.g. *.prod.company.local)
    STM_TIMEOUT_S         default timeout of a request (30)
    STM_PROXY             default proxy: an address, "none" (direct) or "auto" (like the browser, Windows PAC);
                          not set = HTTPS_PROXY / the Windows fixed proxy, as Python does
    STM_VERIFY_TLS        true | false | path of a CA bundle (.pem)
    STM_RESULT_CHARS      longest tool result (8000); the complete one is always in the trace file
    STM_TRACE_KEEP        how many trace files to keep (default 0: all of them)
"""

from __future__ import annotations

import fnmatch
import os
from pathlib import Path
from typing import Any


class ConfigError(ValueError):
    pass


def env_setting(name: str, legacy: str | None = None, default: str | None = None) -> str | None:
    """An STM_* setting; ``legacy`` is the name used by earlier versions (still read, so old mcp.json files work).
    An unexpanded VS Code placeholder (${input:...}) counts as not set."""
    for key in (name, legacy):
        value = os.environ.get(key) if key else None
        if value and not (value.startswith("${") and value.endswith("}")):
            return value
    return default


def home_dir() -> Path:
    value = os.environ.get("STM_HOME")
    return Path(value).expanduser() if value else Path.home() / ".service-test-mcp"


def tls_setting(value: Any) -> bool | str:
    """true / false, or the path of a CA bundle (.pem)."""
    if value is None:
        value = env_setting("STM_VERIFY_TLS", default="true")
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("false", "no", "0", "off"):
            return False
        if low in ("true", "yes", "1", "on", ""):
            return True
        return os.path.expanduser(os.path.expandvars(value.strip()))
    return bool(value)


def _patterns(name: str) -> list[str]:
    return [p.strip().lower() for p in (env_setting(name) or "").split(",") if p.strip()]


def check_host(host: str) -> None:
    """STM_ALLOWED_HOSTS / STM_BLOCKED_HOSTS - a guard against sending test traffic where it must not go."""
    host = (host or "").lower()
    blocked = [p for p in _patterns("STM_BLOCKED_HOSTS") if fnmatch.fnmatch(host, p)]
    if blocked:
        raise ConfigError(f"Host '{host}' is blocked (STM_BLOCKED_HOSTS: {blocked[0]}).")
    allowed = _patterns("STM_ALLOWED_HOSTS")
    if allowed and not any(fnmatch.fnmatch(host, p) for p in allowed):
        raise ConfigError(f"Host '{host}' is not in STM_ALLOWED_HOSTS ({', '.join(allowed)}).")
