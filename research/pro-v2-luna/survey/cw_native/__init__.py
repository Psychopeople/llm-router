"""Single-model adapter for the pinned CodeWhale Rust routing functions."""
from functools import lru_cache
import json
import os
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent
JOINT = {
    "fast": {"off": "low", "high": "low", "max": "medium"},
    "strong": {"off": "medium", "high": "high", "max": "high"},
}
CATALOG = {"off": "low", "high": "medium", "max": "high"}
OPTIONS = {"tier": ("fast", "strong"), "thinking": ("off", "high", "max")}


def binary():
    if "CW_NATIVE_BIN" in os.environ:
        return Path(os.environ["CW_NATIVE_BIN"]).resolve()
    name = "cw-native.exe" if os.name == "nt" else "cw-native"
    for location in (HERE, HERE.parent):
        if (location / name).is_file():
            return location / name
    return HERE.parents[1] / "local" / "survey05" / "cw-native" / "crate" / "target" / "release" / name


def _call(op, **params):
    raw = json.dumps({"op": op, **params}, allow_nan=False, ensure_ascii=False)
    p = subprocess.run([str(binary())], input=(raw + "\n").encode(), capture_output=True,
                       check=True, timeout=15)
    reply = json.loads(p.stdout)
    if "error" in reply:
        raise ValueError(reply["error"])
    return reply["result"]


def _inputs(text):
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Empty CodeWhale state")
    # The common summary has a one-line task followed by recent observations.
    if text.startswith("Coding task: "):
        latest, _, recent = text.removeprefix("Coding task: ").partition("\n")
    else:
        latest, recent = text, ""
    return dict(latest_request=latest, recent_context=recent)


@lru_cache(maxsize=1)
def _questions():
    response = _call("request", latest_request="offline", recent_context="")
    return response["questions"]


def questions():
    """Restore source order after the Rust JSON map's alphabetical serialization."""
    raw = _questions()
    ordered = {}
    for name, labels in OPTIONS.items():
        q = raw[name]
        ordered[name] = dict(type=q["type"], instructions=q["instructions"],
                             criteria={label: q["criteria"][label] for label in labels})
    return json.loads(json.dumps(ordered))


def state(text):
    """Original CodeWhale state fields for Open-Jev compile_request."""
    return _call("request", **_inputs(text))["state"]


def catalog(text):
    return _call("catalog", **_inputs(text))


def parse(text):
    result = _call("parse", text=text)
    # Upstream accepts missing/unknown effort as an absent recommendation.
    # Use Auto's high (= ordinary reasoning here) for that declared fallback.
    thinking = result["thinking"]
    if thinking in CATALOG:
        effort = CATALOG[thinking]
    else:
        effort = {"minimal": "low", "low": "low", "medium": "medium",
                  "xhigh": "high", "ultra": "high"}.get(thinking, "medium")
    return dict(effort=effort, reason="cw_catalog", **result)


def select(scores, saving, *, confidence=None, abstained=(), choices=None):
    """Prefer the actual Open-Jev format_response choice and confidence for each question."""
    if type(saving) is not bool:
        raise ValueError("Invalid cost-saving flag")
    answers = {}
    for key, labels in OPTIONS.items():
        ps = scores.get(key)
        if not isinstance(ps, dict) or set(ps) != set(labels):
            continue
        chosen = choices[key] if choices is not None else max(labels, key=ps.__getitem__)
        conf = confidence[key] if confidence is not None else ps[chosen]
        answers[key] = dict(type="choice", choice=chosen, probabilities=ps,
                            confidence=conf, abstained=key in abstained)
    r = _call("select", saving=saving, response=dict(answers=answers))
    evidence = r["decision"]
    acted = r["tier"] is not None
    gated = evidence.get("cost_saving_kept_fast", False)
    tier = r["tier"] if acted else ("fast" if saving else "strong")
    thought = evidence.get("thinking", r["default_thinking"])
    observed = r.get("observed_thinking") or {}
    reason = ("cw_tier_fallback" if not acted else "cw_gate_fast" if gated else
              "cw_saving" if saving else "cw_joint")
    return dict(
        effort=JOINT[tier][thought], reason=reason,
        tier=evidence["choice"], tier_bp=evidence["probabilities_bp"],
        tier_confidence_bp=evidence["confidence_bp"],
        thinking=observed.get("choice"), thinking_bp=observed.get("probabilities_bp", {}),
        thinking_confidence_bp=observed.get("confidence_bp"),
        min_confidence_bp=evidence["min_confidence_bp"], saving=saving, gate_bp=r["threshold"],
        gated=gated, tier_accepted=acted, thinking_accepted="thinking" in evidence,
        effective_tier=tier, effective_thinking=thought,
        confidence_source="format_response" if confidence is not None else "winning_probability",
    )
