"""Host-side barriers for the original JavaScript routing suites."""
import base64
from copy import deepcopy
from hashlib import sha512
from io import BytesIO
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from . import gh_test_host as host, gh_upstream as suite


class UpstreamJavaScript(unittest.TestCase):
    def test_failure_skip_and_missing_suites_cannot_look_like_success(self):
        one=dict(name="/tmp/alpha.test.js",status="passed",assertionResults=[dict(status="passed")])
        report=dict(testResults=[one],numPassedTestSuites=1,numTotalTestSuites=1,
                    numTotalTests=1,numPassedTests=1,success=True)
        cases=["alpha.test.js"]
        self.assertEqual(host.validate(report,cases),{"alpha.test.js":1})
        for change in (dict(numTotalTests=2),dict(numTotalTestSuites=2),dict(numPassedTests=0),
                       dict(success=False),dict(testResults=[]),dict(testResults=[one,one])):
            with self.subTest(change=change),self.assertRaises(ValueError):
                host.validate(dict(report,**change),cases)
        for status in ("pending","skipped","todo","failed"):
            copy=deepcopy(report)
            copy["testResults"][0]["assertionResults"][0]["status"]=status
            with self.assertRaises(ValueError):host.validate(copy,cases)

    def test_original_pinned_case_counts(self):
        known={"prepare_routing_history.test.cjs":176,"routing_history.test.cjs":101,
               "routing_save_guard.test.cjs":18}
        result=dict(suites=3,passed=295,counts=known)
        suite.totals(result,"history",suite.HISTORY_TESTS)
        known["routing_history.test.cjs"]+=1
        known["prepare_routing_history.test.cjs"]-=1
        with self.assertRaises(ValueError):suite.totals(result,"history",suite.HISTORY_TESTS)

    def test_no_node_package_lifecycle_or_archive_escape(self):
        def package(items):
            data=BytesIO()
            with tarfile.open(fileobj=data,mode="w:gz") as out:
                for k,payload in items.items():
                    entry=tarfile.TarInfo(k)
                    entry.size=len(payload)
                    out.addfile(entry,BytesIO(payload))
            return data.getvalue()
        with TemporaryDirectory() as tmp:
            root=Path(tmp)/"lib"
            host.unpack(package({"package/file.js":b"first","package/./file.js":b"first"}),root)
            for name in ("package/file.js","../outside","package/../../outside","package/.env"):
                with self.assertRaises(ValueError):host.unpack(package({name:b"wrong"}),root)
            self.assertEqual((root/"file.js").read_bytes(),b"first")
            self.assertFalse((root.parent/"outside").exists())

    def test_npm_artifact_must_match_lock_before_use(self):
        blob=b"fixture"
        digest=sha512(blob)
        rec=dict(integrity="sha512-"+base64.b64encode(digest.digest()).decode(),
                 resolved="https://registry.npmjs.org/ex/-/ex-1.0.0.tgz")
        with TemporaryDirectory() as tmp,patch.object(suite.build,"PACKAGES",Path(tmp)),\
                patch.object(suite.urllib.request,"urlopen") as network:
            path=Path(tmp)/(digest.hexdigest()+".tgz")
            with self.assertRaises(ValueError):suite.npm(rec)
            with self.assertRaises(ValueError):suite.npm(dict(rec,resolved="https://invalid.org/ex/-/ex-1.0.0.tgz"),True)
            path.write_bytes(blob)
            self.assertEqual(suite.npm(rec),(path.name,blob))
            path.write_bytes(b"changed")
            with self.assertRaises(ValueError):suite.npm(rec,True)
            network.assert_not_called()
