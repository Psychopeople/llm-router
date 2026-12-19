"""Build a transport-only host against the unmodified, pinned Switchyard workspace."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tarfile

UPSTREAM = "91549522e52d991d1a3cf3bc89d41a10f8a89ff1"
TAR_SHA = "7bbec1acb11934d0c2c00d5a3ddb0246cfb36334de1bb0be6aa92704ae8832bf"
HERE = Path(__file__).resolve().parent
CACHE = HERE.parents[1] / "local" / "survey05"
ROOT = CACHE / "stage-native"


def prepare():
    archive = CACHE / "Switchyard.tar.gz"
    if hashlib.sha256(archive.read_bytes()).hexdigest() != TAR_SHA:
        raise ValueError(f"Expected codeload.github.com/NVIDIA-NeMo/Switchyard/tar.gz/{UPSTREAM}")
    ROOT.mkdir(parents=True, exist_ok=True)
    files = []
    with tarfile.open(archive, "r:gz") as bundle:
        for entry in bundle:
            if not entry.isfile():
                continue
            name, _, rest = entry.name.partition("/")
            dest = ROOT / rest
            if name != f"Switchyard-{UPSTREAM}" or not dest.resolve().is_relative_to(ROOT.resolve()):
                raise ValueError("Unexpected upstream path")
            # The enclosing host selects its installed compiler; never trigger auto-installation.
            if rest == "rust-toolchain.toml":
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            data = bundle.extractfile(entry).read()
            if not dest.exists() or data != dest.read_bytes():
                dest.write_bytes(data)
            files.append(dest)
    adapter = ROOT / "crates" / "libsy" / "examples" / "stage05.rs"
    adapter.parent.mkdir(parents=True, exist_ok=True)
    for extra in (adapter, ROOT / "check.py"):
        shutil.copyfile(HERE / extra.name, extra)
        files.append(extra)
    print(ROOT, flush=True)
    return files


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--package", action="store_true")
    args = ap.parse_args()
    files = prepare()
    if args.package:
        with tarfile.open(CACHE / "stage-native.tgz", "w:gz") as tf:
            for p in files:
                tf.add(p, arcname=p.relative_to(ROOT).as_posix(), recursive=False)
    if args.build:
        subprocess.run(["cargo", "build", "--locked", "-p", "switchyard-libsy",
                        "--example", "stage05", "-j", "2"], cwd=ROOT, check=True,
                       env={**os.environ, "CARGO_PROFILE_DEV_DEBUG": "0", "CARGO_INCREMENTAL": "0"})
