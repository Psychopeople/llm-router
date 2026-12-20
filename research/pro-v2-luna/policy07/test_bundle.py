import ast
import io
import json
import tarfile
import unittest
from policy06 import fleet as historical
from .build import CACHE, ROOT
from .bundle import ARMS, package, compress


class BundleTests(unittest.TestCase):
    def test_pair(self):
        original_arms = historical.ARMS
        pkg = package(0)
        self.assertEqual(historical.ARMS, original_arms)
        self.assertEqual(json.loads(pkg["queue.json"]), historical.QUEUES[0])
        self.assertEqual(pkg["router"], (CACHE/"router").read_bytes())
        self.assertEqual(pkg["prior.json"], (historical.FROZEN/"prior.json").read_bytes())
        for name in ("dynamic/decision.py","dynamic/evidence.py","policy06/simple.py",
                     "policy06/decision.py","policy06/refine.py","policy07/evidence.py","policy07/decision.py"):
            self.assertEqual(pkg[name], (ROOT/name).read_bytes())
        for name in ("worker04.py", "run04.py"):
            self.assertIn(repr(ARMS), pkg[name].decode())
            compile(pkg[name], name, "exec")
        def functions(code):
            return {n.name:ast.dump(n) for n in ast.parse(code).body
                    if isinstance(n,(ast.FunctionDef,ast.ClassDef))}
        worker = (ROOT/"dynamic"/"worker04.py").read_bytes()
        self.assertEqual(functions(pkg["worker04.py"]), functions(worker))
        with tarfile.open(fileobj=io.BytesIO(compress(pkg))) as tar:
            self.assertEqual(set(tar.getnames()), set(pkg))
            self.assertEqual(tar.getmember("router").mode, 0o700)
            for member in tar:
                self.assertTrue(member.isfile())
                self.assertFalse(member.name.startswith("/") or ".." in member.name.split("/"))
