"""Lock the 18 unique primary tasks, the experimental settings and the order before generation."""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path

SOURCE = "d6f82f0ebe1a8978cc736fad04c2efd2cf7b86d8936c7389fdab05b2a9acc8b8"
CONFIG = "358ca091bf43aef41e22eaefaf5453a56132614d1bf05e546970186bee9f3f57"
ARMS = ("base", "review", "tools", "both")
GROUP = "auto-progress"
# Williams design. Rotate each block of four, balancing immediate predecessors too.
ORDER = ((0, 1, 3, 2), (1, 2, 0, 3), (2, 3, 1, 0), (3, 0, 2, 1))
IDS = (14369, 10323, 14508, 10435, 14539, 10449, 14598, 10466, 14995, 10614, 7166,
       10673, 7336, 11445, 7606, 11510, 7671, 7440)


def read(p):
    return json.loads(Path(p).read_text(encoding="utf8"))


def register(home):
    entries = {}
    for layout in ("step05-cache-20261212T1416Z/runs/c5-base-*",
                   "step04-v2-12x2-20261212T1044Z/runs/v2p-*"):
        for d in home.glob(layout):
            plan = read(d/"manifest.json")
            iid, = plan["cases"]
            if plan["config_sha256"] != CONFIG:
                raise ValueError("Different gateway")
            baseline = read(d/"baseline"/iid/"visible.json")
            key = int(iid.rsplit("-", 1)[1])
            if key in entries or baseline["target"] != plan["cases"][iid]:
                raise ValueError("Case mismatch")
            entries[key] = dict(issue=iid, target=baseline["target"], environment=baseline["environment"])
    if set(entries) != set(IDS):
        raise ValueError("Different task set")
    cases = []
    for i, num in enumerate(IDS):
        # Alternate which project receives the next row in each block of four.
        row = (i % 4 + (i // 4) % 2) % 4
        cases.append(dict(**entries[num], order=[ARMS[k] for k in ORDER[row]]))
    if max(Counter(case["order"][0] for case in cases).values()) > 5:
        raise ValueError("Treatment order imbalance")
    return dict(source=SOURCE, config=CONFIG, model="gpt-6-luna", version="v2",
                limits=dict(step_limit=30, cost_limit=0.1, wall_time_limit_seconds=1800,
                            max_consecutive_format_errors=2), output_limit=16384,
                primary="both vs base, all paired tasks, total metered dollars and resolved count",
                secondary="review vs base, tools vs base, marginal effects, interaction and cost per solve",
                retain="Keep limits, empty submissions and upstream failures. Missing prices stay unknown.",
                cases=cases)


if __name__ == "__main__":
    with Path(__file__).with_name("plan.json").open("x", encoding="utf8", newline="\n") as f:
        json.dump(register(Path("experiments")), f, indent=2, ensure_ascii=False)
        f.write("\n")
