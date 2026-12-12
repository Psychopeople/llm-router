import pytest

from .review import nested_pytest

IID = "pytest-dev__pytest-1"
OUTPUT = """===== test session starts =====
rootdir: /testbed, configfile: pyproject.toml
collected 2 items
---- Captured stdout call ----
===== test session starts =====
rootdir: /tmp/pytest-of-root/pytest-0/test_nested
collected 0 items
==== no tests ran in 0.01s ====
===== short test summary info =====
PASSED testing/test_one.py::test_ok
FAILED testing/test_one.py::test_bad - AssertionError: assert 1 == 2
===== 1 failed, 1 passed in 1.25s =====
"""


def review(root, text=OUTPUT, log="", reason="no_tests_collected", iid=IID):
    (root/"test_output.txt").write_text(text)
    (root/"run_instance.log").write_text(log)
    report = dict(resolved=False,infra_failure=False,tests_status={
        "FAIL_TO_PASS":dict(failure=["testing/test_one.py::test_bad"],success=[]),
        "PASS_TO_PASS":dict(failure=[],success=["testing/test_one.py::test_ok"])})
    return nested_pytest(root, dict(failure_reasons={iid:reason}), report, iid)


def test_require_outer_test_receipts(tmp_path):
    evidence = review(tmp_path)
    assert evidence["child_warnings"] == evidence["outer_collected"] == 2
    assert evidence["outer_failed"] == 1


@pytest.mark.parametrize("src,dst", [
    ("collected 2", "collected 0"), ("collected 2", "collected 3"), ("Captured stdout",""),
    ("1 failed", "1 error"), ("PASSED ", "SKIPPED "), ("::test_bad", "::test_other"),
    ("AssertionError: assert","ImportError:"), ("/tmp/pytest-", "/testbed"),
    ("1.25s", "too long"), ("test_ok", "test_unrelated"),
])
def test_do_not_convert_other_errors(tmp_path,src,dst):
    with pytest.raises(ValueError):
        review(tmp_path,OUTPUT.replace(src,dst))


@pytest.mark.parametrize("parts", [dict(log="no tests ran"),dict(reason="missing_module"),
                                    dict(text=OUTPUT+"collected 0 items"),dict(iid="sympy__sympy-1")])
def test_exceptions_are_scoped(tmp_path,parts):
    with pytest.raises(ValueError):
        review(tmp_path,**parts)


def test_outer_traceback_required_for_truncated_node_ids(tmp_path):
    case = OUTPUT.replace(" - AssertionError: assert 1 == 2","")
    trace = "_____ test_bad _____\nE    AssertionError: assert 1 == 2\n/testbed/testing/test_one.py:98: AssertionError\n"
    good = case.replace("---- Captured stdout call",trace+"---- Captured stdout call")
    assert review(tmp_path,good)["outer_failed"] == 1
    for wrong in (case, good.replace("_____ test_bad", "_____ test_ok"),
                  good.replace("test_one.py:98", "test_two.py:98"),
                  case.replace("rootdir: /tmp",trace+"rootdir: /tmp")):
        with pytest.raises(ValueError):
            review(tmp_path,wrong)
