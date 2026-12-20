"""C runs locally. E uses the exact experiment 004 Go engine and prior."""
import json
import time
from dynamic.decision import Decisions as Session
if __package__:
    from .simple import Simple, request, receipt, LEVELS
    from .refine import refined
else:
    from simple import Simple, request, receipt, LEVELS
    from refine import refined


class RefinedSession(Session):
    def __init__(self, folder):
        super().__init__("session", folder)

    def decide(self, messages, previous):
        start = time.perf_counter_ns()
        info = refined(messages)
        if self.first != (info["kind"] == "opening"):
            raise ValueError("Unexpected request boundary")
        self.first = False
        encoded = request(info, previous)
        self.proc.stdin.write(encoded + b"\n")
        self.proc.stdin.flush()
        answer = json.loads(self.proc.stdout.readline())
        if answer["effort"] not in LEVELS:
            raise ValueError("Unexpected Session Policy action")
        return receipt(answer, info, encoded, start)


def Decisions(arm, folder):
    if arm == "C":
        return Simple()
    if arm == "E":
        return RefinedSession(folder)
    raise ValueError(arm)
