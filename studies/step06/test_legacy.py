import pytest

from .legacy import align, describe_legacy


def test_legacy_matches_full_usage_not_just_request_count():
    prompt = dict(cache_write_tokens=0, cached_tokens=3, cache_write_tokens_details={"ttl_12h_tokens": 0})
    usage = dict(prompt_tokens=8, completion_tokens=3, prompt_tokens_details=prompt,
                 completion_tokens_details={"reasoning_tokens": 1})
    message = dict(extra=dict(response=dict(usage=usage)))
    r = dict(status_code=200, experiment_tag="m", prompt_tokens=8, completion_tokens=3, cached_tokens=3,
             reasoning_tokens=1)
    failed = dict(status_code=400, experiment_tag="m")
    sessions = {"first": [r, r], "second": [failed, r, dict(r, reasoning_tokens=2)]}
    assert align(sessions, "m", [message, message]) == "first"
    sessions["second"] = [failed, r, r]
    with pytest.raises(ValueError, match="Ambiguous"):
        align(sessions, "m", [message, message])


def test_recovered_second_failure_counted_once_per_run():
    def call(streak):
        return dict(nano=3, old_nano=5, output=1, reasoning=0, streak=streak)
    case = dict(status="Submitted", passed=True, issue="case", missing=1,
                calls=[call(x) for x in (1, 2, 0, 1, 2, 0)])
    out = describe_legacy(dict(legacy=[case]))
    assert out["reached_two"] == out["later_passed"] == 1
    assert out["error_nano"] == 12 and out["error_old_nano"] == 20
    assert out["metered"] == 6 and out["missing"] == 1
