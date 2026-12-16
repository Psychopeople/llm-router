"""Build the request router from a local archive of vllm-project/semantic-router."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import sys
import csv

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
CACHE = BASE / "local" / "dynamic04"
SOURCE = BASE / "local" / "vsr" / "src" / "semantic-router" / "pkg"
PIN = "85ec9a31b215bb3ea6e8da07e2217dede44d8ad3"
DIGEST = "b64984dfda1dbcf273aecce324c7de31c8a32faa71a71babd2c97bc8e6c75856"


def calibration():
    with (BASE.parent / "routefm-150/original/episodes.csv").open(encoding="utf8") as f:
        rows = [r for r in csv.DictReader(f) if r["split"] == "profile"]
    tasks = {r["task"] for r in rows}
    assert len(tasks) == 100 and len(rows) == 300
    assert not tasks.intersection(c["id"] for c in json.loads((BASE / "cases.json").read_bytes()))
    result = {}
    for arm in ("low", "medium", "high"):
        group = [r for r in rows if r["arm"] == arm]
        assert len(group) == 100 and {r["task"] for r in group} == tasks
        result[arm] = dict(solved=sum(int(r["solved"]) for r in group),
                           nano=sum(int(r["cost_nano"]) for r in group),
                           requests=sum(int(r["requests"]) for r in group))
    return result


def source():
    files = sorted([x for x in (SOURCE / "sessionpolicy").glob("*.go") if not x.stem.endswith("_test")] +
                   [SOURCE / f for f in ("extproc/router_learning_retention_move.go",
                                         "extproc/router_learning_effort_ladder.go",
                                         "classification/classifier_signal_conversation_outcomes.go")])
    if sha256(b"".join(x.read_bytes() for x in files)).hexdigest() != DIGEST:
        raise ValueError(f"Need unmodified LF source from {PIN}")
    tmp = CACHE / "build"
    tmp.mkdir(parents=True, exist_ok=True)
    (tmp / "go.mod").write_text("module pro\n\ngo 1.23\n", encoding="utf8")
    for file in files:
        if file.parent.name in ("sessionpolicy", "classification"):
            dest = tmp / file.parent.name
            dest.mkdir(exist_ok=True)
            shutil.copyfile(file, dest / file.name)
    (tmp / "classification" / "types.go").write_text(
        "package classification\ntype ConversationTurn struct{Role, Text string; WithToolResults bool}\n")
    # Compile the pinned rung selector and move functions with a single-model
    # adapter. All three available efforts are explicitly listed. No synthetic steps.
    steps = (SOURCE / "extproc/router_learning_effort_ladder.go").read_text()
    moves = (SOURCE / "extproc/router_learning_retention_move.go").read_text()
    def part(s, first, last):
        return s[s.index(first):s.index(last, s.index(first))]
    core = (part(steps, "type ladderPlace struct", "// stepEffortRank") +
            part(steps, "func placeAt(", "// acceptedEfforts") +
            part(moves, "type retentionMove struct", "// action is") +
            part(moves, "func (r *OpenAIRouter) ladderMove(", "// rungCandidates"))
    core = core.replace("config.ModelRef", "ModelRef").replace("selection.CandidateIdentity", "identity")
    core = re.sub(r"(config|headers)\.(RetentionMove\w+|LadderMove\w+)", r'"\2"', core)
    (tmp / "upstream.go").write_text("package main\n\n" + core, encoding="utf8")
    shutil.copyfile(HERE / "router.go", tmp / "router.go")
    (CACHE / "prior.json").write_text(json.dumps(calibration(), sort_keys=True) + "\n")
    return tmp


if __name__ == "__main__":
    tmp = source()
    tool = BASE / "local/vsr/go/bin" / ("go.exe" if os.name == "nt" else "go")
    env = dict(os.environ, GOCACHE=str(BASE / "local/vsr/gocache"), GOMAXPROCS="4",
               GOPROXY="off", CGO_ENABLED="0", GOARCH="amd64")
    for target in sys.argv[1:] or ["linux", "windows"]:
        binary = CACHE / ("router.exe" if target == "windows" else "router")
        sp.run([str(tool) if tool.exists() else "go", "build", "-trimpath", "-o", str(binary), "."],
               cwd=tmp, env=dict(env, GOOS=target), check=True)
        print(target, sha256(binary.read_bytes()).hexdigest(), flush=True)
