"""Extract byte-exact routing functions at the pinned CodeWhale revision. Python 3.11+."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
import argparse
import json
import shutil
import tarfile
import tomllib
import urllib.request

HERE = Path(__file__).resolve().parent
CACHE = HERE.parents[1] / "local" / "survey05"
REV = "c6db6999fe5a516ddb2d6a38f6fdc50e032985ab"
ENGINE = "crates/engine/src/"
ROUTER = ENGINE + "model_routing.rs"
INVENTORY = ENGINE + "model_inventory.rs"
EFFORT = ENGINE + "reasoning_preference.rs"
HASHES = {
    ROUTER: "a74cd9efa834729d2cbb205aa509a1b058c1d81da2ff25db0068cbf61c763f0d",
    INVENTORY: "3b84782e466d123c24476bde09f0024477d56933cfde697218ff4224c52abad5",
    EFFORT: "eb25259100cdedf25abc2f5ccf3adb2c0a8c6dd62f80f40dcb8beb245cd8fb94",
    ENGINE + "auto_reasoning.rs": "aebdc9dd9d6a735c2efec4ed2150ebe4ffa7196e9e5f405be52b9eea58a6bd1f",
    ENGINE + "client/system_one.rs": "c6b77c5de7604681517f95a93d76835d1d44b79fccf450b4b1aae9b18b17066b",
    "crates/runtime/src/config.rs": "fcf02de0878687a0ba5423f63be2a45ea3f1a628ed4cf6c4bc89f686696d867a",
    "crates/config/src/settings_schema.rs": "c25aac1ea8882187ab6b013c75261335c590bc38ec63b6bad16f350101a1ba25",
    "crates/models/src/auto_route_evidence.rs": "d997b97410bcdd7dcc2b05f18d24ada50f1e1223f4495a0fadc0b9558e58af8e",
    "LICENSE": "25b5d5a7553af7604772f65aac936540d7e9f5562a9e6a8ca9d02e4f628e9d51",
    "Cargo.lock": "7b6061484dc3c30a92f15caa134d5094c6f7430d24a0b767d5fbcfd737c49a5b",
}


def check(data, digest, label):
    if sha256(data).hexdigest() != digest:
        raise ValueError("Wrong upstream hash for " + label)


def read_sources(path):
    prefix = f"Codewhale-{REV}/"
    files = {}
    with tarfile.open(path) as archive:
        for entry in archive:
            if entry.name.startswith(prefix) and entry.isfile():
                name = entry.name[len(prefix):]
                if name in HASHES:
                    data = archive.extractfile(entry).read()
                    check(data, HASHES[name], name)
                    files[name] = data
    if files.keys() != HASHES.keys():
        raise ValueError("Missing pinned sources " + str(HASHES.keys() - files.keys()))
    return files


def source(files):
    excerpts = []

    def part(name, first, last):
        chunk = b"".join(files[name].splitlines(keepends=True)[first-1:last])
        excerpts.append(dict(file=name, first=first, last=last, sha256=sha256(chunk).hexdigest()))
        return f"// CodeWhale {name} L{first}-{last}\n" + chunk.decode()

    code = [
        part("crates/runtime/src/config.rs", 1460, 1460),
        "mod codewhale_config { pub mod settings_schema {",
        part("crates/config/src/settings_schema.rs", 343, 359),
        "}}",
        part(EFFORT, 21, 33),
        "impl ReasoningEffort {",
        part(EFFORT, 121, 137), part(EFFORT, 155, 167),
        "}",
        "mod auto_reasoning { use super::ReasoningEffort;",
        part(ENGINE+"auto_reasoning.rs", 27, 29),
        "}",
        part(ENGINE+"client/system_one.rs", 130, 261),
        part("crates/models/src/auto_route_evidence.rs", 5, 30),
        part(INVENTORY, 482, 488),
        "impl ModelInventory {",
        part(INVENTORY, 927, 929), part(INVENTORY, 974, 1032),
        "}",
    ]
    ranges = [(623, 631), (710, 733), (1570, 1576), (1596, 1669), (1811, 1861),
              (1912, 2005), (2007, 2054), (2056, 2096), (2098, 2134), (2162, 2170)]
    code.extend(part(ROUTER, a, b) for a, b in ranges)
    return "\n".join(code).encode(), excerpts


def vendor(work, package):
    name = package["name"]
    base = name + "-" + package["version"]
    dst = work / "cache" / (base + ".crate")
    if not dst.exists():
        url = "https://static.crates.io/crates/" + name + "/" + dst.name
        with urllib.request.urlopen(url, timeout=60) as f:
            data = f.read()
        check(data, package["checksum"], base)
        dst.write_bytes(data)
    check(dst.read_bytes(), package["checksum"], base)
    folder = work / "crate" / "vendor" / base
    hashes = {}
    with tarfile.open(dst) as archive:
        for entry in archive:
            if not entry.isfile():
                continue
            root, _, rel = entry.name.partition("/")
            if root != base or "\\" in rel or ":" in rel or ".." in rel.split("/") or rel.startswith("/"):
                raise ValueError("Unsafe crate member")
            data = archive.extractfile(entry).read()
            hashes[rel] = sha256(data).hexdigest()
            target = folder / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    (folder / ".cargo-checksum.json").write_text(
        json.dumps(dict(files=hashes, package=package["checksum"]), sort_keys=True), encoding="utf8")


def prepare(archive, work):
    files = read_sources(archive)
    code, intervals = source(files)
    crate = work / "crate"
    for d in [crate / "src", crate / ".cargo", work / "cache"]:
        d.mkdir(exist_ok=True, parents=True)
    (crate / "LICENSE-CodeWhale").write_bytes(files["LICENSE"])
    (crate / "src" / "upstream.rs").write_bytes(code)
    shutil.copyfile(HERE / "main.rs", crate / "src" / "main.rs")
    (crate / "manifest.json").write_text(json.dumps(dict(
        revision=REV, sources=HASHES, excerpts=intervals, upstream_sha256=sha256(code).hexdigest(),
        adapter_sha256=sha256((HERE / "main.rs").read_bytes()).hexdigest()), indent=2), encoding="utf8")
    (crate / "Cargo.toml").write_text(
        '[package]\nname="cw-native"\nversion="0.1.0"\nedition="2024"\n'
        '[dependencies]\nserde={version="=1.0.229",features=["derive"]}\n'
        'serde_json={version="=1.0.157",features=["raw_value","float_roundtrip"]}\n', encoding="ascii")
    (crate / ".cargo" / "config.toml").write_text(
        '[source.crates-io]\nreplace-with="local"\n[source.local]\ndirectory="vendor"\n', encoding="ascii")
    names = set("serde serde_core serde_json serde_derive proc-macro2 quote syn memchr itoa zmij unicode-ident".split())
    pkgs = [p for p in tomllib.loads(files["Cargo.lock"].decode())["package"]
            if p["name"] in names and (p["name"] != "syn" or p["version"] == "3.0.10")]
    if len(pkgs) != len(names) or {p["name"] for p in pkgs} != names:
        raise ValueError("Unexpected dependency set")
    with ThreadPoolExecutor(6) as jobs:
        list(jobs.map(lambda p: vendor(work, p), pkgs))
    # Only package the source inputs. Never include target/ or machine-local cargo state.
    out = work / "cw-native-source.tar.gz"
    with tarfile.open(out, "w:gz") as tar:
        for name in ("src", "vendor", ".cargo", "Cargo.toml", "LICENSE-CodeWhale", "manifest.json"):
            tar.add(crate / name, arcname="crate/" + name)
    print(f"{len(intervals)} verified excerpts, {len(pkgs)} locked crates. {out}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", type=Path, default=CACHE / "Codewhale.tar.gz")
    parser.add_argument("--work", type=Path, default=CACHE / "cw-native")
    args = parser.parse_args()
    prepare(args.archive, args.work)
