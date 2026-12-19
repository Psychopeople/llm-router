"""Offline fixture for the one export lost when its container timed out."""
from copy import deepcopy
import unittest
from .restore_diff import visible_patch


class DiffTest(unittest.TestCase):
    def setUp(self):
        self.files=["applications/mail/src/app/"+s for s in "abcde"]
        self.diffs=[f"diff --git a/{f} b/{f}\n--- a/{f}\n+++ b/{f}\n@@ -1,1 +1,1 @@\n-a\n+b\n" for f in self.files]
        self.replies={
            8:dict(returncode=0,output="Unrelated context\n"+self.diffs[-1]),
            11:dict(returncode=-1,output="".join(f" M {n}\n" for n in self.files)),
            12:dict(returncode=1,output="".join(self.diffs[:4])+"Checking formatting...\n[warn]\n"),
            13:dict(returncode=1,output="Error response from daemon: No such container: dead\n"),
        }

    def test_exact_recorded_bytes_only(self):
        patch,names=visible_patch(self.replies)
        self.assertEqual(patch,"".join(self.diffs).encode())
        self.assertEqual(names,self.files)

    def test_missing_edit_extra_change_or_possible_formatter(self):
        for i,key,value in [(8,"elided_chars",4),(8,"output",self.diffs[0]),
                            (11,"output",self.replies[11]["output"]+" M unexpected\n"),
                            (12,"output","".join(self.diffs[:3])+"Checking formatting...\n"),
                            (13,"output","formatter failed")]:
            x=deepcopy(self.replies)
            x[i][key]=value
            with self.assertRaises(ValueError):visible_patch(x)
