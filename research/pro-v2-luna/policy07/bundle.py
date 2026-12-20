"""Package E and bidir for the existing paired Pro V2 worker. No live launch."""
from hashlib import sha256
import io
from pathlib import Path
import tarfile
from unittest.mock import patch

from policy06 import fleet as previous
from .build import CACHE, HERE, ROOT
from survey.plan import PRIOR_SHA

ARMS = ("E", "bidir")


def package(node):
    # Inherit the exact 006 queue, worker, channel and verifier. No old run is edited.
    with patch.object(previous, "ARMS", ARMS):
        archive = previous.package(node)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tf:
        files = {m.name: tf.extractfile(m).read() for m in tf}
    if (sha256(files["prior.json"]).hexdigest() != PRIOR_SHA
            or (CACHE/"prior.json").read_bytes() != files["prior.json"]):
        raise ValueError("Prior mismatch")
    for name in ("decision.py", "simple.py", "refine.py"):
        files["policy06/"+name] = files.pop(name)
    for name in ("decision.py", "evidence.py"):
        files["policy07/"+name] = (HERE/name).read_bytes()
    files["policy06/__init__.py"] = files["policy07/__init__.py"] = b""
    files["decision.py"] = b"from policy07.decision import Decisions\n"
    files["router"] = (CACHE/"router").read_bytes()
    worker = files["worker04.py"].decode()
    worker = previous.replace_once(worker, '"medium" if arm == "E" else "high"', '"medium"')
    files["worker04.py"] = worker.encode()
    return files


def compress(files):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            member.mode = 0o700 if name == "router" else 0o600
            tf.addfile(member, io.BytesIO(data))
    return buf.getvalue()


if __name__ == "__main__":
    for i in range(len(previous.QUEUES)):
        path = CACHE/f"worker-{i}.tgz"
        path.write_bytes(compress(package(i)))
        print(path)
