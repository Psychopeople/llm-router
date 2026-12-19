from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from . import audit, gh_luna, routing
from . import vela_extra as x, vela_opening as opening


class SupplementalFeatureTest(unittest.TestCase):
    def test_only_missing_vector_is_added_and_no_fuzzy_matching(self):
        router = SimpleNamespace(SIGNAL=routing.SIGNAL.copy())
        self.assertNotIn(x.AFTER, router.SIGNAL)
        x.install(router)
        self.assertEqual(router.SIGNAL.pop(x.AFTER), x.feature())
        self.assertEqual(router.SIGNAL, routing.SIGNAL)
        x.install(router)
        with self.assertRaises(ValueError):
            x.install(router)
        with self.assertRaises(KeyError):
            gh_luna.from_hashes(["e" * 64])

    def test_full_prompt_diff_and_two_native_paths(self):
        items = json.loads((gh_luna.VSR / "boundaries.json").read_bytes())
        previous = next(i["opening"] for i in items if sha256(i["opening"].encode()).hexdigest() == opening.BEFORE)
        actual = (opening.FOLDER / "vela-39.opening").read_bytes().decode()
        opening.confirm(previous, actual)
        with self.assertRaises(ValueError):
            opening.confirm(previous, actual + "x")
        rec = x.feature()
        self.assertEqual(rec["sha256"], x.AFTER)
        balance = routing.upstream.balance(rec)
        self.assertAlmostEqual(balance["score"], float(rec["score"]), places=6)
        self.assertEqual((balance["band"], balance["lane"]), ("high", "agentic"))
        selected = routing.gh_routes.table(actual, rec)
        self.assertEqual(selected["effort"], "medium")
        [old, new] = gh_luna.from_hashes([opening.BEFORE, opening.AFTER])
        self.assertEqual(new["opening_sha256"], x.AFTER)
        self.assertEqual(new["difficulty"], float(rec["difficulty"]))
        self.assertEqual(new["label"], selected["label"])
        self.assertNotEqual(old["difficulty"], new["difficulty"])

    def test_reject_record_relabel_or_changed_answer(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "record.json"
            rec = json.loads((x.HERE / "vela39.json").read_bytes())
            for k, v in (("task", "analysis"), ("sha256", opening.BEFORE), ("score", .1)):
                path.write_text(json.dumps({**rec, k: v}))
                with self.assertRaises(ValueError):
                    x.feature(path)

    def test_dispatch_changes_only_three_target_commands(self):
        for i in (32, 34, 39):
            for arm in routing.ARMS:
                for mode in ("generate", "verify"):
                    args = [sys.executable, "-Bu", "worker05.py", mode, arm, str(i), "image"]
                    copy = args.copy()
                    if mode == "generate" and i == 39 and arm in ("mom", "task", "table"):
                        copy[2] = "vela_extra.py"
                    self.assertEqual(x.command(args), copy)
                    self.assertEqual(args[2], "worker05.py")

    def test_pre_dispatch_receipt_cannot_be_billed(self):
        data = audit.load()
        if "preflight39" not in data[0]:
            self.skipTest("requires archived input miss")
        audit.verify_preflight(data, True)
        for table, key in (("routing","calibration_id"), ("wire","id"), ("redeliveries","id")):
            data[0][table].append({key:x.ID})
            with self.assertRaises(ValueError):
                audit.verify_preflight(data, True)
            data[0][table].pop()
        body = data[0].pop("preflight39")
        with self.assertRaises(ValueError):
            audit.verify_preflight(data, True)
        data[0]["preflight39"] = deepcopy(body)
        data[0]["preflight39"]["attempt"]["http_status"] = 200
        with self.assertRaises(ValueError):
            audit.verify_preflight(data, True)
