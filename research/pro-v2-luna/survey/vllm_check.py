"""Independent native Balance check. Reads only the frozen DSL and opening signals."""
import csv
from collections import Counter
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import subprocess as sp
from .build_mom import BUILD, LOCAL, HERE, RECIPE
from .native_adapters import BIN

PINS = {
    "classifier_signal_systemone.go": "e7a1e1cd56518ddb4ef525363e82bf2383a10bd4a3ac155d976505cfb8060e1a",
    "numeric_predicate.go": "4dcda712e4dec86a1b53304f2e32fd696b0098415e42b2dd0fd2d81c5c3400bb",
    "classifier_projection_inputs.go": "14e2822aa7ec17c7085a6ce1de072e6ab9c2d59d5639582d9cbb2cc389f9564c",
    "classifier_projection_outputs.go": "1eebdb673981193e395ff836d2df9b6e853afd6b67b3803f7b554305d46adc2f",
    "classifier_signal_group_resolution.go": "5522e368cb8a72113a3187a02db5dd5ec868fbee04935a5b47626755329aa8f6",
}
PKG = "github.com/vllm-project/semantic-router/src/semantic-router/pkg"
EXT = ".exe" if os.name == "nt" else ""
NATIVE = BIN / ("balance-check" + EXT)
LIVE = BIN / ("mom-native" + EXT)

# Only convert the recorded answer fields to the original Answer type.
# The upstream rule owns the predicate and which evidence to publish.
PUBLISH = """
    sig := &SignalResults{SignalValues: make(map[string]float64), SignalConfidences: make(map[string]float64)}
    var system []string
    if len(profile.Signals.SystemOneRules)!=6 {panic("wrong rules")}
    for _, rule:= range profile.Signals.SystemOneRules {
        key:="systemone:"+rule.Name
        answer:=modelservice.Answer{Noul:q.Values[key], Score:q.Values[key]}
        switch rule.Name {
        case "task":
            if rule.EffectivePredicate()!=nil {panic("missing task probabilities")}
            answer.Choice=q.Task
        case "needs":
            answer.Probabilities=make(map[string]float64)
            for _,label:=range rule.Question.Labels {
                if v,ok:=q.Values[key+":"+label.Key];ok {answer.Probabilities[label.Key]=v}
            }
        default:
            if _,ok:=q.Values[key];!ok {panic(key)}
        }
        system=append(system,applySystemOneAnswer(sig,"systemone",rule,answer)...)
    }
"""
CONVERSATION = """
    if q.NoTools { signals.ConversationRules=nil }
    if q.Prior {signals.ConversationRules=append(signals.ConversationRules,"has_prior_answer")}
    if q.Wrong {signals.UserFeedbackRules=[]string{"wrong_answer"}}
    if q.Image {signals.InputModalityRules=[]string{"has_image"}}
    if q.Disabled {signals.ConversationRules=append(signals.ConversationRules,"tool_disabled")}
    if q.Required {signals.ConversationRules=append(signals.ConversationRules,"tool_required")}
"""


def build():
    target = BUILD / "checkBalance"
    target.mkdir(exist_ok=True)
    recipe = (BUILD / "survey/recipe.dsl").read_bytes()
    assert sha256(recipe).hexdigest() == RECIPE
    (target / "recipe.dsl").write_bytes(recipe)
    source = BUILD / "pkg/classification"
    parts = {}
    for name, pin in PINS.items():
        b = (source / name).read_bytes()
        assert sha256(b).hexdigest() == pin, name
        parts[name] = b.decode("utf8")
        if name == "numeric_predicate.go" or name.startswith("classifier_projection"):
            (target / name).write_bytes(b.replace(b"package classification", b"package main", 1))
    keys = parts["classifier_signal_group_resolution.go"]
    pos = keys.index("func signalConfidenceKey(")
    (target / "keys.go").write_bytes(("package main\n" + keys[pos:keys.index("\n}",pos)+2]).encode())
    body = parts["classifier_signal_systemone.go"]
    body = body[body.index("func applySystemOneAnswer("):]
    head = f'package main\nimport ("slices"; "strings"; "{PKG}/modelservice"; "{PKG}/config")\n'
    (target / "answer.go").write_bytes((head + body).encode())
    main = (HERE / "mom_main.go").read_text(encoding="utf8")
    main = main.replace('import (', f'import (\n"{PKG}/modelservice"', 1)
    main = main.replace("type Query struct {", "type Query struct {\nNoTools, Prior, Wrong, Image, Disabled, Required bool")
    main = main[:main.index("sig := &SignalResults")] + PUBLISH + main[main.index("if q.Brief"):]
    main = main[:main.index("// Translate the actual")] + main[main.index("signals := &decision.SignalMatches"):]
    main = main.replace("SignalValues: q.Values", "SignalValues: sig.SignalValues")
    main = main.replace("if q.Active {", CONVERSATION + "\nif q.Active {")
    assert "limit := range" not in main and "applySystemOneAnswer(" in main
    (target / "main.go").write_bytes(main.encode())
    tool = LOCAL / "vsr/go/bin" / ("go" + EXT)
    env = dict(os.environ, CGO_ENABLED="0", GOARCH="amd64", GOMAXPROCS="3",
               GOPATH=str(BUILD)+"-deps", GOCACHE=str(LOCAL / "vsr/gocache"))
    sp.run([str(tool) if tool.exists() else "go", "build", "-trimpath", "-mod=readonly", "-ldflags=-s -w",
            "-o", str(NATIVE), "./checkBalance"], env=env, cwd=BUILD, check=True)


def query(task="writing", difficulty=0, tools=0, use=0, facts=0, correction=0, deliberation=0,
          verification=0, **other):
    vals = {"needs:tools": tools, "needs:deliberation": deliberation, "needs:verification": verification,
            "difficulty": difficulty, "correction": correction, "tool_use": use, "precise_facts": facts}
    return dict(Values={"systemone:"+k:float(v) for k,v in vals.items()}, Task=task, **other)


def signals():
    csvpath = HERE.parent / "vsr/signals.csv"
    pins = json.loads((HERE / "versions.json").read_bytes())["files"]
    assert sha256(csvpath.read_bytes()).hexdigest() == pins["signals.csv"]
    with csvpath.open(encoding="utf8") as f:
        from .vela_extra import feature
        historical=list(csv.DictReader(f))
        extra=feature()
        assert len(historical)==63 and extra["sha256"] not in {r["sha256"] for r in historical}
        for row in historical+[extra]:
            assert row["dsl"] == RECIPE
            for active, tokens in ((False,0), (True,0), (True,200000)):
                yield query(row["task"], row["difficulty"], row["needs.tools"], row["tool_use"],
                            row["precise_facts"], row["correction"], row["needs.deliberation"],
                            row["needs.verification"], Active=active, Tokens=tokens, Brief=bool(int(row["brief"])))


def call(exe, rows):
    data = b"".join(json.dumps(q, allow_nan=False).encode()+b"\n" for q in rows)
    result = sp.run([str(exe)], input=data, stdout=sp.PIPE, check=True, timeout=60)
    outputs = [json.loads(s) for s in result.stdout.splitlines()]
    assert len(outputs) == len(rows)
    return outputs


def run():
    rows = list(signals())
    assert len(rows) == 64*3
    edges = []
    for name, value in (("use",.4),("tools",.5),("facts",.8),("difficulty",2),("correction",.6)):
        for v in (math.nextafter(value,0),value,math.nextafter(value,math.inf)):
            edges.append(query("stem" if name=="difficulty" else "writing",**{name:v}))
    for limit in (.4,.675,1.15):
        for d in (limit - 1e-9, limit, limit + 1e-9):
            edges.append(query(difficulty=d/.3))
    left, right = (call(exe,rows+edges) for exe in (LIVE,NATIVE))
    for k,(a,b) in enumerate(zip(left,right,strict=True)):
        assert a == b,(k,a,b)
    print("PASS",len(rows),"Vela comparisons and",len(edges),"synthetic edges (score/band/lane)")
    print("Opening lanes",dict(Counter(v["lane"] for v in right[:len(rows):3])))
    paths = [
        ("long_context",query(Tokens=200000,Active=True,Image=True)),
        ("vision",query(Image=True,Active=True)),
        ("recovery",query(Prior=True,Wrong=True,correction=.6)),
        ("agentic",query(Prior=True,Wrong=True,correction=.6,Active=True)),
        ("agentic",query(use=.4)), ("agentic",query(tools=.5)),
        ("agentic",query(Required=True)), ("fast",query("agentic",NoTools=True)),
        ("fast",query("agentic",Disabled=True)),
        ("facts",query(facts=.8)), ("frontier",query(difficulty=4,facts=.8)),
        ("code",query("code",difficulty=2.8)), ("hard",query("stem",difficulty=2)),
        ("standard",query(difficulty=2)), ("fast",query(difficulty=2,Brief=True)),
        ("fast",query(Prior=True,Wrong=True,correction=math.nextafter(.6,0))),
    ]
    for (target,q),actual in zip(paths,call(NATIVE,[q for _,q in paths]),strict=True):
        assert actual["lane"]==target,(target,q,actual)
    print("PASS",len(paths),"priority examples covering",len(set(a for a,_ in paths)),"Balance routes")


if __name__ == "__main__":
    build()
    run()
