"""Small pytest observer loaded only in disposable calibration containers."""

import json
import os
import sys


_outcomes = {}
_errors = []
_deselected = 0


def pytest_sessionstart(session):
    _outcomes.clear()
    _errors.clear()
    global _deselected
    _deselected = 0


def pytest_deselected(items):
    global _deselected
    _deselected += len(items)


def pytest_collectreport(report):
    if report.failed:
        _errors.append(report.nodeid)


def pytest_runtest_logreport(report):
    item = _outcomes.setdefault(report.nodeid, {})
    item[report.when] = report.outcome


def pytest_sessionfinish(session, exitstatus):
    record = {
        "step": os.environ.get("ROUTER_STEP"),
        "python": sys.executable,
        "cwd": os.getcwd(),
        "exit_code": int(exitstatus),
        "selected": session.testscollected,
        "deselected": _deselected,
        "collection_errors": _errors,
        "executed": sum("call" in phases for phases in _outcomes.values()),
        "outcomes": _outcomes,
    }
    with open(os.environ["ROUTER_TEST_LOG"], "a", encoding="utf-8") as out:
        out.write(json.dumps(record, separators=(",", ":")) + "\n")
