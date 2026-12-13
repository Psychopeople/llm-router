import json

import pytest

from .crosscheck import summarize, verify


def test_all_details_including_failed_tests_must_agree(tmp_path):
    d = tmp_path/"host"
    path = d/"scores"/"base"
    path.mkdir(parents=True)
    (path/"id.json").write_text(json.dumps(dict(arm="base", issue="id", grade_id="job")))
    log = d/"evaluation/logs/run_evaluation/job/base/id"
    log.mkdir(parents=True)
    report = dict(resolved=False, tests_status=dict(failure=["one"]))
    (log/"report.json").write_text(json.dumps({"id": report}))
    assert verify(tmp_path, {"job": summarize(report)}) == 1
    report["tests_status"]["failure"] = ["two"]
    with pytest.raises(ValueError):
        verify(tmp_path, {"job": summarize(report)})
    with pytest.raises(ValueError):
        verify(tmp_path, {})
