"""In-memory controls for archived edit and file listing comparisons."""
import unittest
from .restore_edits import CUT,verify_stdout


class RecordedEditsTest(unittest.TestCase):
    def setUp(self):
        self.diff=b"".join(f"diff --git a/internal/dir/{i}.go b/internal/dir/{i}.go\n".encode() for i in range(13))
        self.data=CUT.encode().join((b"git status",b"an elided fragment and its suffix",self.diff))
        self.expected=[("57",b"git status"),("59",b"its suffix")]

    def test_visible_checkpoints_and_partial_output(self):
        self.assertEqual(verify_stdout(self.data,self.expected),self.diff)

    def test_different_status_suffix_or_paths(self):
        for old,new in [(b"git status",b"changed git status"),(b"its suffix",b"mismatch"),
                        (b"b/internal/",b"b/new/"),(b".go",b".sh"),(CUT.encode(),b"")]:
            with self.assertRaises(ValueError):verify_stdout(self.data.replace(old,new,1),self.expected)
