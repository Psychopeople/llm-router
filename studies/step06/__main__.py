"""Offline by default. Only the explicit fetch command connects to deepswe."""
import argparse
from pathlib import Path

from .artifact import collect, export, verify
from .records import fetch_branches


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    actions = cli.add_subparsers(dest="verb", required=True)
    for cmd in ("fetch", "build", "verify"):
        p = actions.add_parser(cmd)
        if cmd in ("fetch", "build"):
            p.add_argument("--experiments", type=Path, default=Path("experiments"))
            p.add_argument("--metadata", type=Path, required=True)
        if cmd != "fetch":
            p.add_argument("--folder", type=Path, required=True)
    args = cli.parse_args()
    if args.verb == "fetch":
        fetch_branches(args.experiments, args.metadata)
        return
    if args.verb == "build":
        export(collect(args.experiments, args.metadata), args.folder)
    print("VERIFIED", verify(args.folder))


if __name__ == "__main__":
    main()
