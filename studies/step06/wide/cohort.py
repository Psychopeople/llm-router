"""Rebuild the paired allocation solely from the frozen Docker inventory, without scores."""
import csv
from hashlib import sha256
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
QUOTAS = {
    "llm-router-1": {"astropy": 5, "scikit-learn": 3},
    "llm-router-2": {"pylint-dev": 1, "sympy": 7},
    "llm-router-4": {"pylint-dev": 3, "sphinx-doc": 5},
}


def key(issue):
    return sha256(("step06-wide-20261213/" + issue).encode()).digest()


def allocation():
    inventory = json.loads((HERE / "inventory.json").read_text())
    with (HERE.parent / "holdout/population.csv").open(encoding="utf-8") as f:
        population = {c["issue"]: c for c in csv.DictReader(f)}
    pilot = {c["issue"] for c in json.loads((HERE.parent / "pilot/cases.json").read_text())}
    excluded = pilot.union(inventory["active"])
    cases = []
    for host, quotas in QUOTAS.items():
        images = inventory["images"][host]
        chosen = []
        for repo, count in quotas.items():
            pool = [i for i in images.keys() & population.keys() - excluded if i.startswith(repo + "__")]
            assert len(pool) >= count
            chosen.extend(sorted(pool, key=key)[:count])
        for pos, issue in enumerate(chosen):
            reverse = (pos + int(host == "llm-router-2")) % 2
            order = ["P3", "P2"] if reverse else ["P2", "P3"]
            cases.append(dict(population[issue], host=host, order=order, image=images[issue]))
    assert len({c["issue"] for c in cases}) == len(cases) == 24
    return cases


if __name__ == "__main__":
    print(json.dumps(allocation(), indent=2))
