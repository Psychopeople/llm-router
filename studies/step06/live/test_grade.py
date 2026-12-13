from types import SimpleNamespace

import pytest

from .grade import check_tests


def test_both_groups_must_match_the_official_spec():
    spec = SimpleNamespace(FAIL_TO_PASS=["new"], PASS_TO_PASS=["old"])
    report = {"resolved": False, "tests_status": {
        "FAIL_TO_PASS": {"success": ["new"], "failure": []},
        "PASS_TO_PASS": {"success": [], "failure": ["old"]}}}
    assert check_tests(spec, report) == {"FAIL_TO_PASS": [1, 1], "PASS_TO_PASS": [0, 1]}
    report["resolved"] = True
    with pytest.raises(ValueError, match="Inconsistent"):
        check_tests(spec, report)
    report["tests_status"]["PASS_TO_PASS"]["failure"] = []
    with pytest.raises(ValueError, match="Missing"):
        check_tests(spec, report)


def test_empty_regression_list_only_when_official_spec_is_empty():
    spec = SimpleNamespace(FAIL_TO_PASS=["fix"], PASS_TO_PASS=[])
    report = {"resolved": True, "tests_status": {
        "FAIL_TO_PASS": {"success": ["fix"], "failure": []},
        "PASS_TO_PASS": {"success": [], "failure": []}}}
    assert check_tests(spec, report)["PASS_TO_PASS"] == [0, 0]
    report["tests_status"]["FAIL_TO_PASS"] = {"success": [], "failure": ["fix"]}
    report["resolved"] = False
    assert check_tests(spec, report)["FAIL_TO_PASS"] == [0, 1]
    spec.PASS_TO_PASS = ["expected"]
    with pytest.raises(ValueError, match="Missing test IDs"):
        check_tests(spec, report)
    spec.PASS_TO_PASS, spec.FAIL_TO_PASS = [], []
    report["tests_status"]["FAIL_TO_PASS"]["failure"] = []
    with pytest.raises(ValueError, match="Missing test IDs"):
        check_tests(spec, report)
