"""Read-only Gh-aw/AWF counterfactual with the three native OpenAI Luna offers.

batch accepts text+difficulty dictionaries, opening+signal dictionaries or
(opening, signal) pairs. from_hashes resolves exact public prompts only.
Neither entry point loads the benchmark grades or uses an LLM. A local Go
1.27 toolchain is required to link the pinned, unchanged AWF sources.
"""
from __future__ import annotations

import csv
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import tempfile

if __package__:
    from . import gh_native as native
else:
    import gh_native as native


LUNA = "openai/gpt-6-luna"
VSR = native.LOCAL.parents[1] / "vsr"

# This temporary CLI replaces only main.go. The actual label inference, table
# parsing, filtering and scoring are upstream Go. Matrix mode lets tests exercise
# cells unreachable by the heuristic labeler, including review and unknown.
DRIVER = r"""
package main

import (
    "encoding/json"
    "fmt"
    "math"
    "os"
    "strings"
)

const version = "0.6.1"
const luna = "openai/gpt-6-luna"

type Inquiry struct {
    Text string
    Difficulty float64
}

func main() {
    t, err := LoadTable(os.Args[1])
    if err != nil { panic(err) }
    if t.Profile != (Profile{GoalCost, ModeBalanced}) || t.LabelCells() != 240 {
        panic("wrong table")
    }
    out := json.NewEncoder(os.Stdout)
    bits := map[Effort]int{EffortLow:1, EffortMedium:2, EffortHigh:4}
    unclassified := os.Args[2] == "defaults"
    run := func(labels Labels, text string, mask int, allOpenAI bool) {
        var offers []ModelCandidate
        for _, pair := range t.Pairs {
            if bits[pair.Effort]&mask == 0 { continue }
            if pair.Model != luna && !(allOpenAI && strings.HasPrefix(pair.Model,"openai/")) { continue }
            offers = append(offers, ModelCandidate{ID:fmt.Sprint(len(offers)),Model:pair.Model,Effort:pair.Effort})
        }
        var classifier *ClassifierOutput
        if !unclassified {
            classifier = &ClassifierOutput{Labels:labels,Mode:RecommendBalanced}
        }
        answer, err := t.Route(&RouteRequest{
            Objective:&t.Profile,
            Conversation:[]Message{{Role:RoleUser,Parts:[]Part{{Text:&text}}}},
            Classification:classifier,
            Models:offers,
        })
        if err != nil { panic(err) }
        ranked := make([]string,len(answer.RankedChoices))
        for i,c := range answer.RankedChoices { ranked[i] = c.Pair().String() }
        first := answer.RankedChoices[0].Pair()
        if err := out.Encode(map[string]any{
            "label":labels.Key(), "source_pair":first.String(), "effort":first.Effort,
            "position":t.positions[labels.Key()][first], "ranked":ranked,
            "all_openai":allOpenAI,"mask":mask,
        }); err != nil { panic(err) }
    }
    if os.Args[2] == "matrix" {
        for _, a := range TaskTypes {
            for _, b := range TaskScopes {
                for _, c := range TaskComplexities {
                    labels := Labels{TaskType:a,Scope:b,TaskComplexity:c}
                    for mask:=1; mask<=7; mask++ {
                        run(labels,"synthetic",mask,false)
                        run(labels,"synthetic",mask,true)
                    }
                }
            }
        }
        return
    }
    var items []Inquiry
    if err := json.NewDecoder(os.Stdin).Decode(&items); err != nil { panic(err) }
    for _, r := range items {
        labels := InferLabels(r.Text)
        if unclassified {
            run(labels,r.Text,7,true)
            run(labels,r.Text,7,false)
            continue
        }
        labels.TaskComplexity = TaskComplexities[int(math.Round(r.Difficulty))]
        run(labels,r.Text,7,false)
    }
}
"""


def _run(requests, *, matrix=False, defaults=False):
    if defaults and matrix:
        raise ValueError("the label matrix requires an explicit classification")
    root = native.root()
    native.verify(root, native.GO)
    tool = VSR / "go" / "bin" / ("go.exe" if os.name == "nt" else "go")
    go = str(tool) if tool.is_file() else "go"
    env = dict(os.environ, GOTOOLCHAIN="local", CGO_ENABLED="0", GO111MODULE="off",
               GOPROXY="off", GOSUMDB="off", GOWORK="off", GOFLAGS="", GOEXPERIMENT="jsonv2",
               GOMAXPROCS="2", GOTELEMETRY="off")
    with tempfile.TemporaryDirectory(prefix="gh-luna-audit-") as tmp:
        tmp = Path(tmp)
        for name in native.GO:
            (tmp / name).write_bytes((root / name).read_bytes())
        native.verify(tmp, native.GO)
        (tmp / "main.go").write_text(DRIVER, encoding="utf8")
        command = [go, "run", "-buildvcs=false", "-trimpath", ".", "cost-balanced.json",
                   "matrix" if matrix else "defaults" if defaults else "batch"]
        proc = subprocess.run(command, input=json.dumps(requests, allow_nan=False).encode(),
                              cwd=tmp, env=env, capture_output=True, timeout=360)
        if proc.returncode:
            raise RuntimeError("AWF Go audit failed: " + proc.stderr.decode(errors="replace")[:1000])
        return [json.loads(line) for line in proc.stdout.splitlines()]


def batch(items) -> list[dict]:
    """Run native Table.Route for Luna Low/Medium/High in the caller's order."""
    requests, hashes = [], []
    for item in items:
        if isinstance(item, dict) and "opening" in item:
            opening, signal = item["opening"], item["signal"]
        elif isinstance(item, dict):
            opening, signal = item["text"], item
        else:
            opening, signal = item
        requests.append(native._query(opening, signal))
        digest = sha256(opening.encode()).hexdigest()
        if signal.get("sha256", digest) != digest:
            raise ValueError("signal does not match this opening")
        hashes.append(digest)
    if not requests:
        return []
    result = _run(requests)
    rankings = json.loads((native.root() / "cost-balanced.json").read_bytes())["rankings"]
    indices = {key: i for i, r in enumerate(rankings) for key in r["applies_to"]}
    expected = {LUNA + ":" + effort for effort in native.LEVELS}
    for row, rec, key in zip(result, requests, hashes, strict=True):
        if (len(row["ranked"]) != 3 or set(row["ranked"]) != expected or
                row["source_pair"] != row["ranked"][0] or row["source_pair"] != LUNA + ":" + row["effort"]):
            raise ValueError("unexpected AWF ranking")
        row.update(opening_sha256=key, difficulty=rec["difficulty"], reason="luna_cost_balanced",
                   ranking=indices[row["label"]])
    return result


def resolve(hashes):
    """Resolve only exact openings, including the separately authenticated case 39 addendum."""
    with (native.HERE.parent / "vsr" / "signals.csv").open(encoding="utf8") as f:
        signals = {r["sha256"]: r for r in csv.DictReader(f)}
    texts = {r["opening"] for r in json.loads((VSR / "boundaries.json").read_bytes())}
    prompts = {sha256(m.encode()).hexdigest(): m for m in texts}
    hashes = list(hashes)
    if set(hashes) - set(prompts) and __package__:
        from . import vela_extra, vela_opening
        if set(hashes) - set(prompts) == {vela_extra.AFTER}:
            actual = (vela_opening.FOLDER / "vela-39.opening").read_bytes().decode()
            vela_opening.confirm(prompts[vela_opening.BEFORE], actual)
            prompts[vela_extra.AFTER] = actual
            signals[vela_extra.AFTER] = vela_extra.feature()
    resolved = [(prompts[h], signals[h]) for h in hashes]
    if any(sha256(p.encode()).hexdigest()!=h for (p,_),h in zip(resolved,hashes,strict=True)):
        raise ValueError("opening hash mismatch")
    return resolved


def from_hashes(hashes) -> list[dict]:
    return batch(resolve(hashes))
