import json
from pathlib import Path
import unittest

from training.effort_pilot.prepare import features, paths, prefix_sha


class TestInput(unittest.TestCase):
    def test_only_available_history(self):
        h = {"remaining": {"requests": 19, "estimated_usd": .09}, "kind": "observation",
             "changed": False, "exit_code": 0, "paths": [], "checks": [], "tests": "unknown", "covered": 0}
        m = dict(prompt_tokens=10, completion_tokens=2, cached_tokens=3)
        a = dict(command_sha256="abc")
        x = features([h], [a], m)
        self.assertEqual(x["steps_since_edit"], -1)
        self.assertEqual(x["previous_cache_fraction"], .3)
        self.assertEqual(features([dict(h, resolved=True, v2="low", instance_id="x")],
                                  [dict(a, result="secret")], m), x)

    def test_hash_binds_action_and_observation(self):
        f = {"name": "bash", "arguments": json.dumps({"command": "pwd"})}
        prefix = [dict(role="assistant", tool_calls=[{"id": "a", "function": f}]),
                  dict(role="tool", tool_call_id="a", content="old")]
        original = prefix_sha(prefix)
        prefix[1]["content"] = "new"
        self.assertNotEqual(original, prefix_sha(prefix))
        prefix[1]["content"] = "old"
        f["arguments"] = json.dumps({"command": "ls"})
        self.assertNotEqual(original, prefix_sha(prefix))

    def test_reject_traversal(self):
        with self.assertRaises(ValueError):
            paths(Path("runs"), dict(relative_path="../auto-progress/test/t.json", instance_id="test"))
