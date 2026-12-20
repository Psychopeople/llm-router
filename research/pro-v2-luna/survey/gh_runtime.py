"""Select the deployment's Node 22.16.0 for offline gh-aw replay only.

The online driver and worker files stay frozen. Node 24 changes certain binary
rounding results for Math.pow(0.98, age) in the upstream history reducer.
"""
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
from unittest.mock import patch
from . import gh_native

VERSION = "v22.16.0"
V8 = "12.4.254.21-node.26"
DIGESTS = {
    "win": "c5ff4c736112dd483c750fd4149d30c8a116db1a49b8b3ec88be4b65e6c86c19",
    "linux": "8142d37c6f2f372ef040419e7a111a6baf17df89f8078d02447d6c639ae20c1d",
}
HERE = Path(__file__).resolve().parent
WINDOWS = HERE.parent / "local" / "survey05n" / "runtime" / "node-v22.16.0-win-x64" / "node.exe"


@lru_cache(maxsize=4)
def verified(path, size, mtime, pin):
    if size <= 0 or sha256(path.read_bytes()).hexdigest() != pin:
        raise ValueError("gh-aw needs the pinned Node 22.16.0 executable, see gh_native.md")
    probe="JSON.stringify([process.version,process.versions.v8,Math.pow(0.98,4)])"
    got=json.loads(subprocess.check_output([str(path), "-p", probe],timeout=10))
    if got != [VERSION,V8,0.92236816]:
        raise ValueError("Node or V8 mismatch in upstream decay")
    return path


def node():
    platform = "win" if os.name == "nt" else "linux"
    path = os.environ.get("GH_NODE")
    if not path:
        path = WINDOWS if platform=="win" and WINDOWS.exists() else shutil.which("node")
    if not path:
        raise FileNotFoundError("Set GH_NODE to the verified executable, see gh_native.md")
    binary = Path(path).resolve(strict=True)
    stat = binary.stat()
    return verified(binary,stat.st_size,stat.st_mtime_ns,DIGESTS[platform])


def decisions(histories):
    # Single-threaded offline command. Keep the frozen wrapper's validation,
    # JS driver, JSON conversion and subprocess invocation unchanged.
    with patch.dict(os.environ,{"GH_NODE":str(node())}):
        return gh_native._adaptives(histories)
