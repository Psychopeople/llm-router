"""No billed calls, Docker, lease requests or connection to the cluster."""
from contextlib import chdir
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from . import defer
from .plan import ARMS

RUN = Path(__file__).resolve().parent / "run05.py"


class QueueTest(unittest.TestCase):
    def setUp(self):
        work=self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(chdir(work))
        self.r=SimpleNamespace(queue=[0,7,17,28], ARMS=ARMS, node=2, port=28707,
                               where=lambda i,a:Path(str(i))/a, ready=lambda p:True,
                               images=SimpleNamespace(refs=lambda *a:["frozen"],exists=lambda n:True),
                               report=Mock())
        self.arms=defer.order(RUN)
        self.assertNotIn("adaptive",self.arms)
        for f in ("full","0.sent"):
            Path(f).touch()
        for i in [0,7]:
            for a in (ARMS if i==0 else self.arms):
                d=self.r.where(i,a)
                d.mkdir(parents=True)
                (d/"done.json").touch()

    def test_accepts_only_next_unstarted_case(self):
        defer.validate(self.r,self.arms,7,17)
        for pair in ((7,28),(17,7),(7,7),(7,3)):
            with self.assertRaises(RuntimeError):
                defer.validate(self.r,self.arms,*pair)

    def test_refuses_active_or_completed_adaptive(self):
        for f in ("7.lease","7.lease.tmp","17.lease","stop"):
            Path(f).touch()
            with self.assertRaises(RuntimeError):defer.validate(self.r,self.arms,7,17)
            Path(f).unlink()
        self.r.where(7,"adaptive").mkdir()
        with self.assertRaises(RuntimeError):defer.validate(self.r,self.arms,7,17)

    def test_partial_or_prior_unconfirmed_feedback(self):
        Path("0.sent").unlink()
        with self.assertRaises(RuntimeError):defer.validate(self.r,self.arms,7,17)
        Path("0.sent").touch()
        self.r.where(17,"dual").mkdir(parents=True)
        with self.assertRaises(RuntimeError):defer.validate(self.r,self.arms,7,17)

    def test_changed_program(self):
        bad=Path("modified.py")
        bad.write_bytes(RUN.read_bytes()+b"# changed")
        with self.assertRaises(RuntimeError):defer.order(bad)

    def simulate(self,abort):
        Path("node-id").write_text("2")
        Path("run.pid").write_text("177")
        Path("run05.py").write_bytes(RUN.read_bytes())
        def pipeline(i,image,arms):
            self.assertTrue(Path("pause").read_text().startswith("defer "))
            self.assertEqual((i,image,arms),(17,"frozen",self.arms))
            if abort:raise RuntimeError("simulated interruption")
            for a in arms:
                d=self.r.where(i,a)
                d.mkdir(parents=True)
                (d/"done.json").touch()
            return True
        self.r.pipeline=Mock(side_effect=pipeline)
        with patch.dict("sys.modules",{"fcntl":Mock(LOCK_EX=1,LOCK_NB=2)}), \
             patch.object(defer,"master"),patch.object(Path,"cwd",return_value=Path("survey05n")), \
             patch.object(defer.time,"sleep"),patch.object(defer.shutil,"disk_usage",return_value=SimpleNamespace(free=5e9)):
            defer.execute(self.r,7,17)

    def test_success_releases_only_own_pause(self):
        self.simulate(False)
        self.assertFalse(Path("pause").exists())
        self.assertFalse(self.r.where(17,"adaptive").exists())
        defer.validate(self.r,self.arms,7,28)

    def test_abort_does_not_resume_master(self):
        with self.assertRaisesRegex(RuntimeError,"simulated interruption"):
            self.simulate(True)
        self.assertTrue(Path("pause").is_file())

    def test_does_not_overwrite_pause(self):
        Path("pause").write_text("operator")
        with self.assertRaises(FileExistsError):
            self.simulate(False)
        self.assertEqual(Path("pause").read_text(),"operator")
        self.r.pipeline.assert_not_called()
