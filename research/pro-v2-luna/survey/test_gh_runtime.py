import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from . import gh_runtime as runtime


class PinnedNodeTests(unittest.TestCase):
    def test_refuse_unverified_runtime_before_execution(self):
        with tempfile.TemporaryDirectory() as td:
            bad=Path(td)/"node"
            bad.write_bytes(b"incorrect")
            with patch.dict(os.environ,{"GH_NODE":str(bad)}),patch.object(runtime.subprocess,"check_output") as execute:
                with self.assertRaisesRegex(ValueError,"pinned Node"):
                    runtime.node()
                execute.assert_not_called()

    def test_exact_math_and_v8_probe(self):
        with tempfile.TemporaryDirectory() as td:
            f=Path(td)/"node"
            f.write_bytes(b"example")
            for probe in ([runtime.VERSION,runtime.V8,0.9223681599999999],
                          ["v24","other",0.92236816]):
                with patch.object(runtime.subprocess,"check_output",return_value=json.dumps(probe)):
                    with self.assertRaisesRegex(ValueError,"V8"):
                        runtime.verified(f,7,0,runtime.sha256(b"example").hexdigest())

    def test_selection_env_is_restored_even_if_driver_fails(self):
        with patch.dict(os.environ,{"GH_NODE":"old"}),patch.object(runtime,"node",return_value=Path("isolated")):
            def fail(items):
                self.assertEqual(os.environ["GH_NODE"],"isolated")
                raise RuntimeError("fixture")
            with patch.object(runtime.gh_native,"_adaptives",side_effect=fail):
                with self.assertRaisesRegex(RuntimeError,"fixture"):runtime.decisions([[]])
            self.assertEqual(os.environ["GH_NODE"],"old")

    def test_genuine_historical_evidence_is_checked_even_one_ulp_apart(self):
        from . import audit
        from copy import deepcopy
        if not (audit.CACHE/"0.json.gz").exists():
            self.skipTest("requires adaptive lease records")
        seq=audit.load()[0]["adaptive"][:6]
        if len(seq)<6:
            self.skipTest("needs six real decisions")
        audit.verify_workflow(seq,{},False)
        tampered=deepcopy(seq)
        medium=tampered[5]["decision"]["evidence"]["medium"]
        self.assertEqual(medium["wins"],0.92236816)
        medium["wins"]=0.9223681599999999
        with self.assertRaisesRegex(ValueError,"adaptive"):
            audit.verify_workflow(tampered,{},False)
