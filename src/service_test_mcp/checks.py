"""Assertions: short lines that the MCP server evaluates against a response, deterministically.

One assertion is one line::

    status = 200                                  HTTP status (also: status < 400, status between 200 and 299)
    duration < 2 s                                response time (also: ms)
    header Content-Type contains json             a response header (name case-insensitive)
    body contains Success                         the raw response text
    Success = true                                a field of the body (JSON, or XML turned into fields)
    count AccountGroups.Accounts >= 1             how many values the path has
    Value.CustomerName is not empty
    AccountGroups.Accounts.IBANNumber matches ^TR\\d{24}$
    for each FXRateModelList: CurrencyBid <= CurrencyAsk     a field compared with a field of the same item
    for each Items: Date between 01.10.2026 and 31.10.2026

Paths are field names joined with dots; lists are walked automatically (``AccountGroups.Accounts.IBANNumber`` gives
every IBAN of every group); ``[0]`` picks one item. A body field that is itself called ``status`` or ``duration`` is
written ``body.status``. Without ``for each`` an assertion must hold for every value of the path.

Operators: = != > >= < <= contains, does not contain, matches, is not empty, is empty, exists, missing,
between (x and y). Numbers are compared as numbers and dates as dates (today-7, 28.10.2026, 2026-10-28 ...).
"""

from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

OPERATORS = ("is not empty", "does not contain", "not contains", "contains", "matches", "between",
             ">=", "<=", "!=", "==", "=", ">", "<", "is empty", "does not exist", "exists", "missing")
_CANON = {"not contains": "does not contain", "does not exist": "missing", "==": "="}
_UNARY = ("is not empty", "is empty", "exists", "missing")
_MISSING = object()
_TOKEN = re.compile(r"([^.\[\]]+)|\[(\d+)\]")
_PATH = re.compile(r"[\w.\[\]-]+")
_DAY = re.compile(r"^\s*today\s*(?:([+-])\s*(\d+))?\s*$", re.IGNORECASE)
_DATE_FORMATS = ("%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f",
                 "%d.%m.%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S")
TRUE_WORDS = ("true", "yes", "1")
FALSE_WORDS = ("false", "no", "0")
EXAMPLES = ("'status = 200', 'duration < 2 s', 'header Content-Type contains json', 'count Items >= 1', "
            "'Name is not empty', 'Id = 5', 'Iban matches ^TR', 'for each Items: A <= B', 'X between a and b'")


class CheckError(ValueError):
    pass


@dataclass
class Check:
    text: str
    kind: str                    # status | duration | header | text | value
    path: str | None = None      # body path, or the header name
    op: str | None = None
    right: str | None = None
    count: bool = False          # "count <path>"
    each: str | None = None      # list path of "for each <list>: ..."


# -- paths --------------------------------------------------------------------------------------------------------
def reach(body: Any, path: str) -> list[Any]:
    """Values the path reaches, without opening the last list (an empty list still counts as reached)."""
    current = [body]
    for name, index in _TOKEN.findall(path.strip()):
        nxt: list[Any] = []
        for value in current:
            if index:
                if isinstance(value, list) and int(index) < len(value):
                    nxt.append(value[int(index)])
                continue
            for item in (value if isinstance(value, list) else [value]):
                if isinstance(item, dict) and name in item:
                    nxt.append(item[name])
        current = nxt
    return current


def resolve(body: Any, path: str) -> list[Any]:
    """Dotted path -> every matching value. Lists are flattened on the way; [n] picks an item."""
    if path in ("", "$", "."):
        return [body]
    out: list[Any] = []
    for value in reach(body, path):  # a path that ends on a list means its items
        out.extend(value if isinstance(value, list) else [value])
    return out


def missing_part(body: Any, path: str) -> str | None:
    """The first part of the path that is not in the body ('A.B' when A has no B), or None when the whole path is
    there - also when it ends on (or runs through) an empty list, so it simply has no values."""
    current, walked = [body], ""
    for name, index in _TOKEN.findall(path.strip()):
        if index:
            lists = [v for v in current if isinstance(v, list)]
            nxt = [v[int(index)] for v in lists if int(index) < len(v)]
            walked += f"[{index}]"
            if not nxt:
                return walked if current else None
        else:
            items: list[Any] = []
            for v in current:
                items.extend(v if isinstance(v, list) else [v])
            if not items:
                return None
            nxt = [i[name] for i in items if isinstance(i, dict) and name in i]
            walked = f"{walked}.{name}" if walked else name
            if not nxt:
                return walked
        current = nxt
    return None


def _missing_message(path: str, part: str) -> str:
    where = "" if part == path else f" (there is no '{part}')"
    return f"'{path}' is not in the response{where}"


def _body_path(path: str) -> str:
    """'body' alone is the whole body; 'body.x' is the field x (for fields called status, duration, body ...)."""
    if path.lower() == "body":
        return ""
    return path[5:] if path.lower().startswith("body.") else path


# -- parsing ------------------------------------------------------------------------------------------------------
def parse(line: str) -> Check:
    text = str(line).strip()
    low = text.lower()
    m = re.match(r"^(?:duration|time)\s*(<=|<|>=|>)\s*(\d+(?:[.,]\d+)?)\s*(s|sec|seconds|ms)?$", low)
    if m:
        limit = Decimal(m.group(2).replace(",", "."))
        if m.group(3) in ("s", "sec", "seconds") or m.group(3) is None and limit < 100:
            limit *= 1000
        return Check(text, "duration", op=m.group(1), right=str(limit))
    each = None
    m = re.match(r"^for\s+each\s+([^:]+):\s*(.+)$", text, re.IGNORECASE)
    if m:
        each, text = _body_path(m.group(1).strip()), m.group(2).strip()
    bad_path = None
    for op in OPERATORS:
        pattern = rf"^(.+?)\s+{re.escape(op)}(?:\s+(.+))?$" if op[0].isalpha() else rf"^(.+?)\s*{re.escape(op)}\s*(.*)$"
        m = re.match(pattern, text, re.IGNORECASE)
        if not m:
            continue
        canon = _CANON.get(op, op)
        left, right = m.group(1).strip(), (m.group(2) or "").strip()
        if canon in _UNARY and right:
            continue
        if canon not in _UNARY and not right:
            raise CheckError(f"'{line}': '{canon}' needs a value")
        if canon == "between" and not re.search(r"\s+and\s+", right):
            raise CheckError(f"'{line}': write 'between' as: <field> between <a> and <b>")
        if canon == "matches":
            try:
                re.compile(right)
            except re.error as exc:
                raise CheckError(f"'{line}': invalid pattern: {exc}") from None
        value = right or None
        if not each:
            if left.lower() == "status":
                return Check(str(line).strip(), "status", op=canon, right=value)
            m2 = re.match(r"^header\s+([\w-]+)$", left, re.IGNORECASE)
            if m2:
                return Check(str(line).strip(), "header", path=m2.group(1), op=canon, right=value)
            if left.lower() == "body" and canon in ("contains", "does not contain", "matches", "is empty",
                                                     "is not empty"):
                return Check(str(line).strip(), "text", op=canon, right=value)
        count = False
        m2 = re.match(r"^count\s+(?:of\s+)?(.+)$", left, re.IGNORECASE)
        if m2:
            left, count = m2.group(1).strip(), True
        if not _PATH.fullmatch(left):
            bad_path = left
            continue
        return Check(str(line).strip(), "value", path=_body_path(left), op=canon, right=value, count=count,
                     each=each)
    if bad_path:
        raise CheckError(f"'{line}': '{bad_path}' is not a field path (e.g. AccountGroups.Accounts.IBANNumber)")
    raise CheckError(f"'{line}' is not an assertion. Examples: {EXAMPLES}")


# -- values -------------------------------------------------------------------------------------------------------
def parse_date(value: Any) -> _dt.datetime | None:
    """Any date-like value (today-7, common formats, .NET /Date(ms)/) -> datetime, else None."""
    if isinstance(value, _dt.datetime):
        return value
    if isinstance(value, _dt.date):
        return _dt.datetime(value.year, value.month, value.day)
    if not isinstance(value, str):
        return None
    m = _DAY.match(value)
    if m:
        day = _dt.date.today() + _dt.timedelta(days=int(m.group(2) or 0) * (-1 if m.group(1) == "-" else 1))
        return _dt.datetime(day.year, day.month, day.day)
    text = value.strip()
    m = re.match(r"^/Date\((-?\d+)([+-]\d{4})?\)/$", text)
    if m:
        return _dt.datetime.fromtimestamp(int(m.group(1)) / 1000)
    text = re.sub(r"(Z|[+-]\d{2}:?\d{2})$", "", text)
    for fmt in _DATE_FORMATS:
        try:
            return _dt.datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _number(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return Decimal(str(value).strip().replace(",", ".")) if not isinstance(value, Decimal) else value
    except InvalidOperation:
        return None


def _literal(text: str) -> Any:
    t = text.strip()
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "'\"":
        return t[1:-1]
    if t.lower() in ("true", "yes"):
        return True
    if t.lower() in ("false", "no"):
        return False
    if t.lower() in ("null", "none", "empty"):
        return None
    return t


def _fold(value: Any) -> str:
    """Case-insensitive form that respects Turkish I/ı and İ/i ("HATALI" == "hatalı")."""
    return str(value).replace("I", "ı").replace("İ", "i").lower()


def _compare(left: Any, op: str, right: Any) -> bool:
    if op in ("=", "!="):
        if isinstance(left, bool) and isinstance(right, str) and right.lower() in TRUE_WORDS + FALSE_WORDS:
            right = right.lower() in TRUE_WORDS
        if isinstance(right, bool):
            text = str(left).lower()
            lb = left if isinstance(left, bool) else (True if text in TRUE_WORDS else False if text in FALSE_WORDS
                                                      else None)
            same = lb is right
        elif right is None or left is None:
            same = left is None and right is None
        else:
            ln, rn = _number(left), _number(right)
            if ln is not None and rn is not None:
                same = ln == rn
            else:
                ld, rd = parse_date(left), parse_date(right)
                same = ld == rd if ld and rd else str(left) == str(right)
        return same if op == "=" else not same
    ln, rn = _number(left), _number(right)
    if ln is None or rn is None:
        ld, rd = parse_date(left), parse_date(right)
        if ld is None or rd is None:
            raise CheckError(f"cannot compare: {left!r} {op} {right!r}")
        ln, rn = ld.timestamp(), rd.timestamp()  # type: ignore[assignment]
    return {">": ln > rn, ">=": ln >= rn, "<": ln < rn, "<=": ln <= rn}[op]  # type: ignore[operator]


def _apply(op: str, value: Any, right: Any) -> bool:
    if op == "is not empty":
        return value not in (None, "", [], {}) and not (isinstance(value, str) and not value.strip())
    if op == "is empty":
        return value in (None, "", [], {}) or (isinstance(value, str) and not value.strip())
    if op in ("contains", "does not contain"):
        found = _fold(right) in _fold(value) if not isinstance(value, list) else \
            any(_fold(right) == _fold(v) for v in value)
        return found if op == "contains" else not found
    if op == "matches":
        return re.search(str(right), str(value)) is not None
    if op == "between":
        a, b = re.split(r"\s+and\s+", str(right), maxsplit=1) if isinstance(right, str) else right
        return _compare(value, ">=", _literal(a)) and _compare(value, "<=", _literal(b))
    return _compare(value, op, right)


# -- evaluation ---------------------------------------------------------------------------------------------------
def evaluate(c: Check, response: dict[str, Any]) -> dict[str, Any]:
    """One parsed assertion against a response: {status, headers, body, text, duration_ms}."""
    out: dict[str, Any] = {"check": c.text}
    body = response.get("body")
    try:
        if c.kind == "duration":
            took = response.get("duration_ms")
            out.update(passed=took is not None and _compare(took, c.op or "<", Decimal(c.right or "0")),
                       actual=f"{took} ms")
        elif c.kind in ("status", "header", "text"):
            if c.kind == "status":
                value = response.get("status")
            elif c.kind == "header":
                headers = {str(k).lower(): v for k, v in (response.get("headers") or {}).items()}
                value = headers.get(str(c.path).lower(), _MISSING)
            else:
                value = response.get("text") or ""
            if value is _MISSING:
                out.update(passed=c.op == "missing", actual=None)
            elif c.op in ("exists", "missing"):
                out.update(passed=c.op == "exists", actual=value)
            else:
                right = _literal(c.right) if c.right is not None else None
                out.update(passed=_apply(c.op or "=", value, right), actual=value if c.kind != "text" else
                           (value[:300] + "..." if len(value) > 300 else value))
        elif c.each:
            items = resolve(body, c.each)
            if not items:
                out.update(passed=False, actual=None, message=f"list '{c.each}' is empty or missing")
                return out
            fails = []
            for i, item in enumerate(items):
                left = reach(item, c.path or "")
                lv = left[0] if left else _MISSING
                right: Any = None
                if c.right is not None:
                    side = resolve(item, c.right) if _PATH.fullmatch(c.right) else []
                    right = side[0] if side else _literal(c.right)
                if lv is _MISSING:
                    ok = c.op == "missing"
                elif c.op in ("exists", "missing"):
                    ok = c.op == "exists"
                else:
                    ok = _apply(c.op or "=", lv, right)
                if not ok:
                    fails.append({"index": i, "value": None if lv is _MISSING else lv, "other": right})
            out.update(passed=not fails, actual=f"{len(items)} items" if not fails else fails[:5])
            if fails:
                out["message"] = f"{len(fails)}/{len(items)} items do not match"
        else:
            if c.count:
                part = missing_part(body, c.path or "")
                if part is not None:
                    out.update(passed=False, actual=None, message=_missing_message(c.path or "", part)
                               + " - check the field name; a missing field is not counted as 0")
                    return out
                n = sum(len(v) if isinstance(v, list) else 1 for v in reach(body, c.path or "") if v is not None)
                out.update(passed=_apply(c.op or ">=", n, _literal(c.right or "0")), actual=n)
                return out
            if c.op in ("exists", "missing"):
                reached = [v for v in reach(body, c.path or "") if v is not None]
                out.update(passed=bool(reached) if c.op == "exists" else not reached,
                           actual="exists" if reached else "missing")
                return out
            values = resolve(body, c.path or "")
            if not values:
                part = missing_part(body, c.path or "")
                if part is not None:
                    hint = f" - to check that it is absent write '{c.path} missing'" if c.op == "is empty" else ""
                    out.update(passed=False, actual=None, message=_missing_message(c.path or "", part) + hint)
                    return out
                # the field is there and is an empty list (or the path runs through empty lists)
                if c.op in ("is empty", "is not empty", "does not contain", "contains"):
                    out.update(passed=_apply(c.op, [], c.right), actual=[])
                elif c.op in ("=", "!=") and (c.right or "").replace(" ", "") in ("[]", "{}"):
                    out.update(passed=c.op == "=", actual=[])
                else:
                    out.update(passed=False, actual=[], message=f"'{c.path}' is an empty list - it has no values to "
                                                                 f"compare (use 'count {c.path} >= 1' or "
                                                                 f"'{c.path} is empty')")
                return out
            right = _literal(c.right) if c.right is not None else None
            bad = [v for v in values if not _apply(c.op or "=", v, right)]
            out.update(passed=not bad, actual=values[0] if len(values) == 1 else (values if not bad else bad[:5]))
            if bad and len(values) > 1:
                out["message"] = f"{len(bad)}/{len(values)} values do not match"
    except CheckError as exc:
        out.update(passed=False, message=str(exc))
    return out


def expectation(c: Check) -> str:
    """What the assertion expects, without the field path: '>= 1', 'is not empty', '= 200' ..."""
    if c.kind == "duration":
        return f"{c.op} {c.right} ms"
    base = f"{c.op} {c.right}" if c.right is not None else str(c.op)
    if c.count:
        base = f"count {base}"
    return f"every item of {c.each}: {c.path} {base}" if c.each else base


def run(lines: list[str], response: dict[str, Any]) -> list[dict[str, Any]]:
    """Assertion lines -> one record each: check, passed, expected, actual (and message when it says more)."""
    out = []
    for line in lines:
        try:
            c = parse(line)
            r = evaluate(c, response)
            entry: dict[str, Any] = {"check": r["check"], "passed": r["passed"], "expected": expectation(c),
                                     "actual": r.get("actual")}
        except CheckError as exc:
            r = {"message": str(exc)}
            entry = {"check": str(line), "passed": False, "actual": None}
        if r.get("message"):
            entry["message"] = r["message"]
        out.append(entry)
    return out


def summary(records: list[dict[str, Any]]) -> dict[str, int]:
    failed = sum(1 for r in records if not r["passed"])
    return {"total": len(records), "passed": len(records) - failed, "failed": failed}
