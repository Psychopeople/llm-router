import concurrent.futures as cf
import threading
import unittest
from .serial import SingleSlot


class SlotTest(unittest.TestCase):
    def test_only_one_slot(self):
        first=threading.Event()
        release=threading.Event()
        second=threading.Event()
        def occupy():
            first.set()
            release.wait(2)
        normal=cf.ThreadPoolExecutor
        with SingleSlot(4) as jobs:
            a=jobs.submit(occupy)
            self.assertTrue(first.wait(1))
            b=jobs.submit(second.set)
            self.assertFalse(second.wait(.05))
            release.set()
            a.result(timeout=2)
            b.result(timeout=2)
            self.assertTrue(second.is_set())
        self.assertIs(cf.ThreadPoolExecutor,normal)
