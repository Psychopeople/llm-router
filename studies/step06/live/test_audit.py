import pytest
from .audit import action_details


@pytest.mark.parametrize(("cmd", "value"), [
    ("git diff -- src/a.py > patch.txt", "write"),
    ("cd /testbed && git diff -- a > patch.txt && cat patch.txt", "combined"),
    ("git diff -- src/a > patch.txt; sed -n '1,100p' patch.txt", "combined"),
    ("sed -n '1,200p' patch.txt", "inspect"),
    ("cat patch.txt && git status --short", "inspect"),
    ("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT && cat patch.txt", "submit"),
    ("git diff -- x > patch.txt && cat patch.txt && echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT && cat patch.txt", "combined"),
    ("git diff --stat", "other"),
    ("cat other.txt && git diff -- file.py > patch.txt", "write"),
])
def test_patch_evidence(cmd, value):
    assert action_details(cmd) == value
