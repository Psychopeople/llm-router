"""Native gh-aw and AWF runners. The Python projection is never imported."""
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent
LOCAL = HERE.parent / "local" / "survey05" / "gh-native"
AWF = "3381f70dbeb470e488e07b02e2672bafbbef0dd0"
GH_AW = "48701bc5869d8454b76eed3728aada772bb06d5f"
GO = {
    "classify.go": "40565f46193f20888d82373a213ef692a65fdad2fdd5a21dbe93cbda62879715",
    "contract.go": "d46143605a1e185dc8a1eea7908478c3e785ebc1a47f372cee3139743a324413",
    "decode.go": "3f78c223a0ec9cdfcbe27d57afaf085d04f9b090070b6027e4d90cff8179e007",
    "heuristics.go": "0046c0891b91668d6a30113ebedaa1c410d4ce38d64890edc774eac748804c47",
    "route.go": "b8249eed25bec933d98e82173936f2f389bf9bbb893c9914e6e2775b7b1e8980",
    "table.go": "5901c8eef5a50c391fe8d41e3c4cd4edb23b2b8262c6ff4c5a57b4807df16a7f",
    "cost-balanced.json": "5d2b26db43880988b3947b34fe8d299c5b1f4df9e148098e10bc833c4f9a8917",
}
JS = {
    "adaptive-select.js": "f311a062a674a9b608354990ab50e8434828c74fa105639bd3c894ba12db8121",
    "routing_history.cjs": "ccec3b6fcfcec420ae239fcb9281a054cfc2ce1dd2ab505db255fbf127ee5ad2",
    "prepare_routing_history.cjs": "91d3839ff59822abba5d3efe3c898f019675342dec9d50447074ac976d81f066",
    "routing_history_contract.cjs": "e3246c470f8fbf5f60b2adb69120f7e41e763f4d154d4c20308070cca8c85e3c",
    "routing_save_guard.cjs": "86b231523d3894f810299ca4dcc87c50cac480268323223e453224fa688162f0",
    "error_codes.cjs": "f0cb820119a3ceb7df684345395350c9e27475a6c2ff847957cfa81e120f2467",
    "error_helpers.cjs": "4264baf4c1d85edf6e599eddb258d835d693b613ea84fcdd08b111712b7d4d0c",
}
LICENSES = {
    "AWF-LICENSE.txt": "23c887fffaf7b334d8f5c008cd662d66cc103218fdd730bbdc234d4e5ded7e77",
    "GH-AW-LICENSE.txt": "2510b446bc1f0cf9702453075d20cd88631e20e5642658edb7325d9c1eb534f7",
}
LEVELS = ("medium", "low", "high")


def root():
    # Linux deployment is flat. Development binaries live outside version control.
    if os.environ.get("GH_NATIVE_DIR"):
        return Path(os.environ["GH_NATIVE_DIR"]).resolve()
    return HERE if (HERE / "gh_native_build.json").is_file() else LOCAL


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify(folder, pins):
    for name, wanted in pins.items():
        if digest(folder / name) != wanted:
            raise RuntimeError("unverified gh-aw file: " + name)


def _binary(folder, linux=False):
    name = "gh-table" if linux or os.name != "nt" else "gh-table.exe"
    manifest = json.loads((folder / "gh_native_build.json").read_bytes())
    if manifest["awf"] != AWF or manifest["gh_aw"] != GH_AW:
        raise RuntimeError("unverified gh-aw source revision")
    verify(folder, {name: manifest["binary"][name]})
    return folder / name


def deployment():
    """Files for the Linux/amd64 bundle. Flatten these paths and preserve the executable bit."""
    folder = root()
    pins = {**GO, **JS, **LICENSES}
    verify(folder, pins)
    return [HERE / "gh_native.py", HERE / "gh_driver.cjs", folder / "gh_native_build.json",
            _binary(folder, linux=True), *(folder / name for name in pins)]


def _call(args, rows):
    data = b"".join(json.dumps(x, allow_nan=False).encode() + b"\n" for x in rows)
    result = subprocess.run([str(arg) for arg in args], input=data, capture_output=True, timeout=40)
    if result.returncode:
        raise RuntimeError("gh-aw native runner failed: " + result.stderr.decode(errors="replace")[:600])
    answers = [json.loads(line) for line in result.stdout.splitlines()]
    if len(answers) != len(rows) or any(a["effort"] not in LEVELS for a in answers):
        raise ValueError("missing gh-aw result")
    return answers


def _query(opening, signal):
    if not isinstance(opening, str):
        raise ValueError("expected opening text")
    _, tag, issue = opening.partition("<pr_description>")
    text = issue.partition("</pr_description>")[0] if tag else opening
    difficulty = float(signal["difficulty"])
    if not text.strip() or not 0 <= difficulty <= 4:
        raise ValueError("invalid issue or Vela score")
    return dict(text=text, difficulty=difficulty)


def _tables(requests):
    folder = root()
    verify(folder, GO)
    return _call([_binary(folder), folder / "cost-balanced.json"], requests)


def table(opening: str, signal: dict) -> dict:
    return _tables([_query(opening, signal)])[0]


def _adaptives(histories):
    folder = root()
    verify(folder, JS)
    node = os.environ.get("GH_NODE") or (HERE / "node" if (HERE / "node").is_file() else "node")
    for history in histories:
        for item in history:
            ok, amount = item["solved"], item["usd"]
            if item["effort"] not in LEVELS or not isinstance(ok, int) or ok not in (0, 1):
                raise ValueError("invalid historical decision or official result")
            if type(amount) not in (int, float) or not math.isfinite(amount) or amount < 0:
                raise ValueError("bad feedback cost")
    return _call([node, HERE / "gh_driver.cjs", folder], histories)


def adaptive(history) -> dict:
    return _adaptives([history])[0]
