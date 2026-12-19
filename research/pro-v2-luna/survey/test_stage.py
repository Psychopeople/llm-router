"""Offline regression fixtures for the three-target Switchyard port."""
from copy import deepcopy
from hashlib import sha256
import json
import math
from pathlib import Path
import tarfile
import unittest

if __package__:
    from . import stage
else:
    import stage


def opening():
    return [dict(role="system", content="fixed"), dict(role="user", content="task")]


def batch(*items):
    calls, results = [], []
    for i, (command, code, output) in enumerate(items):
        fn = dict(name="bash", arguments=json.dumps(dict(command=command)))
        calls.append(dict(id=str(i), type="function", function=fn))
        results.append(dict(role="tool", tool_call_id=str(i), extra=dict(returncode=code, raw_output="MemoryError"),
                            content=json.dumps(dict(returncode=code, output=output))))
    return [dict(role="assistant", tool_calls=calls)] + results


READ = ("cat src/file", 0, "foo")
WRITE = ("sed -i 's/foo/bar/' src/file", 0, "")
CRITICAL = ("make", 1, "cannot allocate memory")
HARD = ("python run.py", 1, "AssertionError: failed at /tmp/1/test.py:2")
ARCHIVE = Path(__file__).resolve().parents[1] / "local/survey05/Switchyard.tar.gz"


class StageTests(unittest.TestCase):
    def test_default_three_equal_cells_closed_bands(self):
        a, b = 1/3, 2/3
        for left, right, target in ((a-.5*a, a+.5*(.5-a), "low"), (b-.5*(b-.5), b+.5*(1-b), "medium")):
            for value in (left, right, (left+right)/2):
                effort, _, source = stage._pool(value)
                self.assertEqual((effort, source), (target, "fall_open"))
            for value in (math.nextafter(left, 0.), math.nextafter(right, 1.)):
                self.assertEqual(stage._pool(value)[2], "dimensions")
        for anchor, target in zip((0., .5, 1.), ("low", "medium", "high")):
            self.assertEqual(stage._pool(anchor), (target, 1., "dimensions"))
        for bad in (-.1, math.inf, math.nan, 1.01):
            with self.assertRaises(ValueError):
                stage._pool(bad)

    def test_opener_and_score_equations(self):
        self.assertEqual(stage.decide(opening())["effort"], "medium")
        for depth, actions, sev, signed, expected in (
            (1, [], 0, 0, "medium"),
            (2, ["other"], stage.SOFT, .2111, "medium"),
            (3, ["other"], stage.HARD, .4621, "medium"),
            (3, ["write"], stage.SOFT, -.4897, "low"),
            (7, ["read", "write", "read"], 0, -.6911, "low"),
            (8, ["write"], 0, -.8741, "low"),
            (8, ["read"], stage.HARD, .7616, "high"),
            (8, ["other"], stage.HARD, .7616, "high"),
        ):
            choice = stage._pick(depth, actions, [(sev, None)], None, 0)
            self.assertAlmostEqual(choice["score"]*2-1, signed, delta=.0002)
            self.assertEqual(choice["effort"], expected)
            self.assertFalse(choice["spinning"] and choice["exploring"])

    def test_only_executed_calls_and_no_text_export(self):
        turns = batch(READ, WRITE)
        del turns[2]
        messages = opening() + turns
        old = deepcopy(messages)
        choice = stage.decide(messages)
        self.assertEqual(choice["effort"], "medium")
        self.assertEqual(choice["production"], 0)
        self.assertEqual(messages, old)
        self.assertNotIn("foo", json.dumps(choice))
        self.assertNotIn("task", json.dumps(choice))

    def test_call_id_matching_in_parallel(self):
        both = batch(("rg 'MemoryError' .", 0, "MemoryError"), ("python run.py", 0, "fine"))
        both[1:] = reversed(both[1:])
        self.assertEqual(stage.decide(opening()+both)["severity"], 0.)
        bad = batch(("cat Makefile", 0, "ok"), CRITICAL)
        bad[1:] = reversed(bad[1:])
        self.assertEqual(stage.decide(opening()+bad)["reason"], "critical_error")

    def test_documented_hold_sequence(self):
        previous, left = None, 0
        # A critical error is skipped under endpoint hold, but interrupts an intermediate hold.
        for ops, severity, expected, hold in (
            (["read"], 0, "medium", 0), ([], 1, "high", 2),
            (["write"], 0, "high", 1), ([], 0, "high", 0),
            ([], 0, "medium", 2), (["write"], 0, "medium", 1),
            ([], 1, "high", 2), ([], 1, "high", 1),
            ([], 1, "high", 0), ([], 1, "high", 2),
        ):
            item = stage._pick(3, ops, [(severity, None)], previous, left)
            previous, left = item["effort"], item["hold"]
            self.assertEqual((previous, left), (expected, hold))

    def test_hold_once_per_batch_and_not_on_retry(self):
        history = opening() + batch(WRITE)
        self.assertEqual(stage.decide(history)["hold"], 2)
        retry = dict(role="user", extra=dict(interrupt_type="FormatError"))
        history.extend([retry, retry])
        choice = stage.decide(history)
        self.assertEqual((choice["reason"], choice["effort"], choice["hold"]), ("format_retry", "low", 2))
        history += batch(READ, CRITICAL, READ)
        self.assertEqual(stage.decide(history)["hold"], 1)
        history += batch(READ)
        self.assertEqual(stage.decide(history)["hold"], 0)
        history += batch(CRITICAL)
        self.assertEqual(stage.decide(history)["effort"], "high")
        self.assertEqual(stage.decide(opening())["hold"], 0)

    def test_repeated_failure_and_scope(self):
        error = ("pytest", 1, "AssertionError: failed at /tmp/2/src/file:99")
        choice = stage.decide(opening() + batch(HARD, READ, error))
        self.assertEqual(choice["reason"], "repeated_failure")
        self.assertEqual(choice["effort"], "high")
        self.assertNotEqual(stage.decide(opening()+batch(HARD, READ, READ, error))["reason"], "repeated_failure")
        self.assertNotEqual(stage.decide(opening()+batch(HARD, ("pytest",1,"AssertionError: failed later")))["reason"],
                            "repeated_failure")

    def test_severity_window_on_multi_tool(self):
        self.assertEqual(stage.decide(opening()+batch(CRITICAL, READ, READ, READ))["severity"], 0)
        self.assertEqual(stage.decide(opening()+batch(READ, CRITICAL, READ, READ))["effort"], "high")
        self.assertAlmostEqual(stage.decide(opening()+batch(READ, WRITE, READ))["production"], 1/3)

    def test_soft_nonzero_is_not_repeated_failure(self):
        error = ("false",1,"exit status: 1")
        choice = stage.decide(opening()+batch(error,error))
        self.assertAlmostEqual(choice["severity"],.3)
        self.assertFalse(choice["repeated"])

    def test_retrieval_filter_and_compound_execution(self):
        for cmd in ("rg error .", "cat ./src | head", "git -C repo diff", "sed -n '1,200p' file",
                    "cd src && grep 'a && b' main.py", "timeout 5 bash -lc 'cat file'", "echo 'failure'"):
            self.assertEqual(stage._bash(cmd), ("read", True), cmd)
            self.assertEqual(stage.decide(opening()+batch((cmd,0,"MemoryError")))["severity"],0.,cmd)
        for cmd in ("cat ./src && make", "go test ./...", "find . -exec python file {} \\;",
                    "rg --pre transformer foo", "cat $(python script.py)", "git diff --check"):
            self.assertFalse(stage._bash(cmd)[1],cmd)
            self.assertEqual(stage.decide(opening()+batch((cmd,0,"MemoryError")))["effort"],"high")
        for text, severity in (("no such file or directory",0.), ("command not found",.7)):
            self.assertAlmostEqual(stage.decide(opening()+batch(("rg f",127,text)))["severity"],severity)

    def test_bash_mutation(self):
        for cmd in ("gofmt -w file", "ruff check --fix file", "git apply patch", "apply_patch <<'PATCH'\nfoo",
                    "cargo fmt", "sed -i 's/a/b/' code", "mv a b"):
            self.assertEqual(stage._bash(cmd), ("edit",False),cmd)
        for cmd in ("echo ok > example", "printf >new", "touch x", "python -c 'f.write(1)'", "node -e 'fs.writeFile()'"):
            self.assertEqual(stage._bash(cmd), ("write",False),cmd)
        for cmd in ("cargo fmt --check", "ruff check file", "black --check file", "pytest"):
            self.assertEqual(stage._bash(cmd), ("other",False),cmd)

    def test_patch_launchers_and_quoted_mentions(self):
        for cmd in ("bash -o pipefail -c 'patch -p1 < fix.diff'", "sudo timeout 5 apply_patch diff",
                    "cat fix.diff | command patch -p1", "env -u FLAG patch fix.diff"):
            self.assertEqual(stage._bash(cmd), ("edit", False), cmd)
        for cmd in ("bash -o noexec -c 'patch -p1'", "command -v patch", "echo 'patch -p1'",
                    "cat <<'TEXT'\npatch -p1\nTEXT", "echo x # ; apply_patch"):
            self.assertNotEqual(stage._bash(cmd)[0], "edit", cmd)

    @unittest.skipUnless(ARCHIVE.exists(), "Optional upstream Rust fixtures archive unavailable")
    def test_pinned_upstream_shell_fixtures(self):
        with tarfile.open(ARCHIVE) as tar:
            member = next(m for m in tar if m.name.endswith("/algorithms/util/tool_signals.rs"))
            data = tar.extractfile(member).read()
        self.assertEqual(sha256(data).hexdigest(), "75db17feb8e21140b1b47ff7feb4de6269186c07070cd103a8740b8ef668c6cf")
        lines = data.decode("utf8").splitlines()
        checked = 0
        for start, end, allowed in ((2713, 2740, ("read", "other")), (2750, 2779, ("edit",)),
                                    (3140, 3147, ("read",)), (3158, 3170, ("read",)),
                                    (3193, 3199, ("write",)), (3208, 3218, ("edit",)),
                                    (3230, 3234, ("other", "read"))):
            for line in lines[start-1:end]:
                value = line.strip().rstrip(",")
                if value.startswith("json!({"):
                    cmd = json.loads(value[6:-1]).get("cmd")
                elif value.startswith('"'):
                    cmd = json.loads(value)
                else:
                    continue
                if isinstance(cmd, str):
                    checked += 1
                    self.assertIn(stage._bash(cmd)[0], allowed, cmd)
        self.assertEqual(checked, 66)

    def test_diagnostics_and_visible_data_only(self):
        for text, severity in (("TypeError: a\n    at t", .7), ("TypeError: a", 0),
                               ("error[E0412]: invalid",.7), ("HTTP/1.1 404 Not Found", 0),
                               ("panic: runtime error: invalid\ngoroutine 1", .7), ("patch failed: foo",.7),
                               ("exit code 0",0), ("exit code 010",.3), ("out of memory",1)):
            self.assertAlmostEqual(stage._error(dict(content=text), False)[0], severity)
        fixture = batch(("pytest",0,"ok"))
        fixture[1]["content"] = json.dumps(dict(returncode=0, output_head="visible", output_tail="ok"))
        self.assertEqual(stage.decide(opening()+fixture)["severity"],0)
        fixture[1]["content"] = json.dumps(dict(returncode=0, output_head="visible", output_tail="out of memory"))
        self.assertEqual(stage.decide(opening()+fixture)["effort"],"high")

    def test_new_episode_replay(self):
        inputs = [opening()+batch(WRITE), opening()+batch(CRITICAL), opening()+batch(READ), opening()]
        first = [stage.decide(messages) for messages in inputs]
        self.assertEqual([d["effort"] for d in first], ["low","high","medium","medium"])
        self.assertEqual(first, [stage.decide(messages) for messages in inputs])


if __name__ == "__main__":
    unittest.main()
