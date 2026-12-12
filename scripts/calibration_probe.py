"""Small pytest observer loaded only in disposable calibration containers."""

import json
import os
import sys


_outcomes = {}
_errors = []
_deselected = 0
_evidence = {}


def _environment():
    import pytest
    from workspace_evidence import fingerprint
    return fingerprint([os.environ["ROUTER_ENVIRONMENT_ID"], sys.executable, sys.version,
                        os.getcwd(), pytest.__version__, [os.environ.get(k) for k in
                        ("PYTHONPATH", "PYTEST_ADDOPTS", "PYTEST_PLUGINS", "VIRTUAL_ENV", "CONDA_PREFIX")]])


def pytest_sessionstart(session):
    _outcomes.clear()
    _errors.clear()
    global _deselected
    _deselected = 0
    _evidence.clear()
    if os.environ.get("ROUTER_ENVIRONMENT_ID") and os.environ.get("ROUTER_ATTEMPT_ID"):
        from workspace_evidence import snapshot
        workspace = snapshot(os.environ["ROUTER_REPO"])
        _evidence.update(calibration_id=os.environ["ROUTER_ATTEMPT_ID"], session=os.environ.get("ROUTER_SESSION"),
                         attempt=os.environ.get("ROUTER_ATTEMPT"), environment_id=os.environ["ROUTER_ENVIRONMENT_ID"],
                         environment_version=_environment(), version_start=workspace["version"],
                         failure_ids={}, duplicate_phase=False)
        if os.environ.get("ROUTER_REPAIR_TARGETS") or os.environ.get("ROUTER_PROBE_CONFLICTS") == "1":
            from repair_probe import attach
            attach(session, _evidence, workspace)


def pytest_deselected(items):
    global _deselected
    _deselected += len(items)


def pytest_collectreport(report):
    if report.failed:
        _errors.append(report.nodeid)


def pytest_runtest_logreport(report):
    item = _outcomes.setdefault(report.nodeid, {})
    if _evidence:
        if report.when in item:
            _evidence["duplicate_phase"] = True
        if report.failed and report.when == "call":
            from workspace_evidence import fingerprint
            crash = getattr(report.longrepr, "reprcrash", None)
            if crash is not None:
                _evidence["failure_ids"][report.nodeid] = fingerprint(
                    [report.nodeid, str(crash.path), crash.lineno, str(crash.message)])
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
    if _evidence:
        from workspace_evidence import snapshot, test_selection
        record.update(_evidence, version_end=snapshot(os.environ["ROUTER_REPO"])["version"],
                      environment_end=_environment(), selection_version=test_selection(session))
    with open(os.environ["ROUTER_TEST_LOG"], "a", encoding="utf-8") as out:
        out.write(json.dumps(record, separators=(",", ":")) + "\n")
