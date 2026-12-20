"""Reproducible second example for Switchyard, never patch the upstream crate."""
import argparse
from hashlib import sha256
from pathlib import Path

BASE = Path(__file__).resolve().parent
STAGE = "33ee759016b0676b0629b2944452703e09336f48c6dc691ddfe376c6d987dfc1"
LOCK = "98713441ccaf81a0306a36cab66555013cb96cabfcdac47edca98b9875d973d3"


def source():
    host = (BASE/"stage05.rs").read_bytes().replace(b"\r\n", b"\n")
    if sha256(host).hexdigest() != STAGE:
        raise ValueError("frozen transport changed")
    adapter = (BASE/"session.rs").read_bytes().replace(b"\r\n", b"\n")
    # A module can contain its own main function. Unused code in the original CLI
    # stays intact so that both binaries use precisely the same request format.
    return (b"#[allow(dead_code)]\nmod host {\n" + host + b"\n" + adapter +
            b"\n}\nfn main()->Result<(),Box<dyn std::error::Error>> { host::serve() }\n")


def write(root):
    if sha256((root/"Cargo.lock").read_bytes()).hexdigest() != LOCK:
        raise ValueError("wrong workspace lock")
    out = root/"crates/libsy/examples/stage_session.rs"
    out.parent.mkdir(exist_ok=True)
    data = source()
    if out.is_symlink() or (out.exists() and out.read_bytes() != data):
        raise ValueError("use a fresh build directory")
    if not out.exists():
        out.write_bytes(data)
    return sha256(data).hexdigest()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("workspace", type=Path)
    print(write(ap.parse_args().workspace))
