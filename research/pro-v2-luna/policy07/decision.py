"""Opt-in decision entry point for the unmodified mini-SWE-agent worker hook."""
import json
import os
from pathlib import Path
import subprocess
import time

from dynamic.decision import Decisions as Process
from policy06.decision import RefinedSession
from policy06.simple import LEVELS, receipt, request
from .evidence import evidence


class Bidirectional(Process):
    """One instance per episode. The child process owns all policy memory."""

    def __init__(self, folder):
        folder = Path(folder).resolve()
        binary = "router.exe" if os.name == "nt" else "router"
        self.proc = subprocess.Popen([str(folder/binary), "bidir", str(folder/"prior.json")],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.level = None

    def decide(self, messages, previous):
        start = time.perf_counter_ns()
        info = evidence(messages)
        if (self.level is None) != (info["kind"] == "opening"):
            raise ValueError("Use a fresh router for each episode")
        encoded = request(info, previous)
        self.proc.stdin.write(encoded+b"\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError("Coding policy process ended without a decision")
        answer = json.loads(line)
        level = answer["effort"]
        old = self.level or "low"
        if info["kind"] == "tools":
            gate, trace = answer["guard"], answer["utility"]
            expected = {"keep":0, "effort_up":1, "down":-1}[gate["applied"]]
            if (trace["held"]["effort"] != old or trace["chosen"] != gate["official"]
                    or trace["steps"][gate["applied"]]["effort"] != level
                    or LEVELS.index(level) - LEVELS.index(old) != expected
                    or len(answer["tests"]) != len(info["calls"])):
                raise ValueError("Inconsistent official or applied action")
        elif level != old or "guard" in answer or "utility" in answer:
            raise ValueError("Opening or format retry changed the effort")
        self.level = level
        return receipt(answer, info, encoded, start)


class Control(RefinedSession):
    """Use 006 E's parsing and the original session case in the same executable."""

    def __init__(self, folder):
        Process.__init__(self, "session", folder, "router.exe" if os.name == "nt" else "router")


def Decisions(arm, folder):
    if arm == "bidir":
        return Bidirectional(folder)
    if arm == "E":
        return Control(folder)
    raise ValueError(f"Unsupported arm {arm!r}")
