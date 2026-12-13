"""Interruptions can have a metered response even when the client saw an error."""
import json

import pytest

from ..live.audit import GROUP
from .interruptions import reconcile


def partial(root):
    folder = root / "worker/interrupted/run/P3/issue"
    folder.mkdir(parents=True)
    event = dict(session="s", calibration_id="k", step=1, attempt=1,
                 outcome="error", error_class="InternalServerError")
    for name, row in (("options.json", dict(session="s")), ("progress.jsonl", event),
                      ("attempts.jsonl", event)):
        (folder / name).write_text(json.dumps(row))
    return [dict(host="worker", issue="issue", order=["P2", "P3"])]


def test_connection_loss_before_gateway(tmp_path):
    cases = partial(tmp_path)
    row, = reconcile(tmp_path, cases, {}, {})
    assert row["receipt"] == 0 and row["nano"] == row["sequence"] == ""


def test_response_unseen_by_worker(tmp_path):
    cases = partial(tmp_path)
    receipt = dict(session_id="s", status_code=200, experiment_tag=GROUP, upstream_model="gpt-6-luna",
                   progress_from=None, progress_status="initial", step_index=1, attempt_index=1,
                   prompt_tokens=10, uncached_tokens=10, cached_tokens=0, cache_write_tokens=0,
                   cache_write_12h_tokens=0, completion_tokens=2, reasoning_tokens=0,
                   estimated_cost_usd=0.000002)
    ledger = {"k": receipt}
    row, = reconcile(tmp_path, cases, ledger, {"k": 1})
    assert not ledger and row["receipt"] == 1 and row["nano"] == 2000


def test_cannot_hide_finished_or_scored_predictions(tmp_path):
    cases = partial(tmp_path)
    (tmp_path / "worker/interrupted/run/P3/issue/prediction.json").write_text("{}")
    with pytest.raises(ValueError, match="completed"):
        reconcile(tmp_path, cases, {}, {})
