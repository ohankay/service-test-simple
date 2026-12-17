"""Mistakes a weak model driving the MCP makes: none may pass by accident, none may be dropped without a word."""

from __future__ import annotations

import asyncio
import json

import pytest

from service_test_mcp import checks, server

from .conftest import call
from .test_requests import echo  # noqa: F401 - fixture

BODY = {"Success": True, "Results": [], "Nothing": None, "LoginType": 10,
        "Groups": [], "Pages": [{"On": True, "Msg": None}, {"On": True, "Msg": "x"}]}
RESPONSE = {"status": 200, "duration_ms": 120, "headers": {}, "text": json.dumps(BODY), "body": BODY}


@pytest.mark.parametrize("line,ok", [
    # a misspelled field never passes
    ("count NoSuchList = 0", False), ("count NoSuchList < 1", False), ("NoSuchField is empty", False),
    ("count Pages.NoSuch = 0", False), ("Pages[5].On exists", False),
    # ... but a field that is there and empty does
    ("count Results = 0", True), ("Results is empty", True), ("Results = []", True), ("Results != []", False),
    ("Results is not empty", False), ("count Groups.Accounts = 0", True), ("Nothing is empty", True),
    ("NoSuchField missing", True),
    # '==' is '='
    ("status == 200", True), ("Success == True", True), ("count Results == 0", True), ("LoginType == 11", False),
    # quoted values
    ('Success = "true"', True), ("Success = 'false'", False), ("LoginType = '10'", True),
])
def test_weak_model_lines(line, ok):
    record = checks.run([line], RESPONSE)[0]
    assert record["passed"] is ok, record


def test_missing_fields_say_so():
    count, empty, compare = checks.run(["count NoSuchList = 0", "NoSuchField is empty", "Results = 5"], RESPONSE)
    assert "'NoSuchList' is not in the response" in count["message"] and "not counted as 0" in count["message"]
    assert "write 'NoSuchField missing'" in empty["message"]
    assert compare["actual"] == [] and "is an empty list" in compare["message"]
    nested = checks.run(["count Pages.NoSuch.Items >= 1"], RESPONSE)[0]
    assert "'Pages.NoSuch.Items' is not in the response (there is no 'Pages.NoSuch')" in nested["message"]


def _tool(name, args):
    content = asyncio.run(server.mcp.call_tool(name, args))
    return json.loads(content[0].text)


def test_unknown_parameter_is_refused(echo):  # noqa: F811
    res = _tool("send_request", {"method": "POST", "url": f"{echo}/echo", "body": {"a": 1}})
    assert res["success"] is False and res["error"]["type"] == "UnknownParameter"
    assert res["error"]["did_you_mean"]["body"] == ["json_body", "text_body", "form"]
    assert "nothing was sent" in res["error"]["message"]


def test_one_assertion_as_text(echo):  # noqa: F811
    res = _tool("send_request", {"method": "GET", "url": f"{echo}/echo", "assertions": "status = 200"})
    assert res["result"] == "passed" and res["assertions"][0]["check"] == "status = 200"


def test_single_brace_variables_are_flagged(echo):  # noqa: F811
    server.reset()
    call(server.variables(set={"session": "abc"}))
    res = call(server.send_request("POST", f"{echo}/echo", json_body={"Key": "{session}", "Other": "${session}",
                                                                       "Json": "{notAVariable}"}))
    assert res["warnings"] == ["'{session}' went out as plain text; write {{session}} to put in the value",
                               "'${session}' went out as plain text; write {{session}} to put in the value"]
    res = call(server.send_request("POST", f"{echo}/echo", json_body={"Key": "{{session}}"}))
    assert "warnings" not in res and res["variables_used"] == {"session": "abc"}


def test_timeout_must_be_positive(echo):  # noqa: F811
    for bad in (0, -5):
        res = call(server.send_request("GET", f"{echo}/echo", timeout_s=bad))
        assert res["success"] is False and "timeout_s must be more than 0" in res["error"]["message"]


def test_assert_response_needs_assertions(echo):  # noqa: F811
    call(server.send_request("GET", f"{echo}/echo"))
    res = call(server.assert_response([]))
    assert res["success"] is False and "at least one assertion" in res["error"]["message"]
