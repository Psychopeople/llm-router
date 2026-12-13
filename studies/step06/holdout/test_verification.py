from hashlib import sha256
import json

import pytest

from .verification import collect
from ..live.crosscheck import summarize


def test_repeat_is_not_an_extra_trial(tmp_path):
    def emit(job, label):
        path = tmp_path/"worker"/"evaluation/logs/run_evaluation"/job/"tools"/"sample-1"
        path.mkdir(parents=True)
        (path/"patch.diff").write_bytes(b"patch")
        (path/"eval.sh").write_bytes(b"test")
        (path/"test_output.txt").write_bytes(b"CERTIFICATE_VERIFY_FAILED")
        data = {"resolved":False, "failure":[label]}
        (path/"report.json").write_text(json.dumps({"sample-1":data}))
        return summarize(data)

    scores = tmp_path/"worker"/"scores"/"tools"
    scores.mkdir(parents=True)
    (scores/"sample-1.json").write_text(json.dumps(dict(grade_id="primary", issue="sample-1", arm="tools")))
    parsed = {"primary":emit("primary","x")}
    emit("copy","x")
    info = collect(tmp_path, parsed)
    assert info["independently_parsed"] == 1 and info["extra_evaluations"] == 1
    assert info["repeats"][0]["patch"] == sha256(b"patch").hexdigest()
    assert info["certificate_error"] == {"sample-1":["tools"]}
    emit("drift","y")
    with pytest.raises(ValueError, match="Different repeat judgments"):
        collect(tmp_path, parsed)
