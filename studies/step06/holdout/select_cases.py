"""Fixed population, deterministic permutation, no scores or gold patches used."""
import hashlib
import json
from pathlib import Path

BLOCKS = [
    ("django", "3.2", 8, 1),
    ("sympy", "1.5", 8, 2),
    ("matplotlib", "3.5", 4, 3),
    ("matplotlib", "3.6", 4, 3),
    ("psf", None, 4, 3),
    ("django", "4.1", 8, 4),
]
ORDER = [["base","review","both","tools"], ["review","tools","base","both"],
         ["tools","both","review","base"], ["both","base","tools","review"]]


def select(inventory, exclude):
    out = []
    for repo, version, size, host in BLOCKS:
        pool = [iid for iid, data in inventory.items() if iid not in exclude and iid.startswith(repo+"__")
                and (version is None or data["version"] == version)]
        pool.sort(key=lambda iid: hashlib.sha256(("step06-holdout-20261213/"+iid).encode()).digest())
        if len(pool) < size:
            raise ValueError("Insufficient unseen cases")
        for j, iid in enumerate(pool[:size]):
            out.append(dict(issue=iid, version=inventory[iid]["version"], base_commit=inventory[iid]["base_commit"],
                            host=f"llm-router-{host}", order=ORDER[j%4]))
    return out


if __name__ == "__main__":
    import sys
    root = Path(sys.argv[1])
    history = json.loads((root/"exclude.json").read_bytes())
    selection = select(json.loads((root/"inventory.json").read_bytes()), history)
    with Path(__file__).with_name("allocation.json").open("x", encoding="utf8") as f:
        json.dump(dict(excluded=history, cases=selection), f, indent=2)
        f.write("\n")
