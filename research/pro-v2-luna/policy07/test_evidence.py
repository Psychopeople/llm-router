import unittest
from copy import deepcopy
from dynamic.test_evidence import assistant, result
from policy06.refine import refined
from .evidence import evidence


class ReleaseSignals(unittest.TestCase):
    def test_read_subset(self):
        for command in ("git diff --stat", "cd /work && sed -n '2,5p' a", "git status --short",
                        "cat a && head b", "rg 'needle' file", "git diff --check"):
            with self.subTest(command=command):
                call, = evidence([assistant(command), result(output="ok")])["calls"]
                self.assertFalse(call["barrier"])
                self.assertIn(call["activity"], ["read", "diff_check"])
        for command in ("sed -n '1p' -i a", "sed -i 's/a/b/' a", "git diff --output=x",
                        "ls | tail", "ls; cat a", "cat > x", "cat $(touch x)", "cat a\\\nwhoami",
                        "rg --pre=echo x", "cat a && false", "cat a # foo", "echo '1 passed in 0.1s'",
                        "pytest -q | tail -1", "pytest || true", "pytest; echo ok", "sh -c 'pytest'"):
            with self.subTest(command=command):
                call, = evidence([assistant(command), result(output="1 passed in 0.1s")])["calls"]
                self.assertTrue(call["barrier"])

    def test_only_directly_attributable_git_reviews(self):
        stats = " 2 files changed, 3 insertions(+)"
        hunk = "diff --git a/x b/x\nindex 1..2\n--- a/x\n+++ b/x\n@@ -2 +2 @@\n-b\n+a"
        body = "git diff --check && git diff --stat"
        for cmd, output, expected in [
            (body, stats, "checked_patch"),
            ("git diff --stat && git diff --check && git diff -- x | head -n 20", stats, "checked_patch"),
            ("grep foo x; git diff -- x", hunk, "patch_read"),
            ("cat foo | head; "+body, stats, "patch_read"),
            ("pytest; "+body, stats, None),
            ("git diff --check | head && git diff --stat", stats, None),
            ("echo hi; "+body, stats, None), ("git diff --check || git diff --stat", stats, None),
            ("sed -i 1d x; "+body, stats, None), ("git diff --check; git diff --stat | head", stats, None),
            ("cat x; "+body, "cat: x: No such file or directory\n"+stats, None),
        ]:
            with self.subTest(command=cmd):
                c, = evidence([assistant(cmd), result(output=output)])["calls"]
                if expected is None:
                    self.assertTrue(c["barrier"])
                else:
                    self.assertEqual(c["activity"], expected)
                    self.assertFalse(c["barrier"])
                self.assertFalse(c["test_runner"])

    def test_identifiers_are_batch_local(self):
        a = assistant("cd /repo && python -m pytest", "ls")
        a["extra"]["actions"].reverse()
        seq = [a, result(1, output="x"), result(0, output="1 passed in 0.1s")]
        before = deepcopy(seq)
        info = evidence(seq)
        self.assertEqual([c["activity"] for c in info["calls"]], ["read", "test"])
        self.assertTrue(all(not c["barrier"] for c in info["calls"]))
        self.assertEqual(seq, before)
        for bad in (seq[:-1], [a, result(1), result(1)], [a, result(0), result(2)]):
            self.assertTrue(all(c["barrier"] for c in evidence(bad)["calls"]))
        retry = dict(role="user", extra=dict(interrupt_type="FormatError"))
        self.assertEqual(evidence(seq+[retry]), {"kind":"retry", "calls":[]})

    def test_unchanged_e_labels(self):
        samples = [
            (assistant("cat x"), result(0, 1, "cat: x: No such file or directory")),
            (assistant("rg foo"), result(0, 1)),
            (assistant("pytest"), result(0, 127, "pytest: command not found")),
            (assistant("pytest"), result(output_tail="1 passed in 0.1s", elided_chars=100)),
            (assistant("cat x"), result()),
        ]
        for a, t in samples:
            orig, = refined([a, t])["calls"]
            call, = evidence([a, t])["calls"]
            self.assertEqual(orig, {k:call[k] for k in orig})
            self.assertTrue(call["barrier"])
        t = result(output="1 passed in 0.1s")
        t["extra"]["returncode"] = 1
        self.assertTrue(evidence([assistant("pytest"), t])["calls"][0]["barrier"])

    def test_normalized_read_and_output_hashes(self):
        pair = [evidence([assistant(cmd), result(output=out)])["calls"][0]
                for cmd, out in (("cat  'a'", "x\n"), ("cat a", "x"))]
        self.assertEqual(pair[0]["release_key"], pair[1]["release_key"])
        self.assertEqual(pair[0]["result_key"], pair[1]["result_key"])
        self.assertNotEqual(pair[0]["command_hash"], pair[1]["command_hash"])
