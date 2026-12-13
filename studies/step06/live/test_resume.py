import json

import pytest

from .resume import interrupted


def test_only_manual_selection_of_transport_failure(tmp_path):
    example = dict(calibration_id="id", outcome="error", error_class="InternalServerError")
    (tmp_path/"attempts.jsonl").write_text(json.dumps(example))
    (tmp_path/"prediction.json").write_text('{"model_patch": ""}')
    end = {"messages": [{"extra": {"error": "RemoteProtocolError"}}]}
    (tmp_path/(tmp_path.name+".traj.json")).write_text(json.dumps(end))
    assert interrupted(tmp_path, []) is None
    assert interrupted(tmp_path, ["id"]) == "id"
    for key, val in [("outcome", "action"), ("estimate", 0.04), ("error_class", "other")]:
        (tmp_path/"attempts.jsonl").write_text(json.dumps({**example, key: val}))
        with pytest.raises(ValueError):
            interrupted(tmp_path, ["id"])


def test_chain_uses_fresh_output_and_keeps_all_logs(tmp_path):
    from .resume import pending
    keys = ["a"*32, "b"*32]
    source = tmp_path
    for key in keys:
        path = source/"runs"/"base"/"task"
        path.mkdir(parents=True)
        (path/"result.json").write_text("{}")
        (path/"attempts.jsonl").write_text(json.dumps(
            dict(calibration_id=key, outcome="error", error_class="InternalServerError")))
        (path/"prediction.json").write_text('{"model_patch": ""}')
        (path/"task.traj.json").write_text('{"messages": ["RemoteProtocolError"]}')
        source = tmp_path/"recovery"/key
    used = set()
    assert pending(tmp_path, "base", "task", keys, used) == source
    assert used == set(keys)
    assert not source.exists()
    assert pending(tmp_path, "base", "task", keys[:1], set()) is None
    (source/"runs"/"base"/"task").mkdir(parents=True)
    with pytest.raises(ValueError, match="Pending action"):
        pending(tmp_path, "base", "task", keys, set())
