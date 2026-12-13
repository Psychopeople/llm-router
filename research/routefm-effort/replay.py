"""Frozen RouteFM, paired single-model effort replay. No completion API."""
import argparse
import csv
import json
from pathlib import Path
from time import perf_counter

import numpy as np
import torch
from routefm import RouteFMRouter

HERE = Path(__file__).resolve().parent
ARMS = ["low", "medium", "high"]


def load(episodes):
    table = {}
    with episodes.open(encoding="utf-8-sig") as stream:
        for row in csv.DictReader(stream):
            key = row["task"], row["arm"]
            if key in table or key[1] not in ARMS or row["solved"] not in ("0", "1"):
                raise ValueError(key)
            table[key] = int(row["solved"]), int(row["cost_nano"])
    ids = sorted({t for t, _ in table})
    data = np.array([[table[t, a] for a in ARMS] for t in ids])
    return ids, data[:, :, 0], data[:, :, 1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("issues", type=Path, help="JSON mapping instance_id to problem_statement")
    parser.add_argument("--episodes", type=Path, default=HERE.parent / "fixed-effort-30/episodes.csv")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    ids, y, nano = load(args.episodes)
    issues = json.loads(args.issues.read_text(encoding="utf-8-sig"))
    queries = [issues[t] for t in ids]
    assert all(isinstance(q, str) and q.strip() for q in queries)
    torch.set_num_threads(4)
    router = RouteFMRouter.from_pretrained("bge", device="cpu")
    vectors = router._encode(queries)
    args.output.mkdir(exist_ok=True, parents=True)
    np.savez(args.output / "profiles.npz", ids=ids, arms=ARMS,
             embeddings=vectors, solved=y, cost_nano=nano)
    repo = np.array([t.split("__")[0] for t in ids])
    idx = np.arange(len(ids))
    for protocol in ("issue", "repo"):
        results, timings = [], []
        for i, task in enumerate(ids):
            support = idx[idx != i] if protocol == "issue" else idx[repo != repo[i]]
            assert i not in support and len(support)
            start = perf_counter()
            pred = router.predict_arrays(
                np.repeat(vectors[None, support], len(ARMS), axis=0),
                y[support].T.astype("float32"),
                (nano[support].T / 1e9).astype("float32"),
                vectors[i:i+1], model_names=ARMS)
            timings.append(1000 * (perf_counter() - start))
            score = np.array(pred["predicted_score"][0])
            assert np.isfinite(score).all()
            history = y[support].mean(0)
            sim = vectors[support] @ vectors[i]
            nearest = y[support[np.argsort(-sim, kind="stable")[:5]]].mean(0)
            actions = dict(zip(ARMS, range(3)))
            actions.update(mean=history.argmax(), knn5=nearest.argmax(),
                           routefm=score.argmax())
            for gap in (0.02, 0.05, 0.10):
                eligible = np.flatnonzero(score >= score.max() - gap)
                actions[f"gap{gap}"] = eligible[nano[support].mean(0)[eligible].argmin()]
            results.append(dict(task=task, support=len(support),
                                **{f"score_{a}": v for a, v in zip(ARMS, score)},
                                **{k: ARMS[v] for k, v in actions.items()}))
        with (args.output / f"{protocol}.csv").open("w", newline="", encoding="utf8") as f:
            writer = csv.DictWriter(f, fieldnames=results[0])
            writer.writeheader()
            writer.writerows(results)
        print(protocol, "warm head ms p50/p95", np.percentile(timings[1:], [50, 95]))
        for name in actions:
            choice = np.array([ARMS.index(row[name]) for row in results])
            print(name, np.bincount(choice, minlength=3), y[idx, choice].sum(),
                  nano[idx, choice].sum() / 1e9)


if __name__ == "__main__":
    main()
