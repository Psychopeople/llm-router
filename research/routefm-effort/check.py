"""Run from repo root using python -m research.routefm-effort.check issues.json."""
import csv
import json
from pathlib import Path
import sys

import numpy as np
import torch
from studies.step06.bridge.api import Group, RouterState, request_headers

root = Path(__file__).parent
torch.set_num_threads(4)
group = Group(json.loads((root / "task.json").read_text()))
issues = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8-sig"))
latency = []
with (root / "results/issue.csv").open() as f:
    for row in csv.DictReader(f):
        task = row["task"]
        state = RouterState("offline", group.config["group"], task, task, 1, 1, task,
                            issues[task], [], [], [], [], [], [], None, None, None,
                            {}, 0.1, 30, 1800, [])
        session = group.session()
        selected = session.select(state)
        assert selected["decision"]["metadata"]["support"] == int(row["support"])
        assert request_headers(selected, group.config, {})["X-Force-Profile"] == row["routefm"]
        assert session.select(state)["reused"]
        latency.append(selected["total_ms"])
print(len(latency), "matched, warm ms p50/p95", np.percentile(latency[1:], [50, 95]))
