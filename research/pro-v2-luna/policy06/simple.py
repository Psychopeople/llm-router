"""C: one rung for a batch with at least one error in the original detector."""
from hashlib import sha256
import json
import time

from dynamic.evidence import batch

LEVELS = ("low", "medium", "high")


def next_level(level, issues):
    return LEVELS[min(LEVELS.index(level) + int("error" in issues), len(LEVELS) - 1)]


def request(info, previous):
    usage = previous.get("usage") or {}
    info.update(prompt=usage.get("prompt_tokens", 0), output=usage.get("completion_tokens", 0),
                cached=(usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0),
                micro=round(previous.get("estimate", 0) * 1e6))
    return json.dumps(info, separators=(",", ":")).encode()


def receipt(answer, info, encoded, start):
    for call in info["calls"]:
        call["output_hash"] = sha256(call.pop("output").encode("utf8", "surrogatepass")).hexdigest()
    return dict(**answer, evidence=info, input_sha256=sha256(encoded).hexdigest(),
                latency_us=round((time.perf_counter_ns() - start) / 1000))


class Simple:
    def __init__(self):
        self.level = None

    def decide(self, messages, previous):
        start = time.perf_counter_ns()
        info = batch(messages)
        if (self.level is None) != (info["kind"] == "opening"):
            raise ValueError("Unexpected request boundary")
        encoded = request(info, previous)
        issues = [c["issue"] for c in info["calls"]]
        level = next_level(self.level or "low", issues)
        up = self.level is not None and level != self.level
        why = "one_error" if up else ("at_top" if "error" in issues else "hold")
        why = {"opening": "opening", "retry": "format_retry"}.get(info["kind"], why)
        self.level = level
        return receipt(dict(effort=level, reason=why, failures=issues.count("error"),
                            move="LadderMoveEffortUp" if up else "LadderMoveKeep",
                            tests=[""] * len(issues)), info, encoded, start)

    def close(self):
        pass
