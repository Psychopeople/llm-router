"""Compose the Step 06 prompt before starting workers. Never change the shared calibration plan."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path

import yaml


ASSETS = Path(__file__).with_name("prompts")
PROFILES = ("legacy", "auto-tests", "official", "official-devskills")
DEFAULT = "official-devskills"
# Fingerprint shared by both original Step 06 cohorts, before profile metadata existed.
LEGACY_SHA256 = "0a0caba9f6976778445e7f426e8c752263318bcbeb5062eca158345e2a9eeb7b"


def add_argument(parser):
    parser.add_argument("--prompt-profile", choices=PROFILES,
                        help=f"New runs default to {DEFAULT}. Existing runs retain their manifest.")


def fingerprint(plan, task):
    system = plan["system"] + plan["action"]["native"]
    label = plan.get("prompt_profile", "")
    return sha256((label + system + "\0" + task).encode("utf8")).hexdigest()


def configure(base, profile):
    """Use the frozen action protocol for every profile, including historical reproductions."""
    if profile not in PROFILES or "prompt_profile" in base:
        raise ValueError("Expected a known profile and an unmodified calibration plan")
    if profile == "legacy":
        return dict(base)
    if profile == "auto-tests":
        marker = "\nwith python -m pytest."
        if base["task"].count(marker) != 1:
            raise ValueError("Unexpected calibration test instruction")
        plan = dict(base, task=base["task"].replace(marker, "."))
    else:
        agent = yaml.safe_load((ASSETS / "swebench.yaml").read_text(encoding="utf8"))
        plan = dict(base, system=agent["system_template"], task=agent["instance_template"])
        if profile == "official-devskills":
            # Hu et al., Appendix A.4.2. Keep the behavior advice separate from the issue and action protocol.
            skills = (ASSETS / "devskills.txt").read_text(encoding="utf8").strip()
            if not skills:
                raise ValueError("Empty DevSkills prompt")
            plan["system"] += "\n" + skills + "\n\n"
    plan["prompt_profile"] = profile
    plan["prompt_sha256"] = fingerprint(plan, plan["task"])
    return plan


def validate(plan):
    """Pre-profile manifests must remain readable, including interrupted runs."""
    name = plan.get("prompt_profile", "legacy")
    if name not in PROFILES:
        raise ValueError("Unknown prompt profile")
    expected = LEGACY_SHA256 if name == "legacy" else plan.get("prompt_sha256")
    if expected != fingerprint(plan, plan["task"]):
        raise ValueError("Prompt changed after preparation")
    return name
