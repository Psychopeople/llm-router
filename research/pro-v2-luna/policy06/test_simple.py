from copy import deepcopy
import unittest
from dynamic.test_evidence import assistant, result
from .simple import Simple


class SimpleTests(unittest.TestCase):
    def test_one_move_per_batch_no_release_no_retry_reuse(self):
        router = Simple()
        history = [{"role": "user", "content": "task"}]
        def check(level, *extra):
            history.extend(extra)
            before = deepcopy(history)
            choice = router.decide(history, {})
            self.assertEqual(choice["effort"], level)
            self.assertEqual(history, before)
            return choice
        check("low")
        check("low", assistant("rg absent", "unknown"), result(1, 127), result(0, 1))
        two = check("medium", assistant("go test", "pytest"), result(1, 1), result(0, 1))
        self.assertEqual(two["failures"], 2)
        check("medium", dict(role="user", extra=dict(interrupt_type="FormatError")))
        check("medium", assistant("pytest"), result(0, 0, "1 passed in 0.1s"))
        check("high", assistant("cd /app &&"), result(0, 2, "syntax error"))
        check("high", assistant("pytest"), result(0, 1, "1 failed in 0.1s"))
        with self.assertRaises(ValueError):
            router.decide([dict(role="user")], {})
