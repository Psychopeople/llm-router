"""Per-episode observer, isolated from the model's messages and control loop."""

import json
import subprocess
from time import monotonic

from scripts.progress_tracker import ProgressTracker
from scripts.run_swebench_suite import write_json


def append(path, row):
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(row, ensure_ascii=True) + "\n")


class ProgressRecorder:
    def __init__(self, directory, session, environment, limits, targets, capture):
        started = monotonic()
        self.directory = directory
        self.capture = capture
        self.cursor = 0
        self.calls = 0
        self.cost = 0.0
        self.limits = limits
        self.tests = []
        self.last = None
        initial, _ = self._read()
        self.tracker = ProgressTracker(session, environment, initial, targets=targets)
        write_json(directory / "initial_workspace.json",
                   {"workspace": initial, "capture_ms": (monotonic() - started) * 1000})
        self.started = monotonic()

    def _read(self):
        try:
            delta = self.capture(self.cursor)
            if not isinstance(delta, dict) or type(delta.get("cursor")) is not int or delta["cursor"] < 0:
                raise ValueError("Invalid probe cursor")
            self.cursor = delta["cursor"]
            runs, workspace = delta["sessions"], delta["workspace"]
            if (not isinstance(workspace, dict) or (runs is not None and
                    (not isinstance(runs, list) or not all(isinstance(r, dict) for r in runs)))):
                raise ValueError("Invalid probe records")
            return workspace, runs
        except (subprocess.SubprocessError, OSError, KeyError, ValueError, RecursionError):
            # An observer failure must never reissue an action or promote stale evidence.
            return {}, None

    def record(self, attempt, action=None):
        start = monotonic()
        self.calls += 1
        estimate = attempt.get("estimate")
        self.cost = None if estimate is None or self.cost is None else self.cost + estimate
        workspace, sessions = None, []
        if action is not None:
            workspace, sessions = self._read()
            first = len(self.tests)
            self.tests.extend(sessions or [])
            action.update(workspace=workspace, test_slice=[first, len(self.tests)] if sessions is not None else None)
        remaining = dict(requests=max(0, self.limits["step_limit"] - self.calls),
                         seconds=max(0, self.limits["wall_time_limit_seconds"] - (monotonic() - self.started)),
                         estimated_usd=None if self.cost is None else max(0, self.limits["cost_limit"] - self.cost))
        row = self.tracker.observe(attempt, action=action, workspace=workspace, sessions=sessions, budget=remaining)
        row["capture_ms"] = (monotonic() - start) * 1000
        self.last = row
        append(self.directory / "progress.jsonl", row)
