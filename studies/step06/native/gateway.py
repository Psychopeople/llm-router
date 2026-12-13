"""Enable Step06 progress synchronization in a private frozen deployment only."""
from hashlib import sha256
from pathlib import Path
import subprocess

from live.design import SOURCE


PATCHED = {
    "code/app/main.py": "64d0b3caa25b2a3e6e86c94f596ab1e711720e4d4b4d2e458af9adba3f0d87b1",
    "code/app/state.py": "e756c4cd5ee96bbff0c784f15ff643266c8da7f0e2e02b7b301776654563e60e",
    "code/app/adapters/upstream.py": "b20db6b651565854ec7380e55e2bcc7de745360daee9cf9d547ccf559ed735fc",
}


def prepare(home):
    """Check all pinned sources before launch. Never patch a linked or shared checkout."""
    home = Path(home).resolve()
    manifest = (home / "source.txt").read_bytes()
    if sha256(manifest).hexdigest() != SOURCE:
        raise ValueError("Expected the frozen Step04 v2 source manifest")
    ready = set()
    for line in manifest.decode().splitlines():
        expected, name = line.split()
        path = home / name
        if path.resolve() != path or (home / "code") not in path.parents:
            raise ValueError(f"Not a private source copy: {name}")
        content = path.read_bytes()
        if name in PATCHED and sha256(content.replace(b"\r\n", b"\n")).hexdigest() == PATCHED[name]:
            ready.add(name)
        elif sha256(content).hexdigest() != expected:
            raise ValueError(f"Unexpected source drift: {name}")
    if ready == set(PATCHED):
        return
    if ready or (home / "code/.git").exists():
        raise ValueError("Refusing a partial install or shared repository")
    patch = Path(__file__).with_name("progress.patch").read_bytes().replace(b"\r\n", b"\n")
    subprocess.run(["git", "apply", "--ignore-space-change", "-"], input=patch,
                   cwd=home / "code", check=True)
    for name, expected in PATCHED.items():
        if sha256((home / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest() != expected:
            raise ValueError(f"Progress patch did not install: {name}")
