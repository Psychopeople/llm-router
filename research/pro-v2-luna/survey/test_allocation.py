"""Tests of no-resampling and one-owner constraints, using empty synthetic tasks."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from . import allocation as a


class AllocationTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.tasks = [dict(id="case" + str(i)) for i in range(50)]
        self.snapshots = [dict(queue=q.copy()) for q in a.QUEUES.values()]
        for n, q in a.QUEUES.items():
            node = self.root / str(n)
            node.mkdir()
            (node / "queue.json").write_text(json.dumps(q))
            (node / "run.log").write_text(f"0 COMPLETE {n}\n")

    def move(self, n):
        node = self.root / str(n)
        key = None if n == 4 else a.digest(self.snapshots[4]["handoff"])
        doc = a.change(node, n, self.tasks, key, (node / "run.log").read_bytes())
        self.snapshots[n].update(handoff=doc, queue=json.loads((node / "queue.json").read_bytes()))

    def finish(self, n):
        for i in a.QUEUES[n]:
            node = self.root / str(n)
            (node / f"{i}.sent").touch()
            for arm in a.ARMS:
                d = node / "runs" / arm / self.tasks[i]["id"]
                d.mkdir(parents=True)
                (d / "done.json").touch()

    def prepare_disk_handoff(self):
        self.move(4)
        for n in (0,2):
            self.finish(n)
            self.move(n)
        node=self.root / "2"
        with (node / "run.log").open("a") as dst:
            dst.write("1 COMPLETE 2\n")
        for i in a.RECEIVERS[2]:
            (node / f"{i}.sent").touch()
            for arm in a.ARMS:
                d=node/"runs"/arm/self.tasks[i]["id"]
                d.mkdir(parents=True)
                (d/"done.json").touch()
        source=self.root / "1"
        (source/"run.log").write_text("0 RUN 27\n")
        (source/"stop").touch()
        (source/"27.lease").touch()
        for arm in a.ARMS:
            d=source/"runs"/arm/self.tasks[27]["id"]
            d.mkdir(parents=True)
            (d/"generated.json").touch()
            if arm=="adaptive":
                (d/"done.json").touch()

    def disk_move(self,n):
        node=self.root / str(n)
        key=None if n==1 else a.digest(self.snapshots[1]["tail_handoff"])
        doc=a.change(node,n,self.tasks,key,(node/"run.log").read_bytes(),True)
        self.snapshots[n].update(tail_handoff=doc,queue=json.loads((node/"queue.json").read_bytes()))

    def test_disk_move_preserves_both_original_queues_and_log_links(self):
        self.prepare_disk_handoff()
        self.disk_move(1)
        self.assertEqual(len(sum(a.placement(self.snapshots,False).values(),[])),48)
        with self.assertRaisesRegex(ValueError,"missing disk"):a.placement(self.snapshots,True)
        self.disk_move(2)
        self.assertEqual(a.placement(self.snapshots,True),a.AFTER)
        self.assertEqual(a.AFTER[1][-1],27)
        self.assertEqual(a.AFTER[2][-4:],[32,34,30,20])
        self.assertEqual(len(set(sum(a.AFTER.values(),[]))),50)
        for n,field,v in ((1,"kernel","other"),(2,"release",None),(2,"bytes",1),(2,"old",a.QUEUES[2])):
            changed=deepcopy(self.snapshots)
            changed[n]["tail_handoff"][field]=v
            with self.assertRaises(ValueError):a.placement(changed,True)
        for missing in ("handoff","tail_handoff"):
            changed=deepcopy(self.snapshots)
            del changed[2][missing]
            with self.assertRaises(ValueError):a.placement(changed,True)
        with self.assertRaisesRegex(ValueError,"old queue"):self.disk_move(2)

    def test_disk_move_requires_drain_and_no_started_cases(self):
        self.prepare_disk_handoff()
        node=self.root/"1"
        for p in ("stop","27.lease","runs/adaptive/case27/done.json","runs/task/case27/generated.json"):
            (node/p).unlink()
            with self.assertRaisesRegex(ValueError,"not drained"):self.disk_move(1)
            (node/p).touch()
        missing=node/"runs/stage/case27/verification.log"
        missing.touch()
        with self.assertRaisesRegex(ValueError,"not drained"):self.disk_move(1)
        missing.unlink()
        for p in ("20.lease","30.sent","20-mom.log"):
            (node/p).touch()
            with self.assertRaisesRegex(ValueError,"already started"):self.disk_move(1)
            (node/p).unlink()
        self.disk_move(1)
        node=self.root/"2"
        (node/"34.sent").unlink()
        with self.assertRaisesRegex(ValueError,"not finished"):self.disk_move(2)
        (node/"34.sent").touch()
        (node/"run.log").write_text("different COMPLETE 2\n")
        with self.assertRaisesRegex(ValueError,"scheduler log"):self.disk_move(2)

    def test_whole_cases_released_before_receiving(self):
        self.assertEqual(a.placement(self.snapshots, False), a.QUEUES)
        self.move(4)
        q = a.placement(self.snapshots, False)
        self.assertEqual(len(sum(q.values(), [])), 47)
        with self.assertRaisesRegex(ValueError, "missing donor"):
            a.placement(self.snapshots, True)
        for n in (2, 0):
            self.finish(n)
            self.move(n)
        self.assertEqual(a.placement(self.snapshots, True), a.FINAL)
        self.assertEqual(sorted(sum(a.FINAL.values(), [])), list(range(50)))
        self.assertEqual(a.FINAL[0][-1], 39)
        self.assertEqual(a.FINAL[2][-2:], [32, 34])
        self.assertEqual(a.FINAL[4][-1], 47)
        with self.assertRaises(ValueError):
            self.move(4)
        for name, value in (("release", "f" * 64), ("old", []), ("new", []), ("node", 1)):
            s = deepcopy(self.snapshots)
            s[2]["handoff"][name] = value
            with self.assertRaises(ValueError):
                a.placement(s, True)

    def test_started_tasks_and_any_adaptive_lease_block_release(self):
        node = self.root / "4"
        for key in ("39.lease", "32.lease.tmp", "34.sent", "32-alias.log", "runs/stage/case39",
                    "interruptions/a/alias/case32"):
            f = node / key
            f.parent.mkdir(parents=True, exist_ok=True)
            f.touch()
            with self.assertRaisesRegex(ValueError, "already started"):
                self.move(4)
            self.assertFalse((node / a.MARK).exists())
            self.assertEqual(json.loads((node / "queue.json").read_bytes()), a.QUEUES[4])
            f.unlink()

    def test_destination_requires_old_grades_and_acknowledged_feedback(self):
        self.move(4)
        with self.assertRaisesRegex(ValueError, "not finished"):
            self.move(0)
        self.finish(0)
        (self.root / "0/1.sent").unlink()
        with self.assertRaisesRegex(ValueError, "not finished"):
            self.move(0)
        self.assertFalse((self.root / "0" / a.MARK).exists())

    def test_log_prefix_is_preserved_and_no_other_changes_allowed(self):
        self.move(4)
        node = self.root / "4"
        log = node / "run.log"
        before = log.read_bytes()
        log.write_bytes(before + b"resumed\n")
        a.verified(node, 4, None)
        log.write_bytes(b"z" + before[1:])
        with self.assertRaises(ValueError):
            a.verified(node, 4, None)
        self.snapshots[1]["queue"].append(32)
        with self.assertRaisesRegex(ValueError, "unrecorded"):
            a.placement(self.snapshots, False)
