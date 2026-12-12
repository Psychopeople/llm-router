from pathlib import Path

import pytest

from training.effort_pilot.export import recost
from training.effort_pilot.grade import report_for
from training.effort_pilot.prepare import sha, write


def test_cost_counts_cache_subsets_once():
    event = dict(prompt_tokens=30, cached_tokens=10, cache_write_tokens=15, cache_write_12h_tokens=3,
                 uncached_tokens=5, completion_tokens=11, reasoning_tokens=8)
    assert recost(event) == pytest.approx((.5 + .1 + 1.5 + .75 + 5.5) / 1e6)
    with pytest.raises(ValueError):
        recost(dict(event, cache_write_12h_tokens=16))
    with pytest.raises(ValueError):
        recost(dict(event, prompt_tokens=29))


def test_resolved_false_is_distinct_from_harness_failure(tmp_path: Path):
    arm = tmp_path / "candidate"
    d = arm / "logs/run_evaluation/test/candidate/t"
    d.mkdir(parents=True)
    (d / "patch.diff").write_bytes(b"patch")
    report = {"t": dict(resolved=False, patch_successfully_applied=True, infra_failure=False,
              tests_status=dict(FAIL_TO_PASS=dict(success=[], failure=["target"]),
                                PASS_TO_PASS=dict(success=["control"], failure=[])))}
    write(d / "report.json", report)
    write(arm / "evaluation.json", dict(submitted_ids=["t"], completed_ids=["t"], resolved_ids=[]))
    assert report_for(arm, "test", "t", sha(b"patch"))["resolved"] == 0
    with pytest.raises(ValueError):
        report_for(arm, "test", "t", sha(b"other"))
    report["t"]["infra_failure"] = True
    (d / "report.json").unlink()
    write(d / "report.json", report)
    with pytest.raises(ValueError):
        report_for(arm, "test", "t", sha(b"patch"))
