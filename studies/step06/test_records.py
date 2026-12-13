import json
from pathlib import Path

import pytest

from .observations import command_kind, describe, digest, index, matching_preview
from .records import metered, nano, price


def test_price_categories_include_reasoning_once_and_reject_partial_usage():
    bill = dict(prompt_tokens=100, uncached_tokens=51, cached_tokens=29, cache_write_tokens=20,
                cache_write_12h_tokens=8, completion_tokens=7, reasoning_tokens=6, estimate=.00001239)
    assert price(bill)["nano"] == 51*100 + 29*10 + 12*125 + 8*250 + 7*500
    for k in ("prompt_tokens", "cached_tokens", "estimate", "completion_tokens"):
        with pytest.raises(ValueError):
            price(dict(bill, **{k: bill[k]+1}))
    with pytest.raises(ValueError):
        price(dict(bill, reasoning_tokens=8))
    with pytest.raises(ValueError):
        nano(.0000000004)


def test_failed_receipt_kept_unpriced():
    attempt = dict(http_status=400, outcome="error")
    assert metered(dict(status_code=400, estimated_cost_usd=None), attempt) == {"nano": None}
    with pytest.raises(ValueError):
        metered(dict(status_code=400, estimated_cost_usd=0), attempt)
    with pytest.raises(ValueError):
        index([{"calibration_id": "same"}]*2)


@pytest.mark.parametrize("cmd, expected", [
    ("git diff -- pkg/file_a.py lib/b-1.py > patch.txt", "export"),
    ("cd /testbed && cat patch.txt; git status --short", "preview_status"),
    ("cat patch.txt", "preview"),
    ("cat patch.txt && do_more", "other"),
    ("git diff -- a.py > patch.txt && cat patch.txt", "other"),
    ("git diff -- ../a.py > patch.txt", "other"),
    ("git diff -- a.py && grep foo b.py > patch.txt", "other"),
    ("git diff -- *.py > patch.txt", "other"),
    ("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT && cat patch.txt", "submit"),
])
def test_narrow_command_whitelist(cmd, expected):
    assert command_kind(cmd) == expected


def test_preview_equality_rejects_extra_patch_hunks_and_empty_predictions():
    patch = "diff --git a/x b/x\n@@ -1 +1 @@\n-a\n+b\n"
    raw = patch+" M x\n?? patch.txt\n"
    assert matching_preview(raw, patch, "preview_status")
    assert matching_preview(patch, patch, "preview")
    assert not matching_preview(raw, patch, "preview")
    assert not matching_preview(raw, "", "preview_status")
    assert not matching_preview(patch+"@@ next @@\n", patch, "preview_status")
    assert not matching_preview(patch+patch, patch, "preview_status")


def sample(folder: Path, commands):
    msgs, attempts, actions = [], [], []
    for i, cmd in enumerate(commands):
        key = f"r{i}"
        fn = {"name": "bash", "arguments": json.dumps({"command": cmd})}
        msgs.append(dict(role="assistant", tool_calls=[dict(id=key, function=fn)],
                         extra=dict(calibration_id=key)))
        msgs.append(dict(role="tool", tool_call_id=key, content="ok", extra=dict(raw_output="ok", returncode=0)))
        attempts.append(dict(calibration_id=key, outcome="action"))
        actions.append(dict(calibration_id=key, command_sha256=digest(cmd), submitted=False, exit_code=0,
                            observation_sha256=digest(json.dumps("ok"))))
    trajectory = folder/"trajectory.json"
    trajectory.write_text(json.dumps(dict(messages=msgs)))
    (folder/"actions.jsonl").write_text("\n".join(map(json.dumps, actions)))
    return trajectory, attempts


def test_signature_window_ignores_transport_ids_and_checks_bound_outputs(tmp_path):
    trajectory, attempts = sample(tmp_path, ["view", "view", "view"] + list(map(str, range(20))) + ["view"])
    items = describe(tmp_path, trajectory, attempts, "", validate_observation=True)["items"]
    assert [s["loop"] for s in items[:3]] == [False, False, True]
    assert items[2]["same_output"] and not items[2]["literal_repeat"] and not items[-1]["loop"]
    trajectory.write_text(trajectory.read_text().replace('"raw_output": "ok"', '"raw_output": "bad"', 1))
    with pytest.raises(ValueError, match="Observation hash"):
        describe(tmp_path, trajectory, attempts, "", validate_observation=True)
