from types import SimpleNamespace
import subprocess

import pytest

from . import review


def test_changes_only_review_instruction():
    text = "using three separate actions, in order:\n" + review.OLD + "\n3. submit"
    assert review.instructions(text).endswith(review.REVIEW + "\n3. submit")
    with pytest.raises(ValueError):
        review.instructions("other protocol")


@pytest.mark.parametrize("cmd", ["git diff > patch.txt", "git diff -- a > patch.txt && cat patch.txt",
                                "git diff -- ../src > patch.txt", "git diff -- /tmp/a > patch.txt",
                                "git diff -- a; echo > patch.txt", "git diff -- patch.txt > patch.txt",
                                "git diff -- -a > patch.txt"])
def test_fail_closed(cmd):
    assert not review.export_paths(cmd)


def simulate(read, *, result=None, limit=10000):
    model = SimpleNamespace(current={"calibration_id": "c"})
    model.format_observation_messages = lambda m, outputs, t: [
        dict(tool_call_id="i", content=outputs[0]["output"][:limit], extra={"raw_output": outputs[0]["output"]})]
    events = []
    review.attach(model, read, events.append)
    message = {"extra": {"actions": [{"command": "cd /testbed && git diff -- src/a.py b.py > patch.txt"}]}}
    value, = model.format_observation_messages(message, [result or {"returncode": 0, "output": ""}])
    assert value["tool_call_id"] == "i" and value["extra"]["raw_output"] == ""
    return value["content"], events


def test_only_complete_preview_is_visible():
    def read(paths):
        assert paths == ("src/a.py", "b.py")
        return "diff --git a b\n", " M src/a.py\n"

    text, events = simulate(read)
    assert review.MARKER in text and " M src/a.py" in text and events[0]["outcome"] == "attached"
    assert not simulate(read, limit=9)[0]
    assert not simulate(lambda _: ("diff --git " + 10000*"x", ""))[0]
    assert not simulate(lambda _: ("", ""))[0]
    assert simulate(read, result={"returncode": 1, "output": ""}) == ("", [])

    def failed(_):
        raise subprocess.TimeoutExpired("read", 1)

    assert simulate(failed)[1][0]["outcome"] == "fallback"
