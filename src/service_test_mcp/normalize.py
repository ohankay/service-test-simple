"""JSON helpers: numbers with a fraction stay ``Decimal`` (no float rounding in assertions), dates become ISO-8601
strings, bytes base64, and everything else something JSON can carry."""

from __future__ import annotations

import base64
import datetime as _dt
import json
from collections.abc import Mapping
from decimal import Decimal
from typing import Any


def normalize(obj: Any) -> Any:
    if obj is None or isinstance(obj, (bool, int, str, Decimal)):
        return obj
    if isinstance(obj, float):
        return Decimal(repr(obj))
    if isinstance(obj, (_dt.datetime, _dt.date, _dt.time)):
        return obj.isoformat()
    if isinstance(obj, _dt.timedelta):
        return str(obj)
    if isinstance(obj, (bytes, bytearray)):
        return base64.b64encode(bytes(obj)).decode("ascii")
    if isinstance(obj, Mapping):
        return {str(k): normalize(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [normalize(v) for v in obj]
    return str(obj)


def _decimal_out(d: Decimal) -> Any:
    if d == d.to_integral_value() and abs(d) < Decimal(10) ** 15 and "E" not in str(d):
        return int(d)
    f = float(d)
    return f if Decimal(repr(f)) == d else str(d)


def json_ready(obj: Any) -> Any:
    """Copy safe for json.dumps: Decimals become numbers when exact, strings otherwise."""
    if isinstance(obj, Decimal):
        return _decimal_out(obj)
    if isinstance(obj, dict):
        return {k: json_ready(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [json_ready(v) for v in obj]
    return obj


def parse_json_text(text: str) -> Any:
    return json.loads(text, parse_float=Decimal)


def dumps(obj: Any) -> str:
    return json.dumps(json_ready(obj), ensure_ascii=False, default=str, separators=(",", ":"))
