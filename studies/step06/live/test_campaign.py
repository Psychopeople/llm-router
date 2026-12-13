import pytest

from .audit import lost_reply
from .campaign import cohorts
from .design import ARMS


def test_unknown_is_limited_to_explicit_connection_errors():
    attempt = dict(outcome="error", http_status=500, error_class="InternalServerError")
    progress = dict(outcome="error", changed=False, version="a", previous_version="a")
    messages = ["RemoteProtocolError"]
    assert lost_reply(attempt, progress, messages, "")
    assert not lost_reply(attempt, progress, messages, "patch")
    assert not lost_reply(attempt, progress, ["ReadTimeout"], "")
    for key, value in [("estimate", 0), ("usage", {"input": 1}), ("http_status", 503)]:
        assert not lost_reply({**attempt, key: value}, progress, messages, "")
    assert not lost_reply(attempt, dict(progress, changed=True), messages, "")


def test_supplements_account_separately_and_never_replace_a_valid_limit():
    data = [dict(arm=a, issue=i, iteration=0, transport=0, calls=5, nano=80, unknown=0, status="LimitsExceeded")
            for a in ARMS for i in ("a", "b")]
    data[0].update(unknown=1, transport=1)
    data.append(dict(data[0], iteration=1))
    with pytest.raises(ValueError, match="Missing recovery"):
        cohorts(data)
    data.append(dict(data[0], iteration=2, transport=0, unknown=0, calls=2, nano=170))
    groups, bill = cohorts(data)
    assert [len(groups[k]) for k in ("first", "complete", "intact")] == [8, 8, 4]
    assert sum(r["nano"] for r in groups["complete"] if r["arm"] == "base") == 250
    assert {r["issue"] for r in groups["intact"]} == {"b"}
    assert bill["base"] == dict(total_nano=410, interrupted_nano=160, requests=17, unknown=2, extra_episodes=2)
