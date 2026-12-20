from copy import deepcopy
import unittest
from dynamic.test_evidence import assistant, result
from .refine import refined


class RefineTests(unittest.TestCase):
    def test_inspect(self):
        for cmd, code, text, label in [
            ("cd /app &&", 2, "/bin/bash: -c: line 2: syntax error: unexpected end of file", "shell_syntax"),
            ("cd /app &&", 1, "sh: 1: Syntax error: end of file unexpected", "shell_syntax"),
            ("cd /app && ls; rg 'x|y' 2>/dev/null", 1, "src/", "search_miss"),
            ("sed -n '1,5p' a; grep -R a missing", 2, "grep: missing: No such file or directory", "lookup_error"),
            ("cat x | grep key", 1, "header", "search_miss"),
            ("cat x; rg '['", 2, "bad pattern", "search_error"),
            ("sed -i 's/a/b/' x; grep y x", 1, "", "error"),
            ("cat x; pytest | grep x", 1, "1 failed", "error"),
            ("python -m pytest", 1, "No such file or directory", "error"),
            ("rg $(go test)", 1, "", "error"),
            ("go test; cd /app &&", 2, "bash: syntax error", "error"),
            ("foo", 127, "not found", "missing"),
            ("grep foo a", 1, "", "search")]:
            with self.subTest(cmd=cmd):
                call = refined([assistant(cmd), result(0, code, text)])["calls"][0]
                self.assertEqual(call["issue"], label)
                if label in {"search_error", "lookup_error", "shell_syntax", "search_miss"}:
                    self.assertEqual(call["original_issue"], "error")

    def test_association_and_retry(self):
        msgs = [assistant("ls wrong", "go test", "never executed"), result(1, 1, "FAIL"),
                result(0, 2, "ls: cannot access wrong: No such file or directory")]
        before = deepcopy(msgs)
        checks = refined(msgs)["calls"]
        self.assertEqual([(c["issue"], c["test_runner"]) for c in checks], [("error", True), ("lookup_error", False)])
        self.assertEqual(msgs, before)
        retry = dict(role="user", extra=dict(interrupt_type="FormatError"))
        self.assertEqual(refined(msgs + [retry]), dict(kind="retry", calls=[]))
