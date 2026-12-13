import subprocess

import pytest

from .search import PROBE, detect, instructions


TEMPLATE = "You can use temporary scripts outside the repository.\nWhen done, submit."


def test_hint_only_if_rg_missing():
    def shell(action, timeout):
        assert action == {"command": PROBE}
        return {"returncode": 0, "output": "rg=0\ngrep=1\nfind=1\n"}

    value = detect(shell)
    text = instructions(TEMPLATE, value)
    assert "grep or find or Python" in text and text.count("ripgrep") == 1
    assert text.endswith("When done, submit.")
    assert instructions(TEMPLATE, {"available": ["rg"]}) == TEMPLATE
    assert "Search with Python." in instructions(TEMPLATE, {"available": []})
    with pytest.raises(ValueError):
        instructions("other", value)


@pytest.mark.parametrize("r", [{"returncode": 1}, {"output": "rg=1", "returncode": 0},
                              {"returncode": 0, "output": "rg=0\ngrep=1\nfind=1\nunexpected"},
                              {"returncode": 0, "output": "rg=0\ngrep=1\nfind=1", "exception_info": "test"}])
def test_no_guesses(r):
    assert instructions(TEMPLATE, detect(lambda *a, **k: r)) == TEMPLATE


def test_no_hint_if_probe_times_out():
    def shell(*_, **kwargs):
        raise subprocess.TimeoutExpired("probe", kwargs["timeout"])
    assert instructions(TEMPLATE, detect(shell)) == TEMPLATE
