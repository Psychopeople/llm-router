"""Build a clean private deployment. Never copy .env, model weights, or other checkouts."""
import argparse
from hashlib import sha256
import json
import re
from pathlib import Path
from shutil import copyfile

from .api import validate

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
FROZEN = ROOT / "experiments/step04-v2-12x2-20261212T1044Z"
SOURCE = "d6f82f0ebe1a8978cc736fad04c2efd2cf7b86d8936c7389fdab05b2a9acc8b8"


def install(dest, source=FROZEN):
    manifest = (source / "source.txt").read_bytes()
    if sha256(manifest).hexdigest() != SOURCE:
        raise ValueError("Use the original Step04 v2 source.txt and frozen/ directory")
    dest.mkdir(mode=0o700, parents=True, exist_ok=False)
    (dest / "source.txt").write_bytes(manifest)
    for line in manifest.decode().splitlines():
        expected, name = line.split()
        content = (source / "frozen" / name.removeprefix("code/")).read_bytes()
        if sha256(content).hexdigest() != expected:
            raise ValueError(f"Changed frozen source {name}")
        p = dest / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
    for part in ("bridge", "native", "live", "holdout"):
        folder = HERE.parent / part
        for f in folder.rglob("*"):
            if (f.is_file() and f.suffix in (".py", ".patch", ".yaml", ".json", ".txt")
                    and "__pycache__" not in f.parts):
                out = dest / f.relative_to(ROOT)
                out.parent.mkdir(parents=True, exist_ok=True)
                copyfile(f, out)
    for part in ("studies", "studies/step06"):
        (dest / part / "__init__.py").touch()


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("destination", type=Path)
    cli.add_argument("--source", type=Path, default=FROZEN)
    cli.add_argument("--cases", type=Path, required=True)
    cli.add_argument("--groups", nargs="+", type=Path, required=True)
    args = cli.parse_args()
    configs = [json.loads(f.read_text(encoding="utf-8-sig")) for f in args.groups]
    for cfg in configs:
        validate(cfg)
    if len({g["group"] for g in configs}) != len(configs):
        raise ValueError("Duplicate group")
    if len({g.get("configuration_update", True) for g in configs}) != 1:
        raise ValueError("Use separate deployments for different gateway configuration_update settings")
    # Whitelist public identity only, never import dataset labels, hidden tests or solutions.
    cases = [{k: c[k] for k in ("issue", "base_commit", "host", "image")}
             for c in json.loads(args.cases.read_text(encoding="utf-8-sig"))]
    if not cases or len({c["issue"] for c in cases}) != len(cases):
        raise ValueError("Empty or duplicate task allocation")
    for case in cases:
        if (not re.fullmatch(r"[\w.-]+__[\w.-]+-\d+", case["issue"], re.ASCII)
                or not re.fullmatch(r"[a-f0-9]{40}", case["base_commit"])
                or not re.fullmatch(r"sha256:[a-f0-9]{64}", case["image"])
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", case["host"])):
            raise ValueError("Invalid SWE-bench allocation")
    install(args.destination, args.source)
    spec = dict(experiment_id=args.destination.resolve().name, groups=configs, cases=cases)
    (args.destination / "experiment.json").write_text(json.dumps(spec, indent=2), encoding="utf8")


if __name__ == "__main__":
    main()
