"""Hash-locked extraction and cross-build. Network access only with --fetch."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import urllib.request

if __package__:
    from . import gh_native as native
else:
    import gh_native as native


def archive(path, repo, rev, fetch):
    if not path.is_file() and fetch:
        tmp = path.with_suffix(".tmp")
        with urllib.request.urlopen(f"https://codeload.github.com/github/{repo}/tar.gz/{rev}", timeout=120) as r:
            with tmp.open("wb") as f:
                shutil.copyfileobj(r, f)
        tmp.replace(path)
    if not path.is_file():
        raise FileNotFoundError(f"Missing {path}. Fetch the pinned sources with --fetch.")
    return path


def extract(path, prefix, mapping, pins, out):
    wanted = {prefix + "/" + p: target for p, target in mapping.items()}
    with tarfile.open(path, mode="r|gz") as tar:
        for m in tar:
            if m.name not in wanted:
                continue
            name = wanted.pop(m.name)
            if not m.isfile() or m.size > 2_000_000:
                raise ValueError("unexpected type or size: " + m.name)
            raw = tar.extractfile(m).read()
            if hashlib.sha256(raw).hexdigest() != pins[name]:
                raise ValueError("wrong version: " + m.name)
            (out / name).write_bytes(raw)
            if not wanted:
                return
    raise ValueError(f"missing gh-aw source files: {sorted(wanted)}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--go", type=Path)
    opts = parser.parse_args()
    out = native.LOCAL
    out.mkdir(exist_ok=True, parents=True)
    awf = archive(out / "awf.tar.gz", "gh-aw-firewall", native.AWF, opts.fetch)
    gh_aw = archive(out.parent / "gh-aw.tar.gz", "gh-aw", native.GH_AW, opts.fetch)
    pins = {**native.GO, **native.JS, **native.LICENSES}
    go_files = [n for n in native.GO if n.endswith(".go")]
    files = {"containers/router/" + name: name for name in go_files}
    files["containers/router/routing/cost-balanced.json"] = "cost-balanced.json"
    files["containers/api-proxy/adaptive-select.js"] = "adaptive-select.js"
    files["LICENSE"] = "AWF-LICENSE.txt"
    extract(awf, "gh-aw-firewall-" + native.AWF, files, pins, out)
    files = {"actions/setup/js/" + name: name for name in native.JS if name.endswith(".cjs")}
    files["LICENSE"] = "GH-AW-LICENSE.txt"
    extract(gh_aw, "gh-aw-" + native.GH_AW, files, pins, out)
    native.verify(out, pins)

    local_go = out.parents[1] / "vsr" / "go" / "bin" / "go.exe"
    go = opts.go.resolve() if opts.go else (local_go if os.name == "nt" and local_go.exists() else "go")
    adapter = "gh_table_main.go"
    (out / adapter).write_bytes((native.HERE / adapter).read_bytes().replace(b"\r\n", b"\n"))
    environment = dict(os.environ, GOARCH="amd64", CGO_ENABLED="0", GO111MODULE="off",
                       GOTOOLCHAIN="local", GOEXPERIMENT="jsonv2", GOCACHE=str(out / "gocache"),
                       GOWORK="off", GOFLAGS="", GOPROXY="off", GOSUMDB="off", GOMAXPROCS="4")
    manifest = {"awf": native.AWF, "gh_aw": native.GH_AW, "adapter": native.digest(out / adapter),
                "go": subprocess.check_output([go, "version"], env=environment, text=True).strip(),
                "binary": {}}
    for target, name in [("linux", "gh-table"), ("windows", "gh-table.exe")]:
        print("Building", target, "amd64", flush=True)
        subprocess.run([go, "build", "-trimpath", "-buildvcs=false", "-ldflags=-s -w -buildid=",
                        "-o", name, adapter, *go_files], cwd=out, env=dict(environment, GOOS=target), check=True)
        manifest["binary"][name] = native.digest(out / name)
    print(json.dumps(manifest, indent=2), flush=True)
    (out / "gh_native_build.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
