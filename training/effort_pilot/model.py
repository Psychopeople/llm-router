"""Local, CPU-only prediction of the value of a one-step effort intervention."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
from catboost import CatBoostClassifier, CatBoostRegressor

if __package__:
    from .runtime import LEVELS, FEATURES, QUALITY_SLACK, RELATIVE_SAVING, decide
else:
    from runtime import LEVELS, FEATURES, QUALITY_SLACK, RELATIVE_SAVING, decide

SEEDS = (17, 29, 43)


def vector(state):
    if set(state) != set(FEATURES):
        raise ValueError("Expected only the pre-action feature schema")
    x = np.asarray([state[k] for k in FEATURES], dtype=np.float64)
    if x.shape != (len(FEATURES),) or not np.isfinite(x).all():
        raise ValueError("Missing or nonfinite features")
    return x


def options(state):
    # Medium is the reference class. The row order matches LEVELS.
    x = np.broadcast_to(vector(state), (3, len(FEATURES)))
    return np.column_stack([x, [1., 0., 0.], [0., 0., 1.]])


def linear_terms(x):
    return np.column_stack([x, x[:, :-2] * x[:, -2:-1], x[:, :-2] * x[:, -1:]])


def normalized_weights(tasks, weights=None):
    from collections import Counter
    if weights is None:
        n = Counter(tasks)
        weights = [1/n[t] for t in tasks]
    w = np.array(weights, dtype=np.float64)
    if w.shape != (len(tasks),) or not len(w) or not np.isfinite(w).all() or not (w > 0).all():
        raise ValueError("Each training observation needs one positive, finite weight")
    return w / w.mean()


def fit_arrays(rows, *, weights=None):
    w = normalized_weights([r["task"] for r in rows], weights)
    x = np.vstack([options(r["features"])[LEVELS.index(r["effort"])] for r in rows])
    y = np.array([int(r["resolved"]) for r in rows])
    cost = np.array([r["cost"] * 1000 for r in rows])
    return x, y, cost, w


class Models:
    """Ensemble of shallow trees. Binary probabilities and milli-USD regression are separate."""

    def __init__(self):
        self.heads = []

    def fit(self, rows, *, weights=None):
        x, y, c, w = fit_arrays(rows, weights=weights)
        self.heads = []
        for seed in SEEDS:
            kwargs = dict(iterations=50, depth=3, l2_leaf_reg=4, learning_rate=.07,
                          random_seed=seed, thread_count=1, verbose=False, allow_writing_files=False)
            if len(set(y)) == 1:
                # Each task has total weight one before normalizing for CatBoost.
                tasks = len({r["task"] for r in rows})
                prob = float((tasks*y[0] + 1)/(tasks + 2))
            else:
                prob = CatBoostClassifier(**kwargs).fit(x, y, sample_weight=w)
            reg = CatBoostRegressor(**kwargs).fit(x, c, sample_weight=w)
            self.heads.append((prob, reg))
        return self

    def estimates(self, x, individual=False):
        values = []
        for prob, cost in self.heads:
            pred = (np.full(len(x), prob) if isinstance(prob, float)
                    else prob.predict_proba(x, thread_count=1)[:, 1])
            values.append(np.column_stack((pred, np.maximum(cost.predict(x, thread_count=1), 0)/1000)))
        return np.asarray(values) if individual else np.mean(values, axis=0)

    def recommend(self, state):
        estimates = self.estimates(options(state))
        chosen = decide(estimates[:, 0], estimates[:, 1])
        return dict(suggestion=LEVELS[chosen], estimates={
            e: {"p_solved": float(q), "remaining_usd": float(c)}
            for e, (q, c) in zip(LEVELS, estimates)
        })

    def save(self, directory):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=False)
        if len(self.heads) != len(SEEDS):
            raise RuntimeError("Unfitted model")
        schema = dict(features=FEATURES, levels=LEVELS, seeds=SEEDS, cost_scale=1000,
                      quality_slack=QUALITY_SLACK, relative_saving=RELATIVE_SAVING,
                      continuation="medium", development_only=True, constants={})
        for seed, (q, c) in zip(SEEDS, self.heads):
            if isinstance(q, float):
                schema["constants"][str(seed)] = q
            else:
                q.save_model(str(directory / f"quality_{seed}.cbm"))
            c.save_model(str(directory / f"cost_{seed}.cbm"))
        (directory / "schema.json").write_text(json.dumps(schema, indent=2)+"\n", encoding="utf-8")

    @classmethod
    def load(cls, directory):
        directory = Path(directory)
        schema = json.loads((directory / "schema.json").read_text(encoding="utf-8"))
        if (tuple(schema["features"]) != FEATURES or tuple(schema["levels"]) != LEVELS
                or tuple(schema["seeds"]) != SEEDS or schema["cost_scale"] != 1000
                or schema["quality_slack"] != QUALITY_SLACK or schema["relative_saving"] != RELATIVE_SAVING):
            raise ValueError("Model and inference settings differ")
        model = cls()
        for seed in SEEDS:
            q = schema["constants"].get(str(seed))
            if q is None:
                q = CatBoostClassifier()
                q.load_model(str(directory / f"quality_{seed}.cbm"))
            c = CatBoostRegressor()
            c.load_model(str(directory / f"cost_{seed}.cbm"))
            model.heads.append((q, c))
        return model


class Linear:
    def fit(self, rows):
        from sklearn.linear_model import LogisticRegression, Ridge
        from sklearn.preprocessing import StandardScaler
        x, y, c, w = fit_arrays(rows)
        self.scaler = StandardScaler()
        x = self.scaler.fit_transform(linear_terms(x), sample_weight=w)
        self.cost = Ridge(alpha=20.).fit(x, c, sample_weight=w)
        count = len({r["task"] for r in rows})
        self.prob = (float((count*y[0] + 1)/(count+2)) if len(set(y)) == 1 else
                     LogisticRegression(C=.10, max_iter=500).fit(x, y, sample_weight=w))
        return self

    def estimates(self, x):
        x = self.scaler.transform(linear_terms(x))
        p = np.full(len(x), self.prob) if isinstance(self.prob, float) else self.prob.predict_proba(x)[:, 1]
        return np.column_stack((p, np.maximum(self.cost.predict(x), 0)/1000))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    args = parser.parse_args()
    features = json.loads(args.state.read_text(encoding="utf-8"))
    print(json.dumps(Models.load(args.weights).recommend(features), indent=2))
