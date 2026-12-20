"""Run the frozen vLLM session-policy and effort-ladder Go tests without a network."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import go_upstream as up

EXTRA = up.LOCAL / "survey05/vllm-session-deps"
MOD = "github.com/vllm-project/semantic-router/src/semantic-router/pkg/"
FRAGMENTS = {"systemone/continuity.yaml", "systemone/feedback.yaml",
             "systemone/task-type.yaml", "keyword/session-cues.yaml"}
MIXED = {
    "classification": ("classifier_signal_conversation", "classifier_signal_conversation_outcomes",
                       "classifier_signal_systemone", "numeric_predicate", "keyword_text"),
    "selection": ("candidate",),
    "extproc": ("router_learning_effort_ladder", "router_learning_retention_move", "request_candidate",
                "req_filter_reason_selection", "reasoning_effort_policy", "router_learning_tool_turn_hold",
                "session_policy_decision"),
}
TESTS = {
    "classification": ("classifier_signal_conversation", "classifier_signal_conversation_outcomes"),
    "config": ("session_policy_task_type", "validator_decision_retention", "canonical_reasoning_effort_policy"),
    "dsl": ("retention", "routing_scopes"),
    "selection": ("candidate",),
    "extproc": ("effort_ladder_moves", "router_learning_retention_move", "session_policy_decision",
                "session_policy_apply", "session_routing_memory", "session_fresh_gate"),
}


def include(name):
    if name in {up.MODULE+"go.mod", up.MODULE+"go.sum"}:
        return True
    if not name.startswith(up.MODULE+"pkg/"):
        return name.startswith("config/fragments/signal/") and name.removeprefix("config/fragments/signal/") in FRAGMENTS
    pkg, _, file = name.removeprefix(up.MODULE+"pkg/").rpartition("/")
    if pkg.startswith("sessionpolicy/") or pkg == "sessionpolicy":
        return True  # including the original replay CSV
    if file.endswith("_test.go"):
        return file[:-8] in TESTS.get(pkg, ())
    if pkg in MIXED:
        return file.endswith(".go") and (file[:-3] in MIXED[pkg] or
                                        pkg == "classification" and file.startswith("keyword_classifier"))
    return "/testdata/" not in name


def check_experiment_pin(pkg):
    """Compare the unmodified upstream files to experiment 004's existing source digest."""
    build = (up.LOCAL.parent/"dynamic/build.py").read_text(encoding="utf8")
    commit = up.PINS[up.VSR][0].removeprefix("semantic-router-")
    files = sorted([p for p in (pkg/"sessionpolicy").glob("*.go") if not p.name.endswith("_test.go")] +
                   [pkg/f for f in ("extproc/router_learning_retention_move.go",
                                    "extproc/router_learning_effort_ladder.go",
                                    "classification/classifier_signal_conversation_outcomes.go")])
    digest = hashlib.sha256(b"".join(p.read_bytes() for p in files)).hexdigest()
    if f'PIN = "{commit}"' not in build or f'DIGEST = "{digest}"' not in build:
        raise ValueError("Experiment 004 and archive disagree")
    print("Experiment 004 source digest:", digest, flush=True)


def declarations(path, imports, *spans):
    """Retain original declarations from mixed files. No test body or function is rewritten."""
    data = path.read_bytes()
    internal = {"config", "llmprotocol", "sessionpolicy", "headers", "selection", "observability/logging"}
    names = [MOD+i if i in internal else i for i in imports.split()]
    chunks = [("package " + path.parent.name + "\nimport (\n" +
               "".join(f'"{i}"\n' for i in names) + ")\n").encode()]
    for span in spans:
        if isinstance(span, str):
            start = data.index(b"\nfunc "+span.encode()+b"(") + 1
            stop = data.index(b"\n}", start) + 2
        else:
            first, last = span
            start = data.index(first.encode())
            stop = data.index(last.encode(), start) if last else len(data)
        chunks.append(data[start:stop])
    up.write(path, b"\n\n".join(chunks)+b"\n")


def isolated_packages(pkg):
    # The production config parser, sessionpolicy, DSL, protocol, headers and
    # their dependencies are consumed as published, including all YAML fragments.
    d = pkg/"classification"
    declarations(d/"classifier_signal_systemone.go", "", ("type ConversationTurn struct", "// The labels of"))
    declarations(d/"classifier_signal_conversation.go", "encoding/json strconv strings config llmprotocol",
                 ("type ConversationFacts struct", "func (c *Classifier) evaluateConversationSignal"),
                 ("func resolveConversationValue(", None))
    declarations(pkg/"selection/candidate.go", "config", ("type CandidateID struct", "// CandidateScore retains"))
    declarations(pkg/"selection/candidate_test.go", "testing config", "TestCandidateIdentityUsesControlValues")
    declarations(pkg/"dsl/routing_scopes_test.go", "testing strings reflect config",
                 ("const scopedRoutingDSL", "func TestCompileAndDecompileRoutingScopes"),
                 "TestEntrypointReasoningEffortPolicyRoundTrip")
    d = pkg/"extproc"
    declarations(d/"router_learning_retention_move.go", "config headers selection",
                 ("type retentionMove struct", "// action is"), ("func (r *OpenAIRouter) ladderMove(", "// rungCandidates"))
    declarations(d/"router_learning_tool_turn_hold.go", "config selection", "candidateWithIdentity")
    declarations(d/"request_candidate.go", "config", "candidateModelIdentity")
    declarations(d/"req_filter_reason_selection.go", "config",
                 ("func (r *OpenAIRouter) getReasoningEffort(", "func (r *OpenAIRouter) getReasoningMode("),
                 ("func reasoningFamilyAllowsEffort(", "func (r *OpenAIRouter) reasoningModeForDecision("),
                 ("func (r *OpenAIRouter) getModelReasoningFamily(", None))
    declarations(d/"reasoning_effort_policy.go", "slices llmprotocol", ("var effortOrder =", "// reasoningEffortSource"))
    declarations(d/"session_policy_decision.go", "config sessionpolicy sync observability/logging",
                 ("var sessionPriors sync.Map", "// decideSessionPolicy"))
    declarations(d/"router_learning_retention_move_test.go", "testing config", "TestNextRungMovesOneRungAtATime")
    require = "testing config github.com/stretchr/testify/require "
    declarations(d/"effort_ladder_moves_test.go", require+"headers llmprotocol",
                 ("const effortLadderRefs =", "// effortStep is"), "effortRef", "TestEachLadderStepsFailover",
                 "TestAStepUpKeepsTheModelWhereItsRungListsIt", "TestAMovePastTheTopTakesOnlyTheEffortsTheModelAccepts",
                 "TestAProviderBindingNarrowsTheEffortsAModelAccepts", "TestAKeptEffortFitsTheProviderBinding")
    declarations(d/"session_policy_apply_test.go", require+"strings", "TestTheSessionPolicyModesAreChecked")
    declarations(d/"session_fresh_gate_test.go", require+"strings regexp", "gateQuestion", "freshGateConfig",
                 ("const freshGateLadder =", "// In apply mode"), "TestTheFreshGateConfigIsChecked")
    declarations(d/"session_routing_memory_test.go", require+"strings os path/filepath runtime",
                 "sessionQuestion", "sessionMemoryConfig", "TestTheSessionMemoryInputNeedsTheSessionPolicy")
    declarations(d/"session_policy_decision_test.go", require+"strings sessionpolicy",
                 "observedPolicyConfig", ("const inlinePriors =", "// Rates in the config"),
                 "TestTheSessionPolicyConfigIsChecked", "TestInlinePriorsAreThePolicysRates")
    # Only the five direct ladder unit tests call this helper. All ignore its
    # second result. Avoid creating an unused classifier, scripted roles or server.
    up.write(d/"offline.go", f'''package extproc
import "{MOD}config"
type OpenAIRouter struct {{ Config *config.RouterConfig }}
'''.encode())
    up.write(d/"offline_test.go", f'''package extproc
import ("testing"; "{MOD}config")
func agentSessionRouter(t *testing.T, yaml string, _ ...string) (*OpenAIRouter, any) {{
    t.Helper()
    cfg, err := config.ParseYAMLBytes([]byte(yaml))
    if err != nil {{ t.Fatalf("ParseYAMLBytes() error = %v", err) }}
    return &OpenAIRouter{{Config: cfg}}, nil
}}
'''.encode())


def read_defaults(go, cwd, env):
    """Print the real defaults separately. No new assertions count as upstream tests."""
    up.write(cwd/"probe/main.go", f'''package main
import (
    "encoding/json"
    "os"
    "{MOD}config"
    "{MOD}sessionpolicy"
)
func main() {{
    enabled := true
    empty := config.RouterLearningProtectionConfig{{}}
    active := config.RouterLearningProtectionConfig{{SessionPolicy: &config.SessionPolicyConfig{{Enabled: &enabled}}}}
    p := active.EffectiveSessionPolicy()
    if err := json.NewEncoder(os.Stdout).Encode(map[string]any{{
        "enabled_when_omitted": empty.EffectiveSessionPolicy().Enabled,
        "mode_if_enabled": p.Mode, "max_bytes": p.MaxBytes, "ttl_seconds": p.TTL.Seconds(),
        "params": sessionpolicy.DefaultParams(), "priors": sessionpolicy.DefaultPriors(),
    }}); err != nil {{ panic(err) }}
}}
'''.encode())
    result = subprocess.check_output([go, "run", "-mod=readonly", "./probe"], cwd=cwd, env=env, timeout=120)
    print("Upstream defaults (diagnostic only):", json.dumps(json.loads(result), sort_keys=True))


def run(go, root, verbose):
    env = up.environment(root)
    env.pop("SESSION_POLICY_REPLAY_CSV", None)
    version = subprocess.check_output([go, "version"], env=env, cwd=root, text=True).strip()
    if not re.match(r"go version go1\.27(?:\.| )", version):
        raise ValueError("Use Go 1.27")
    print(version, flush=True)
    for cache in (up.CACHE, EXTRA):
        shutil.copytree(cache, root/"mod/cache/download", dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("*.lock", "*.ziphash"))
    up.extract(up.VSR, root/"vsr", include)
    cwd = root/"vsr"/up.MODULE
    pkg = cwd/"pkg"
    check_experiment_pin(pkg)
    isolated_packages(pkg)
    packages = ("sessionpolicy", *TESTS)
    tests = {(p, name.decode()) for p in packages for f in (pkg/p).glob("*_test.go")
             for name in re.findall(rb"(?m)^func (Test\w+)\(", f.read_bytes())}
    cmd = [go, "test", "-mod=readonly", "-count=1", "-json", "-timeout=120s", "-run", "^Test",
           *("./pkg/"+p for p in packages)]
    print("Running", " ".join(cmd[1:]), flush=True)
    proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, timeout=420)
    events = [json.loads(line) for line in proc.stdout.splitlines()]
    passed = [(e["Package"].rsplit("/", 1)[-1], e["Test"]) for e in events
              if e["Action"] == "pass" and "Test" in e]
    top = Counter(p for p, name in passed if "/" not in name)
    children = Counter(p for p, name in passed if "/" in name)
    for p in packages:
        print(f"{p}: {top[p]} tests, {children[p]} subtests")
    for e in events:
        if e.get("Test") == "TestReplayKeepsEverySessionBounded" and "replay_test.go:" in e.get("Output", ""):
            print(e["Output"].strip())
    if verbose:
        print("\n".join("PASS "+p+"/"+name for p, name in passed))
    if proc.returncode or any(e["Action"] in {"skip", "fail"} for e in events):
        print(proc.stderr.decode("utf8", "replace"))
        print("".join(e.get("Output", "") for e in events if not e.get("Output", "").lstrip().startswith(("=== ", "--- PASS:")))[-4800:])
        raise RuntimeError("Go tests failed or skipped")
    actual = {(p, name) for p, name in passed if "/" not in name}
    if tests != actual or len(set(passed)) != len(passed):
        raise ValueError(f"Unexpected test inventory: {tests ^ actual}")
    if (top != dict(sessionpolicy=25, classification=20, config=6, dsl=7, selection=1, extproc=11)
            or children != dict(sessionpolicy=4, classification=80, config=19, dsl=9)):
        raise ValueError(f"Unexpected package counts: {top}, {children}")
    read_defaults(go, cwd, env)
    print(f"Total: {len(actual)} tests, {sum(children.values())} subtests")


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--go", type=Path, default=up.GO)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="vsr-session-") as tmp:
        run(str(args.go.resolve(strict=True)), Path(tmp).resolve(), args.verbose)


if __name__ == "__main__":
    main()
