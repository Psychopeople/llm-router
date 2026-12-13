import pytest

from .analysis import annotate, summarize
from .observations import exploration, family, pattern
from .test_analysis import record


MESSAGE = "bash: line 1: rg: command not found\n"


def search_pair(raw=MESSAGE, query="one"):
    r = record("other", "other")
    first, second = r["calls"]
    info, token = exploration("git status --short && rg -n 'one' | head", raw, 0, None)
    first.update(info, output=3, reasoning=2, nano=2500)
    response, _ = exploration(f"grep -nR '{query}' src", "one\n", 0, token)
    second.update(response, output=2, reasoning=1, nano=3000)
    return r


def test_masked_search_charges_only_duplicated_input_and_command():
    tags = summarize([annotate(search_pair())])["tags"]
    assert tags["rg_zero"]["calls"] == tags["rg_missing"]["calls"] == 1
    assert tags["rg_fallback"]["estimate_nano"] == 2000 + 500
    assert tags["rg_same_pattern"]["estimate_nano"] == 2500
    assert "rg_same_pattern" not in summarize([annotate(search_pair(query="two"))])["tags"]


def test_combined_counts_only_one_avoided_call_per_search_pair():
    first = annotate(search_pair())
    second = annotate(record("export", "preview", "submit", uid="b"))
    joint = summarize([first, second])["combined"]
    assert joint["subset"] == joint["broad"] == dict(runs=2, involved_calls=3, avoided_calls=2, estimate_nano=3500)
    assert summarize([dict(first, cohort="branches")])["combined"] is None
    first["calls"][1]["flags"].append("prefetch")
    with pytest.raises(ValueError, match="Overlapping"):
        summarize([first])


def test_mixed_output_and_unknowns_are_not_savings():
    tags = summarize([annotate(search_pair("visible\n" + MESSAGE))])["tags"]
    assert "rg_missing" in tags and "rg_only" not in tags and "rg_fallback" not in tags
    assert not exploration("rg a", "example rg: command not found", 0, None)[0]["rg_missing"]
    assert not pattern("grep -A 3 two", "grep")
    assert not pattern("rg 'unclosed", "rg")
    assert family("cd /testbed && sed -n '1,10p' a") == "read"
    assert family("git status") == "workspace"


@pytest.mark.parametrize("event", [
    {"nano": None}, {"success": False}, {"changed": True}, {"tested": True}, {"grep_result": False},
    {"changed": None}, {"exception": True}, {"rg_missing": True}, {"action": "preview"},
])
def test_not_a_clean_retry(event):
    run = search_pair()
    run["calls"][1].update(event)
    assert "rg_fallback" not in annotate(run)["calls"][0]["flags"]
