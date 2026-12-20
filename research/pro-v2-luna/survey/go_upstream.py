"""Run selected upstream Go tests offline, from pinned archives in a disposable tree."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile

LOCAL = Path(__file__).resolve().parents[1] / "local"
VSR = LOCAL / "vsr/vsr.tgz"
AWF = LOCAL / "survey05/gh-native/awf.tar.gz"
CACHE = LOCAL / "survey05/vllm-deps/pkg/mod/cache/download"
GO = LOCAL / "vsr/go/bin" / ("go.exe" if os.name == "nt" else "go")
PINS = {
    VSR: ("semantic-router-85ec9a31b215bb3ea6e8da07e2217dede44d8ad3",
          "d5ab186a5980755f9a11577ad64b9f6947ba6e130cf9208937a8eaed1455aaf9"),
    AWF: ("gh-aw-firewall-3381f70dbeb470e488e07b02e2672bafbbef0dd0",
          "ad98df51721be41357aadf1a4d3f6515daf3a5c12c280c431ad9450f71766f0a"),
}
MODULE = "src/semantic-router/"
ASSETS = "config/recipes/built-in/latest/mom-v1/"


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def extract(path, root, keep):
    """Verify before extraction. Only regular files from the pinned tree qualify."""
    top, expected = PINS[path]
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1048576), b""):
            h.update(block)
        if h.hexdigest() != expected:
            raise ValueError(f"Wrong archive: {path}")
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r|gz") as archive:
            for m in archive:
                if not m.isfile():
                    continue
                prefix, name = m.name.split("/", 1)
                if prefix != top or not (root / name).resolve().is_relative_to(root):
                    raise ValueError(f"Unexpected archive entry: {m.name}")
                if keep(name):
                    write(root / name, archive.extractfile(m).read())


def excerpt(path, header, start, end=None):
    """Use exact declarations from mixed files, dropping unrelated imports/functions."""
    data = path.read_bytes()
    first = data.index(start)
    last = data.index(end, first) if end else len(data)
    write(path, header + data[first:last])


def firewall(root):
    # All tests in the three target files are run. The two table tests that
    # check validate-data also use the unchanged command and its test helper.
    files = set(("main cli logging classify contract decode heuristics route table "
                 "heuristics_test route_test table_test cli_test").split())
    wanted = {f"{name}.go" for name in files} | {
        "go.mod", "go.sum", "testdata/parity/labels.json",
        "routing/cost-balanced.json", "routing/cost-economy.json", "routing/cost-robust.json",
    }
    extract(AWF, root, lambda name: name.startswith("containers/router/") and
            name.removeprefix("containers/router/") in wanted)
    folder = root / "containers/router"
    excerpt(folder / "cli_test.go", b'package main\nimport ("strings"; "testing")\n',
            b"type cliResult struct", b"func bundledTables(")
    # The offline command cannot launch an HTTP service or check a URL.
    write(folder / "offline.go", b'''package main
import ("io"; "os")
func serve(*command, func(string) string, io.Writer, <-chan os.Signal) int { panic("serve excluded") }
func healthcheck(string, io.Writer) int { panic("healthcheck excluded") }
''')
    return folder


CLASS_FILES = set("""
classifier classifier_projections classifier_projection_inputs classifier_projection_order
classifier_projection_outputs classifier_projection_trace classifier_signal_results
classifier_signal_decision classifier_signal_usage privacy_evidence
classifier_signal_group_resolution classifier_signal_metadata
""".split())
VSR_TESTS = {
    "classification": ("builtin_recipe_policy", "classifier_projections",
                       "classifier_projection_unknown", "classifier_projection_decision"),
    "config": ("mom_asset", "validator_projection", "maintained_asset_contract"),
    "dsl": ("recipe_delivery_contract",),
}
LIMIT = {
    "classification": CLASS_FILES,
    "embedding": {"provider", "set"},
    "selection": {"candidate_budget_error", "candidate_request", "candidate_requirements",
                  "output_contract", "selection_result"},
}


def vsr_file(name):
    if name in {MODULE+"go.mod", MODULE+"go.sum", ASSETS+"config.yaml", ASSETS+"recipe.dsl"}:
        return True
    if not name.startswith(MODULE+"pkg/") or "/testdata/" in name:
        return False
    pkg, _, filename = name.removeprefix(MODULE+"pkg/").rpartition("/")
    if filename.endswith("_test.go"):
        return filename.removesuffix("_test.go") in VSR_TESTS.get(pkg, ())
    if pkg in LIMIT:
        return filename.endswith(".go") and filename[:-3] in LIMIT[pkg]
    return True


def semantic_router(root):
    extract(VSR, root, vsr_file)
    folder = root / MODULE
    pkg = folder / "pkg"
    # Keep classifier.go, the routing engine, and all selected tests intact.
    # None of the tests initializes these unrelated backend fields.
    opaque = ("classifierModelRuntime KeywordClassifier LanguageClassifier ContextClassifier "
              "windowPaces windowVerdicts sharedWindowVerdicts overloadGates "
              "CalibratedTokenCounter AuthzClassifier").split()
    write(pkg / "classification/offline.go", ("package classification\n" +
          "".join(f"type {name} struct{{}}\n" for name in opaque)).encode())
    parts = (
        ("classification/classifier_signal_group_resolution.go", b'package classification\n',
         b"func signalConfidenceKey(", None),
        ("classification/classifier_signal_metadata.go", b'package classification\nimport "strings"\n',
         b"func signalRuleUsed(", b"func metadataRuleMatches("),
        ("config/maintained_asset_contract_test.go", b'package config\nimport ("os"; "path/filepath"; "testing")\n',
         b"func mustReadRepoFile(", b"func decodeYAMLMap("),
        ("embedding/set.go", b'package embedding\nimport ("io"; "sync")\n',
         b"type Set struct", b"func NewSet("),
        ("selection/selection_result.go", b'package selection\nimport "errors"\n',
         b"var (", b"// ValidateSelectionResult"),
    )
    for name, header, start, end in parts:
        excerpt(pkg/name, header, start, end)
    # go-cmp is absent from the offline cache. Diff is only a failure message
    # argument AFTER the test found unequal DSL bytes. Fail closed if reached.
    diag = folder / "diagnostic"
    write(diag / "go.mod", b"module github.com/google/go-cmp\n\ngo 1.25.0\n")
    write(diag / "cmp/diff.go", b'''package cmp
func Diff(string, string) string { panic("upstream canonical DSL mismatch, diff unavailable offline") }
''')
    write(folder/"offline.mod", (folder/"go.mod").read_bytes() +
          b"\nreplace github.com/google/go-cmp => ./diagnostic\n")
    shutil.copyfile(folder/"go.sum", folder/"offline.sum")
    return folder


def environment(root):
    # Keep caches, dependency extraction, telemetry preferences and t.TempDir
    # under the private directory. Do not point GOMODCACHE at the live cache.
    env = dict(os.environ, GOMAXPROCS="4", GOFLAGS="", GO111MODULE="on",
               GOENV="off", GOWORK="off", GOTOOLCHAIN="local", CGO_ENABLED="0",
               GOPROXY="off", GONOPROXY="none", GOPRIVATE="", GOSUMDB="off",
               GOVCS="*:off", GOAUTH="off", GOTELEMETRY="off", GOEXPERIMENT="",
               GOCACHE=str(root/"build"), GOPATH=str(root/"gopath"), GOMODCACHE=str(root/"mod"))
    for key in ("TMP", "TEMP", "TMPDIR", "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA",
                "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "GOTMPDIR"):
        env[key] = str(root)
    for key in ("GOOS", "GOARCH", "GOROOT", "GOCACHEPROG", "GODEBUG"):
        env.pop(key, None)
    return env


def run_suite(go, env, cwd, packages, match, expected, subtests, *, verbose):
    cmd = [go, "test", "-mod=readonly", "-count=1", "-json", "-timeout=120s", "-run", match]
    if cwd.name == "semantic-router":
        cmd.append("-modfile=offline.mod")
    else:
        env = dict(env, GOEXPERIMENT="jsonv2")
    print("Running", " ".join(cmd[1:]+packages), flush=True)
    proc = subprocess.run(cmd+packages, cwd=cwd, env=env, capture_output=True, timeout=420)
    lines = [json.loads(b) for b in proc.stdout.splitlines()]
    if proc.returncode or any(e["Action"] in ("skip", "fail") for e in lines):
        print(proc.stderr.decode("utf8", "replace"))
        print("".join(e.get("Output", "") for e in lines if
                      e["Action"] == "build-output" or "PASS:" not in e.get("Output","") and
                      "=== RUN" not in e.get("Output",""))[-5000:])
        raise RuntimeError(f"Go suite failed or skipped cases in {cwd.name}")
    passed = [e["Test"] for e in lines if e["Action"] == "pass" and "Test" in e]
    top = [t for t in passed if "/" not in t]
    children = Counter(t.split("/")[0] for t in passed if "/" in t)
    if len(top) != expected or len(set(passed)) != len(passed):
        raise ValueError(f"Unexpected test selection: {top}")
    if dict(children) != subtests:
        raise ValueError(f"Unexpected subtest inventory: {children}")
    if verbose:
        print("\n".join("PASS "+name for name in passed))
    print(f"{cwd.name}: {len(top)} tests, {len(passed)-len(top)} subtests")
    for test, count in children.items():
        print(f"  {test}: {count} subtests")
    return len(top), len(passed)-len(top)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--go", type=Path, default=GO)
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--only", choices=("awf", "vsr"))
    args = parser.parse_args()
    go = str(args.go.resolve(strict=True))
    with tempfile.TemporaryDirectory(prefix="go-upstream-") as tmp:
        root = Path(tmp).resolve()
        env = environment(root)
        version = subprocess.check_output([go, "version"], env=env, cwd=root, text=True).strip()
        print(version, flush=True)
        if not re.match(r"go version go1\.27(?:\.| )", version):
            raise ValueError("Use Go 1.27")
        counts = []
        if args.only != "vsr":
            awf_children = dict(TestLabelsParity=419, TestParseTableRejections=51,
                                TestParseDecisionTableRejections=10,
                                TestServiceRequiresSharedDecisionContract=4, TestLoadService=6)
            counts.append(run_suite(go, env, firewall(root/"awf"), ["."], "^Test", 35,
                                    awf_children, verbose=args.verbose))
        if args.only != "awf":
            shutil.copytree(CACHE, root/"mod/cache/download")
            selection = ("^(TestBuiltinBalanceEffortLanes|TestBuiltinHardNamedToolRequiresCapableCandidate|"
                         "TestMoMRecipeDocumentContract|TestBuiltinRecipeDSLMergePreservesLearningDefaults|"
                         "TestApplyProjections.*|TestProjection.*|TestALabelled.*|TestTopological.*|"
                         "TestValidateProjectionMapping.*|TestParseRoutingYAMLBytesAcceptsRawValueSource)$")
            vsr_children = dict(TestBuiltinBalanceEffortLanes=33,
                                TestBuiltinHardNamedToolRequiresCapableCandidate=4,
                                TestValidateProjectionMappingAcceptsSupportedMethods=3)
            counts.append(run_suite(go, env, semantic_router(root/"vsr"),
                                    ["./pkg/classification", "./pkg/config", "./pkg/dsl"],
                                    selection, 32, vsr_children, verbose=args.verbose))
        print("Total: %d tests, %d subtests" % tuple(map(sum, zip(*counts))))


if __name__ == "__main__":
    main()
