"""Task-only Python plugin for Step06 external_task. Keep inference offline."""
from pathlib import Path

import numpy as np
from routefm import RouteFMRouter


class EffortRouter:
    def __init__(self, profile=None):
        with np.load(profile or Path(__file__).parent / "results/profiles.npz") as data:
            self.ids = data["ids"]
            self.arms = data["arms"].tolist()
            self.x = data["embeddings"]
            self.y = data["solved"]
            self.cost = data["cost_nano"] / 1e9
        if self.arms != ["low", "medium", "high"]:
            raise ValueError("Unexpected effort order")
        self.net = RouteFMRouter.from_pretrained("bge", device="cpu")

    def decide(self, state):
        keep = self.ids != state.instance_id
        if not keep.any() or not state.problem_statement.strip():
            raise ValueError("Missing context or problem statement")
        output = self.net.predict_arrays(
            np.repeat(self.x[None, keep], 3, axis=0),
            self.y[keep].T.astype("float32"), self.cost[keep].T.astype("float32"),
            self.net._encode([state.problem_statement]), model_names=self.arms)
        scores = np.asarray(output["predicted_score"][0])
        if not np.isfinite(scores).all():
            raise ValueError("Non-finite RouteFM quality")
        return {"effort": self.arms[scores.argmax()],
                "metadata": {"support": int(keep.sum()),
                             "quality": dict(zip(self.arms, scores.tolist()))}}
