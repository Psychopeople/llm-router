"""Offline fixtures in mini-SWE-agent's native tool message format."""
from copy import deepcopy
from hashlib import sha256
import json
import unittest

if __package__:
    from .evidence import batch
else:
    from evidence import batch


def assistant(*commands):
    actions = [dict(command=c, tool_call_id=str(i)) for i, c in enumerate(commands)]
    wire = [dict(id=a["tool_call_id"], type="function",
                 function=dict(name="bash", arguments=json.dumps(dict(command=a["command"])))) for a in actions]
    return dict(role="assistant", extra=dict(actions=actions), tool_calls=wire)


def result(index=0, code=0, output="", **other):
    data = other or dict(output=output)
    return dict(role="tool", tool_call_id=str(index),
                content=json.dumps(dict(returncode=code, **data)),
                extra=dict(returncode=code, raw_output="SHOULD NEVER BE VISIBLE", exception_info=None))


def one(command, code=0, output=""):
    return batch([assistant(command), result(code=code, output=output)])["calls"][0]


class EvidenceTests(unittest.TestCase):
    def test_boundaries_and_retry(self):
        opening = [dict(role="system"), dict(role="user")]
        self.assertEqual(batch(opening), dict(kind="opening", calls=[]))
        past = opening + [assistant("ls"), result()]
        retry = dict(role="user", extra=dict(interrupt_type="FormatError"))
        self.assertEqual(batch(past + [retry]), dict(kind="retry", calls=[]))
        current = past + [retry, assistant("go test ./..."), result()]
        self.assertEqual(batch(current)["calls"], [one("go test ./...")])

    def test_multi_and_unexecuted(self):
        commands = ["ls", "pytest", "never_executed"]
        history = [assistant(*commands), result(1, 1, "1 failed in 0.4s"), result(0)]
        history[0]["extra"]["actions"].reverse()
        original = deepcopy(history)
        self.assertEqual(batch(history), dict(kind="tools", calls=[
            one("pytest", 1, "1 failed in 0.4s"), one("ls")]))
        self.assertEqual(history, original)
        self.assertEqual(batch(history)["calls"][0]["command_hash"], sha256(b"pytest").hexdigest())

    def test_visible_only_and_api_only(self):
        history = [assistant("pytest"), result(output_head="head", output_tail="1 passed in 0.4s",
                                             elided_chars=50)]
        call = batch(history)["calls"][0]
        self.assertEqual(call["output"], "1 passed in 0.4s")
        for m in history:
            m.pop("extra")
        self.assertEqual(batch(history)["calls"], [call])

    def test_missing_search_and_failure(self):
        for cmd, code, out, expected in [
            ("cd /app && git grep x", 1, "", "search"),
            ("rg foo", 1, "", "search"),
            ("rg foo", 2, "permission denied", "error"),
            ("pytest", 127, "bash: pytest: command not found", "missing"),
            ("pytest | tail", 0, "bash: line 1: pytest: command not found", "missing"),
            ("python3 -m pytest", 1, "/usr/bin/python3: No module named pytest", "missing"),
            ("false", 1, "", "error"), ("ls", 0, "", "normal"),
        ]:
            with self.subTest(cmd=cmd):
                call = one(cmd, code, out)
                self.assertEqual(call["issue"], expected)
                self.assertFalse(call["test_runner"])

    def test_official_runners(self):
        for cmd in ("cd /app && go test ./... 2>&1", "env CI=true python3.11 -m unittest",
                    "/opt/bin/pytest -q", "timeout 300 npm test", "npx jest", "yarn vitest",
                    "cargo test", "uv run python -m pytest"):
            with self.subTest(cmd=cmd):
                self.assertTrue(one(cmd, 1)["test_runner"])

    def test_printed_or_ambiguous_summary(self):
        for cmd in ("echo '1 passed in 1s'", "cat report.log", "printf 'pytest'", "python -c 'print(1)'",
                    "pytest | tail", "pytest || true", "pytest && echo success", "go test; printf ok",
                    "pytest\nprintf '2 passed in 1s'", "pytest $(printf fake)"):
            with self.subTest(cmd=cmd):
                self.assertFalse(one(cmd, 0, "2 passed in 1s")["test_runner"])

    def test_broken_evidence_is_unknown(self):
        exc = result()
        exc["extra"]["exception_info"] = "timeout"
        conflict = result()
        conflict["extra"]["returncode"] = 1
        mismatched = assistant("pytest")
        mismatched["extra"]["actions"][0]["command"] = "echo foo"
        for history in ([assistant("pytest"), result(7)], [assistant("pytest"), result(), result()],
                        [assistant("pytest"), result(code=False)], [assistant("pytest"), exc],
                        [assistant("pytest"), conflict], [mismatched, result()],
                        [assistant("pytest"), dict(role="tool", tool_call_id="0", content="invalid")]):
            for call in batch(history)["calls"]:
                self.assertEqual(call["issue"], "unknown")
                self.assertFalse(call["test_runner"])


if __name__ == "__main__":
    unittest.main()
