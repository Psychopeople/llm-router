"""Fast, CPU-only profile selection and stable session identity."""

import hashlib
import json

from ..schemas import CanonicalRequest, DecisionResult, RoutingContext


class HeuristicClassifier:
    def classify(self, ctx: RoutingContext) -> DecisionResult:
        by_tier = {}
        for profile in ctx.candidates:
            by_tier.setdefault(profile.tier, profile)
        tiers = [by_tier[tier] for tier in sorted(by_tier)]
        if ctx.signals["tool_loop"]:
            target, confidence, reason = tiers[-1], 1.0, "repeated tool action"
        elif ctx.signals["consecutive_errors"] >= 2:
            target, confidence, reason = tiers[-1], 1.0, "consecutive tool errors"
        elif ctx.signals["failure"]:
            target, confidence, reason = tiers[-1], 0.98, "failure in latest message"
        elif ctx.signals["complexity_hint"] or ctx.signals["sampled_chars"] >= 512:
            target, confidence, reason = tiers[len(tiers) // 2], 0.72, "intermediate task complexity"
        else:
            target, confidence, reason = tiers[0], 0.9, "routine task"
        return DecisionResult(
            chosen_profile=target.id, confidence=confidence, decision_path="fast_rule",
            reason=reason, signals=ctx.signals,
        )


def session_id_for(request: CanonicalRequest, explicit: str | None, *, group: str | None = None) -> str:
    if explicit is not None:
        if not explicit or not explicit.isascii() or not explicit.isprintable():
            raise ValueError("Invalid session ID")
        return explicit
    digest = hashlib.sha256()
    if group:
        data = group.encode("utf-8", "surrogatepass")
        digest.update(b"experiment_group\0" + len(data).to_bytes(8, "big") + data)
    for message in request.messages:
        role = message["role"]
        if role not in ("system", "developer", "user"):
            continue
        content = message.get("content")
        if isinstance(content, str):
            kind = b"text"
            data = content.encode("utf-8", "surrogatepass")
        else:
            kind = b"json"
            data = json.dumps(content, sort_keys=True, separators=(",", ":")).encode("ascii")
        # Framing keeps adjacent messages and different content types distinct.
        digest.update(role.encode("ascii") + kind + len(data).to_bytes(8, "big"))
        digest.update(data)
        if role == "user":
            break
    return digest.hexdigest()[:32]
