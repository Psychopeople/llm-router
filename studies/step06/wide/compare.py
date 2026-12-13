"""Paired cost ratios, solved counts, sensitivity analysis and uncertainty. No model calls."""
import argparse
import csv
from dataclasses import dataclass
import json
from math import comb
from pathlib import Path
from random import Random
from statistics import median, quantiles


@dataclass(frozen=True)
class Pair:
    issue: str
    first: str
    cost2: int
    cost3: int
    pass2: int
    pass3: int

    @property
    def repo(self):
        return self.issue.rsplit("-", 1)[0]


def load_pairs(path, *, pilot=False):
    rows = {}
    with path.open(encoding="utf8") as f:
        for r in csv.DictReader(f):
            if pilot and r["arm"] == "P4":
                continue
            group = rows.setdefault(r["issue"], {})
            if r["arm"] not in ("P2", "P3") or r["arm"] in group:
                raise ValueError("Unexpected or repeated arm")
            group[r["arm"]] = r
    result = []
    for issue, group in rows.items():
        if len(group) != 2:
            raise ValueError("Incomplete pair")
        a, b = group["P2"], group["P3"]
        if any(a[k] != b[k] for k in ("problem", "image", "host")):
            raise ValueError("Unmatched pair")
        values = [int(r[k]) for k in ("nano", "resolved") for r in (a, b)]
        if min(values[:2]) <= 0 or not set(values[2:]) <= {0, 1}:
            raise ValueError("Invalid cost or verdict")
        result.append(Pair(issue, next(iter(group)), *values))
    return result


def exact(a, b):
    """Two-sided exact McNemar or paired sign test, ignoring ties."""
    n = a + b
    return min(1.0, 2 * sum(comb(n, i) for i in range(min(a, b) + 1)) / 2**n)


def effect(pairs):
    x = sum(p.cost2 for p in pairs)
    y = sum(p.cost3 for p in pairs)
    return 100 * (x - y) / x, 100 * sum(p.pass3 - p.pass2 for p in pairs) / len(pairs)


def summarize(pairs):
    saving, delta = effect(pairs)
    only2 = sum(p.pass2 > p.pass3 for p in pairs)
    only3 = sum(p.pass3 > p.pass2 for p in pairs)
    cheaper = sum(p.cost3 < p.cost2 for p in pairs)
    dearer = sum(p.cost3 > p.cost2 for p in pairs)
    return dict(n=len(pairs), p2_nano=sum(p.cost2 for p in pairs), p3_nano=sum(p.cost3 for p in pairs),
                saved_pct=saving, p3_cheaper=cheaper, p2_cheaper=dearer, cost_sign_p=exact(cheaper, dearer),
                median_saved_nano=median(p.cost2 - p.cost3 for p in pairs),
                both=sum(p.pass2 * p.pass3 for p in pairs), p2_only=only2, p3_only=only3,
                neither=sum(not (p.pass2 or p.pass3) for p in pairs), pass_delta_pp=delta,
                mcnemar_p=exact(only2, only3))


def bootstrap(pairs, count=20000):
    rng = Random(20261213)
    sample = [effect(rng.choices(pairs, k=len(pairs))) for _ in range(count)]
    intervals = {}
    for name, dist in zip(("saved_pct", "pass_delta_pp"), zip(*sample)):
        cuts = quantiles(dist, n=40, method="inclusive")
        intervals[name] = [cuts[0], cuts[-1]]
    return intervals


def report(pairs):
    repos = sorted({p.repo for p in pairs})
    return dict(overall=summarize(pairs), paired_bootstrap_95=bootstrap(pairs),
                first={a: summarize([p for p in pairs if p.first == a]) for a in ("P2", "P3")},
                by_repo={r: summarize([p for p in pairs if p.repo == r]) for r in repos},
                omit_repo={r: effect([p for p in pairs if p.repo != r]) for r in repos},
                omit_one={q.issue: effect([p for p in pairs if p != q]) for q in pairs})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("episodes", type=Path)
    parser.add_argument("--pilot", action="store_true", help="Ignore P4 in the earlier three-arm file")
    args = parser.parse_args()
    print(json.dumps(report(load_pairs(args.episodes, pilot=args.pilot)), indent=2))
