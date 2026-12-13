from hashlib import sha256

import pytest

from .api import digest
from .report import summarize
from .session import write


def test_compare_equal_tasks_and_reject_gaps(tmp_path):
    groups = [{"group":"base", "mode":"fixed_medium"}, {"group":"low", "mode":"fixed_low"}]
    case = dict(host="a", issue="iid", image="docker", base_commit="sha")
    spec = dict(experiment_id="x", groups=groups, cases=[case])
    env = dict(image="docker", base_commit="sha")
    write(tmp_path/"experiment.json", spec)
    write(tmp_path/"manifest.json", dict(bridge=dict(spec=digest(spec)), run_id="x", cases={"iid":"unused"}))
    (tmp_path/"pins").mkdir()
    write(tmp_path/"pins/iid.json", dict(case, environment=env, order=["base","low"]))
    for cfg, passed, cost in zip(groups, [False, True], [.02, .01]):
        arm = cfg["group"]
        d = tmp_path/"runs"/arm/"iid"
        (d/"inputs").mkdir(parents=True)
        key, effort = "r"+arm, cfg["mode"][6:]
        write(d/"inputs"/(key+".json"), {"question":"same"})
        write(d/"environment.json", env)
        write(d/"options.json", dict(source="P2", problem="problem", config={}, session=arm,
                                     group_config_hash=digest(cfg)))
        write(d/"requests.jsonl", dict(experiment_id="x", mode=cfg["mode"], group=arm, instance_id="iid",
            session_id=arm, request_id=key, input_hash=digest({"question":"same"}), status="completed",
            upstream_effort=effort, gateway_effort=effort, cost=cost, switched=False, router_ms=.3,
            usage=dict(prompt_tokens=100, completion_tokens=20)))
        write(d/"decisions.jsonl", dict(request_id=key))
        for filename in ("attempts.jsonl", "progress.jsonl"):
            write(d/filename, dict(calibration_id=key))
        data = sha256(b"patch").hexdigest()
        write(d/"prediction.json", dict(model_patch="patch", model_name_or_path=arm, instance_id="iid"))
        write(d/"result.json", dict(session=arm, status="Submitted", cost=cost, model_calls=1,
                                    total_tokens=120, patch_sha256=data, patch_bytes=5))
        log = tmp_path/"evaluation/logs/run_evaluation/job"/arm/"iid"
        log.mkdir(parents=True)
        for filename in ("test_output.txt", "eval.sh", "patch.diff"):
            (log/filename).write_bytes(b"patch")
        write(log/"report.json", {"iid":dict(patch_successfully_applied=True, resolved=passed)})
        (tmp_path/"scores"/arm).mkdir(parents=True)
        write(tmp_path/"scores"/arm/"iid.json", dict(arm=arm, issue="iid", grade_id="job", script=data,
            output=data, status="Submitted", patch_sha256=data, resolved=passed, outcome="passed" if passed else "failed"))
    r = summarize(tmp_path)["summary"]["low"]
    assert r["wins"] == 1 and r["losses"] == 0 and r["savings_pct"] == 50
    assert r["cached_tokens"] is None
    (d/"environment.json").write_text("{}")
    with pytest.raises(ValueError, match="environment"):
        summarize(tmp_path)
    (d/"environment.json").unlink()
    with pytest.raises(FileNotFoundError):
        summarize(tmp_path)
