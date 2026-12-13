import pytest

from .recheck import bill


def test_cached_input_and_output_charge():
    event = dict(detail="other", status="200", prompt="10", cached="4", writes="3",
                 extended="1", output="5", reasoning="4", nano="3340", effort="low")
    assert bill(event)["nano"] == 3340
    with pytest.raises(ValueError, match="Invalid price"):
        bill(dict(event, nano="3341"))
    with pytest.raises(ValueError, match="Invalid tokens"):
        bill(dict(event, extended="4"))


def test_unknown_charge_does_not_become_zero():
    lost = dict(detail="transport", status="500", nano="")
    assert bill(lost) == {"unknown": 1, "calls": 1}
    with pytest.raises(ValueError):
        bill(dict(lost, nano="0"))
