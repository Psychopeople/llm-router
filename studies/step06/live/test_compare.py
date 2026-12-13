import pytest

from .compare import ARMS, compare, exact_p


def fixture():
    return [dict(arm=k, issue=f"repo__{i}", resolved=(i == 0) if k != "both" else (i == 1),
                 status="Submitted", nano=n, calls=3, submitted=True)
            for i in (0, 1) for k, n in zip(ARMS, [100, 95, 90, 70])]


def test_matched_outcomes_and_factorial_contrasts():
    out = compare(fixture(), draws=100)
    both = out["differences"]["both"]
    assert both["gains"] == ["repo__1"] and both["losses"] == ["repo__0"]
    assert both["saving_pct"] == 30 and both["pass_pp"] == 0
    assert both["intervals"]["saving_pct"] == pytest.approx([30, 30])
    assert out["factorial"] == dict(interaction_nano=30, review_nano=25, tools_nano=35)
    assert exact_p(0, 0) == 1
    assert exact_p(0, 5) == .0625


def test_reject_incomplete_or_duplicate_and_flag_missing_charges():
    rows = fixture()
    with pytest.raises(ValueError, match="complete pairs"):
        compare(rows[:-1])
    with pytest.raises(ValueError, match="Duplicate"):
        compare(rows+rows[:1])
    rows[1]["unknown"] = 1
    assert not compare(rows, draws=100)["complete_prices"]
