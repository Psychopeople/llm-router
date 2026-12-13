import pytest

from .analysis import annotate, sensitivity, summarize


def record(*actions, uid="u1", change=None, passed=True, cohort="main"):
    events = [
        dict(action=k, step=i, nano=1000, prompt=7, cached=5, output=1, reasoning=0, success=True,
             timeout=False, reads_preview=False, submitted=k == "submit", test_signal=k == "check",
             changed=i == change, patch_review=True, visible_patch=True, raw_patch=True, action_ms=1)
        for i, k in enumerate(actions, 1)
    ]
    return dict(calls=events, issue=uid, id=uid, passed=passed, cohort=cohort, group="test",
                status="Submitted" if "submit" in actions else "LimitsExceeded")


def test_preview_is_one_call_not_the_whole_submit_sequence():
    r = annotate(record("check", "export", "preview_status", "submit"))
    result = summarize([r])
    assert result["share"] == 25
    assert sum(x["nano"] for x in result["buckets"].values()) == 4000
    assert result["tags"]["terminal_pair"]["calls"] == 2
    assert result["tags"]["terminal_triple"]["calls"] == 3
    assert result["tags"]["strict_preview"]["calls"] == 1
    assert result["tags"]["after_pass_stable"]["calls"] == 3


def test_preview_followed_by_edit_does_not_authorize_auto_submit():
    r = record("check", "export", "preview", "other", "export", "preview", "submit", change=4)
    r["calls"][2].update(raw_patch=False, visible_patch=False)
    r["calls"][5].update(visible_patch=False, patch_review=False)
    stats = summarize([annotate(r)])["tags"]
    assert stats["prefetch"]["calls"] == 2
    assert stats["first_prefetch"]["calls"] == stats["edit_after_preview"]["calls"] == 1
    assert stats["pass_then_edit"]["runs"] == stats["truncated"]["runs"] == 1
    assert "strict_preview" not in stats and "after_pass_stable" not in stats


def test_prior_pattern_keeps_the_double_read_separate_from_pure_exports():
    r = record("check", "other", "preview", "submit")
    r["calls"][2]["same_seen"] = 2
    result = summarize([annotate(r)])["tags"]
    assert result["prior_pattern"]["calls"] == 3
    assert result["prior_read"]["calls"] == result["same_preview"]["calls"] == 1
    assert "prefetch" not in result


def test_missing_or_combined_export_does_not_create_savings():
    a = record("other", "preview", "submit")
    b = record("export", uid="u2")
    c = record("export", "request_error", uid="u3")
    c["calls"][1] = dict(action="request_error", nano=None)
    stats = summarize(list(map(annotate, [a, b, c])))
    assert stats["total"]["calls"] == 6 and stats["total"]["unknown"] == 1
    assert "prefetch" not in stats["tags"]
    assert stats["tags"]["no_matching_read"]["calls"] == 2


def test_bootstrap_preserves_task_and_rejects_missing_prices():
    a = annotate(record("export", "preview"))
    b = annotate(record("other", uid="u2"))
    copies = [a, dict(a, id="other_arm"), b]
    res = sensitivity(copies, 20)
    assert sum(res["strata"]) == 2
    assert res["estimates"]["prefetch"]["equal_issue"] == 25
    assert res["estimates"]["prefetch"]["leave_one"] == [0, 50]
    a["calls"][0]["nano"] = None
    with pytest.raises(ValueError, match="Unknown primary cost"):
        sensitivity(copies, 20)
