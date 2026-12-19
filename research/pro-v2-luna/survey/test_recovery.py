from copy import deepcopy
import unittest
from . import recovery as r


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        self.g={}
        for a,(status,n,cost,patch) in r.AFFECTED.items():
            row=dict(status=status,ids=[a+str(i) for i in range(n)],sha256=patch,estimated_nano=cost)
            self.g[a]={r.INDEX:dict(row=row)}
        self.v=self.g[r.ARM][r.INDEX]
        self.v["export_hashes"]=r.EXPORT.copy()
        self.v["row"].update(seconds=3612.6,patch_bytes=9551,export_recovery="git_diff_8_12",
                             seconds_source="last_tool_minus_first_response_plus_first_elapsed")
        self.parts=[dict(archived_timeouts={}) for _ in range(5)]
        self.parts[4]["archived_timeouts"]=r.TIMEOUT.copy()
        ids=["adaptive0"]*2+["adaptive"+str(i) for i in range(10)]+["stage0","unrelated"]
        self.parts[0]["redeliveries"]=[dict(id=i) for i in ids]

    def test_checks_original_proof_independent_of_verdict(self):
        for a,items in self.g.items():
            r.verify(a,r.INDEX,items[r.INDEX])
        for key in r.EXPORT:
            modified=deepcopy(self.v)
            modified["export_hashes"][key]="changed"
            with self.assertRaises(ValueError):
                r.verify(r.ARM,r.INDEX,modified)
        with self.assertRaises(ValueError):r.verify("stage",19,self.v)

    def test_reject_unmarked_estimate_resampling_and_edited_receipts(self):
        for key,value in [("seconds_source","real"),("seconds",0),("patch_bytes",0),
                          ("sha256","changed"),("ids",[]),("estimated_nano",0),("status","Submitted")]:
            modified=deepcopy(self.v)
            modified["row"][key]=value
            with self.assertRaises(ValueError):
                r.verify(r.ARM,r.INDEX,modified)

    def test_archived_timeout_and_redelivery_multiplicity(self):
        r.archive(self.parts,self.g)
        for node,key in ((0,"redeliveries"),(4,"archived_timeouts")):
            data=deepcopy(self.parts)
            del data[node][key][next(iter(r.TIMEOUT)) if node==4 else 0]
            with self.assertRaises(ValueError):r.archive(data,self.g)
