"""The assertion language, evaluated by the server on a response."""

from __future__ import annotations

import pytest

from service_test_mcp import checks

RESPONSE = {"status": 201, "duration_ms": 250, "headers": {"Content-Type": "application/json; charset=utf-8"},
            "text": '{"Success": true, "status": "ACTIVE"}',
            "body": {"Success": True, "status": "ACTIVE", "Name": "IŞIK", "Empty": [],
                     "A": {"L": [{"x": 1, "y": 2, "d": "25.10.2026"}, {"x": 3, "y": 3, "d": "26.10.2026"}]}}}


@pytest.mark.parametrize("line,ok", [
    ("status = 201", True), ("status < 400", True), ("status between 200 and 299", True), ("status = 200", False),
    ("duration < 1 s", True), ("duration < 100 ms", False),
    ("header Content-Type contains json", True), ("header content-type contains xml", False),
    ("header X-Missing missing", True), ("header Content-Type exists", True),
    ("body contains Success", True), ("body does not contain Error", True),
    ("Success = true", True), ("Success = yes", True), ("body.status = ACTIVE", True),
    ("count A.L = 2", True), ("A.L.x >= 1", True), ("A.L.x > 1", False), ("A.L[1].x = 3", True),
    ("for each A.L: x <= y", True), ("for each A.L: x < y", False),
    ("A.L.d between 24.10.2026 and 27.10.2026", True), ("Name contains ışık", True), ("Name matches ^I", True),
    ("Name does not contain xyz", True), ("Empty exists", True), ("count Empty = 0", True), ("Nothing missing", True),
    ("Name is not empty", True), ("Empty is empty", True),
])
def test_assertion_language(line, ok):
    record = checks.run([line], RESPONSE)[0]
    assert record["passed"] is ok, record


@pytest.mark.parametrize("line,why", [("something like this", "is not an assertion"), ("X between 1", "between"),
                                      ("X matches [", "invalid pattern"), ("X >=", "needs a value")])
def test_assertion_errors(line, why):
    with pytest.raises(checks.CheckError, match=why):
        checks.parse(line)
    record = checks.run([line], RESPONSE)[0]                   # reported, never raised to the agent
    assert record["passed"] is False and why in record["message"]


def test_every_record_says_what_was_expected_and_what_came():
    records = checks.run(["status = 200", "count A.L >= 1", "A.L.x = 1", "for each A.L: x < y"], RESPONSE)
    assert records[0] == {"check": "status = 200", "passed": False, "expected": "= 200", "actual": 201}
    assert records[1]["expected"] == "count >= 1" and records[1]["actual"] == 2
    assert records[2]["actual"] == [3] and records[2]["message"] == "1/2 values do not match"
    assert records[3]["actual"] == [{"index": 1, "value": 3, "other": 3}]
    assert checks.summary(records) == {"total": 4, "passed": 1, "failed": 3}


def test_paths_flatten_lists():
    body = {"G": [{"A": [{"n": 1}, {"n": 2}]}, {"A": [{"n": 3}]}]}
    assert checks.resolve(body, "G.A.n") == [1, 2, 3] and checks.resolve(body, "G[1].A[0].n") == [3]
