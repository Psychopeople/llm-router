"""Run layout shared by the launcher, isolated SWE worker and offline reports."""

import hashlib
import json
import random
import re
from pathlib import PurePosixPath

from app.config import EFFORTS, RouterConfig, UsagePrices, validate_effort_profiles
from app.schemas import ModelProfile


AUTO = "auto-router"
PROGRESS = "auto-progress"
DEFAULT_STRATEGIES = (*EFFORTS, AUTO)  # Preserve the four default arms and their request budget.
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


def effort_plan(settings, deploy: RouterConfig, run_id, *, repeats=1, strategies=DEFAULT_STRATEGIES, cases=None, targets=None,
                shadow=False, conflicts=False):
    """Freeze the worker-visible conditions without exposing upstream credentials."""
    if not 1 <= repeats <= 100 or not strategies or len(set(strategies)) != len(strategies):
        raise ValueError("Expected 1–100 repeats and non-duplicate strategies")
    if set(strategies) - {*DEFAULT_STRATEGIES, PROGRESS}:
        raise ValueError("Unknown effort strategy")
    if conflicts and not (shadow or PROGRESS in strategies):
        raise ValueError("Enable progress shadow or auto-progress before testing conflicts")
    if shadow and not set(strategies).intersection(DEFAULT_STRATEGIES):
        raise ValueError("Shadow mode needs at least one existing strategy")
    cases = settings["cases"] if cases is None else cases
    validate_cases(cases)
    targets = {} if targets is None else targets
    validate_targets(targets, cases)
    if set(EFFORTS) - deploy.by_id.keys():
        raise ValueError("The effort mode requires low, medium and high")
    profiles = tuple(deploy.by_id[name] for name in EFFORTS)
    validate_effort_profiles(profiles)
    if profiles[0].upstream_model != settings["model"]:
        raise ValueError("The effort deployment does not match the experiment model")

    gateway = RouterConfig(
        profiles=profiles, policy=deploy.policy, cascade=deploy.cascade,
        usage_prices=UsagePrices.model_validate(settings["prices"]), collect_progress=True,
        progress_routing=PROGRESS in strategies, progress_shadow=shadow, progress_conflicts=conflicts,
        context_engineering={"masking": {"enabled": False}, "handoff": {"enabled": False}},
    )
    config = gateway.model_dump(mode="json")
    # The ledger replays switching with the original forecasts, not the reporting tariff.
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
            groups[label] = dict(strategy=s, repeat=repeat, protocol="native", model=s)
        for offset, iid in enumerate(cases):
            # Rotate starting arm across cases. Every arm receives the same cases.
            start = offset % len(arms)
            for s in arms[start:] + arms[:start]:
                order.append([s if repeat == 1 else f"{s}-r{repeat}", iid])
    plan = {k: v for k, v in settings.items() if k not in ("profile", "prices")}
    plan.update(mode="effort", profiles=public, run_id=run_id, subset="verified", split="test",
                cases=cases, instance_ids=list(cases), arms=groups, groups=list(groups), order=order,
                public_targets=targets, policy=config["policy"], config_sha256=fingerprint,
                forecast_rates={p.id: dict(cost_in_per_1m=p.cost_in_per_1m, cost_out_per_1m=p.cost_out_per_1m)
                                for p in profiles},
                progress_policy=dict(active=gateway.progress_routing, shadow=shadow, conflicts=conflicts))
    return plan, config


def replay_config(plan, *, conflicts=None):
    """Rebuild a non-routable local pricing snapshot from the public experiment manifest."""
    if conflicts is None:
        conflicts = plan["progress_policy"]["conflicts"]
    profiles = [dict(p, **plan["forecast_rates"][k]) for k, p in plan["profiles"].items()]
    return RouterConfig.model_validate(dict(profiles=profiles, policy=plan["policy"], collect_progress=True,
                                            progress_routing=True, progress_conflicts=conflicts))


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
    if arm["strategy"] not in (*DEFAULT_STRATEGIES, PROGRESS) or model != arm["strategy"]:
        raise ValueError("No runtime policy for this strategy")
    if model == PROGRESS and not plan.get("progress_policy", {}).get("active"):
        raise ValueError("Missing progress policy in experiment configuration")
    # All efforts share the same billing rates. Never force the template's ID on auto.
    return ModelProfile.model_validate(plan["profiles"][model if model in EFFORTS else "medium"])
