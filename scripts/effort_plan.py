"""Run layout shared by the launcher, isolated SWE worker and offline reports."""

import hashlib
import json
import random
import re
from pathlib import PurePosixPath

from app.config import RouterConfig, UsagePrices
from app.schemas import ModelProfile


EFFORTS = ("low", "medium", "high")
AUTO = "auto-router"
RESERVED = "auto-progress"  # Step 03. Only planning and injected offline fixtures may use this label.
ACTIVE = (*EFFORTS, AUTO)
ABLATIONS = ("no_handoff", "no_masking", "no_slow_path")


def validate_cases(cases):
    if not isinstance(cases, dict) or not cases:
        raise ValueError("Expected a nonempty mapping of instance IDs to visible pytest files")
    for iid, target in cases.items():
        if not isinstance(iid, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*__[\w.-]+-\d+", iid, re.ASCII):
            raise ValueError("Invalid SWE-bench instance ID")
        if (not isinstance(target, str) or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_./-]*\.py", target)
                or ".." in PurePosixPath(target).parts):
            raise ValueError("Expected a relative pytest file")


def validate_targets(targets, cases):
    if not isinstance(targets, dict) or targets.keys() - cases.keys():
        raise ValueError("Public target IDs must belong to the selected cases")
    for nodes in targets.values():
        if (not isinstance(nodes, list) or not nodes or len(nodes) > 256
                or any(not isinstance(n, str) or not n.isprintable() or len(n) > 1024
                       or "::" not in n or not n.split("::")[0].endswith(".py") for n in nodes)
                or len(set(nodes)) != len(nodes)):
            raise ValueError("Expected unique, explicitly known public pytest node IDs")


def effort_plan(settings, deploy: RouterConfig, run_id, *, repeats=1, strategies=ACTIVE, cases=None, targets=None):
    """Freeze the worker-visible conditions without exposing upstream credentials."""
    if not 1 <= repeats <= 100 or not strategies or len(set(strategies)) != len(strategies):
        raise ValueError("Expected 1–100 repeats and non-duplicate strategies")
    if set(strategies) - {*ACTIVE, RESERVED}:
        raise ValueError("Unknown effort strategy")
    cases = settings["cases"] if cases is None else cases
    validate_cases(cases)
    targets = {} if targets is None else targets
    validate_targets(targets, cases)
    if set(EFFORTS) - deploy.by_id.keys():
        raise ValueError("The effort mode requires low, medium and high")
    profiles = tuple(deploy.by_id[name] for name in EFFORTS)
    if (not profiles[0].tier < profiles[1].tier < profiles[2].tier
            or len({(p.upstream_model, p.base_url, p.api_key_env, p.upstream_api, p.cache_group,
                     p.use_configuration_update) for p in profiles}) != 1
            or any(not p.supports_tools or p.upstream_model != settings["model"]
                   or p.extra_body.get("reasoning_effort") != p.id for p in profiles)):
        raise ValueError("All effort profiles must use one tool-capable deployment with distinct ordered efforts")
    common = [{k: v for k, v in p.extra_body.items() if k != "reasoning_effort"} for p in profiles]
    reasoning = common[0].get("reasoning", {})
    if common[0] != common[1] or common[0] != common[2] or not isinstance(reasoning, dict) or "effort" in reasoning:
        raise ValueError("Extra model options must be identical and cannot override the effort")

    gateway = RouterConfig(
        profiles=profiles, policy=deploy.policy, cascade=deploy.cascade,
        usage_prices=UsagePrices.model_validate(settings["prices"]), collect_progress=True,
        context_engineering={"masking": {"enabled": False}, "handoff": {"enabled": False}},
    )
    config = gateway.model_dump(mode="json")
    # Keep the route forecasts in the gateway. The worker needs only the common
    # tariff and effort labels. Include opaque fingerprints to catch config drift.
    fingerprint = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
    public = {k: dict(p.model_dump(mode="json"), base_url="http://127.0.0.1", api_key_env="",
                      extra_body={"reasoning_effort": k}, cache_group="shared")
              for k, p in gateway.metered_profiles.items()}
    groups = {}
    order = []
    rng = random.Random(run_id)
    for repeat in range(1, repeats + 1):
        arms = list(strategies)
        rng.shuffle(arms)
        for s in strategies:
            label = s if repeat == 1 else f"{s}-r{repeat}"
            groups[label] = dict(strategy=s, repeat=repeat, protocol="native", model=AUTO if s == RESERVED else s)
        for offset, iid in enumerate(cases):
            # Rotate starting arm across cases. Every arm receives the same cases.
            start = offset % len(arms)
            for s in arms[start:] + arms[:start]:
                order.append([s if repeat == 1 else f"{s}-r{repeat}", iid])
    plan = {k: v for k, v in settings.items() if k not in ("profile", "prices")}
    plan.update(mode="effort", profiles=public, run_id=run_id, subset="verified", split="test",
                cases=cases, instance_ids=list(cases), arms=groups, groups=list(groups), order=order,
                public_targets=targets, policy=config["policy"], config_sha256=fingerprint)
    return plan, config


def arm_for(plan, group):
    if plan.get("mode") == "effort":
        return plan["arms"][group]
    return {"strategy": plan["profile"]["id"], "repeat": 1, "model": plan["profile"]["id"], "protocol": group}


def session_for(plan, group, iid):
    # group is unique per strategy and repeat, including repeat one.
    key = f"{plan['run_id']}/{group}/{iid}"
    return hashlib.sha256(key.encode()).hexdigest()[:32]


def worker_profile(plan, group):
    """For automatic routing the final profile is not known until gateway reconciliation."""
    if plan.get("mode") != "effort":
        return ModelProfile.model_validate(plan["profile"])
    arm = arm_for(plan, group)
    model = arm["model"]
    if arm["strategy"] not in ACTIVE or model != arm["strategy"]:
        raise ValueError("No runtime policy for this strategy")
    # All efforts share the same billing rates. Never force the template's ID on auto.
    return ModelProfile.model_validate(plan["profiles"][model if model in EFFORTS else "medium"])
