"""Select a profile from a single configuration snapshot."""

from collections.abc import Mapping, Sequence
from dataclasses import replace
from time import perf_counter

from ..config import RouterConfig
from ..plugins.base import SignalPlugin
from ..plugins.harness_signals import HarnessSignals
from ..plugins.heuristic import HeuristicClassifier
from ..plugins.slow_judge import SlowJudgeClassifier
from ..schemas import CanonicalRequest, DecisionResult, RoutingContext
from ..state import SessionState
from .progress import recommend


MODEL_ABLATIONS = frozenset({"no_handoff", "no_cache_penalty", "no_masking", "no_slow_path"})


def routing_options(model: str, headers: Mapping[str, str]) -> tuple[str, frozenset[str]]:
    """解析模型别名，将消融后缀与请求头中的开关取并集。"""
    base, *suffixes = model.split("+")
    if suffixes and (not base or any(flag not in MODEL_ABLATIONS for flag in suffixes)):
        raise ValueError("Invalid model ablation suffix")
    value = headers.get("x-router-ablation", "")
    header_flags = {flag.strip().lower() for flag in value.split(",")}
    return base, MODEL_ABLATIONS.intersection(header_flags.union(suffixes))


class RoutingEngine:
    def __init__(self, config: RouterConfig, judge: SlowJudgeClassifier,
                 plugins: Sequence[SignalPlugin] | None = None) -> None:
        self.config = config
        self.judge = judge
        self.plugins = (HarnessSignals(),) if plugins is None else tuple(plugins)
        self.fast = HeuristicClassifier()

    async def decide(self, request: CanonicalRequest, state: SessionState,
                     headers: Mapping[str, str], *, dry_run: bool = False,
                     upstream_base_url: str | None = None) -> DecisionResult:
        started = perf_counter()
        model, flags = routing_options(request.model, headers)
        forced = headers.get("x-force-profile")
        candidates = self.config.profiles
        if upstream_base_url is not None and forced is None:
            candidates = tuple(p for p in candidates if p.base_url == upstream_base_url)
            if not candidates:
                raise ValueError("No profile serves the upstream that owns previous_response_id")
        ctx = RoutingContext(request, candidates, state=state, headers=headers)
        for plugin in self.plugins:
            plugin.extract(ctx)

        use_progress = model == "auto-progress" and self.config.progress_routing and forced is None
        if use_progress:
            result = self.progress_decision(ctx, flags, shadow=False)
        elif forced is not None or model != "auto-router":
            target = forced if forced is not None else model
            if target not in self.config.by_id:
                raise ValueError("Unknown forced profile" if forced is not None else "Unknown model")
            if forced is None and all(p.id != target for p in ctx.candidates):
                if upstream_base_url is not None and self.config.by_id[target].base_url != upstream_base_url:
                    raise ValueError("Requested profile cannot resolve previous_response_id on its upstream")
                raise ValueError("Requested profile does not support tools")
            result = DecisionResult(
                chosen_profile=target, confidence=1.0, signals=ctx.signals,
                decision_path="forced" if forced is not None else "explicit",
                reason="forced by header" if forced is not None else "explicit profile requested",
            )
        else:
            result = self.fast.classify(ctx)
            eligible = (self.config.slow_judge.enabled
                        and result.confidence < self.config.cascade.fast_confidence_threshold
                        and "no_slow_path" not in flags)
            if eligible and dry_run:
                available = self.judge.breaker.would_allow()
                result.signals["would_consult_judge"] = available
                if not available:
                    result.decision_path = "fallback_breaker_open"
            elif eligible:
                if not self.judge.breaker.allow_request():
                    result.decision_path = "fallback_breaker_open"
                else:
                    judged = await self.judge.classify(ctx)
                    if judged is None:
                        result.decision_path = "fallback_slow_error"
                    else:
                        result = judged
        if not use_progress:
            self._govern(ctx, result, flags)
            if self.config.progress_shadow and forced is None:
                shadow = self.progress_decision(ctx, flags, shadow=True)
                result.shadow_memory = shadow.shadow_memory
                result.signals["progress_policy"] = shadow.signals["progress_policy"]
        result.ablations = sorted(flags)
        result.decision_ms = (perf_counter() - started) * 1000
        return result

    def progress_decision(self, ctx: RoutingContext, flags: frozenset[str], *, shadow: bool) -> DecisionResult:
        state = ctx.state
        memory = state.shadow_memory if shadow else state.progress_memory
        if shadow:
            # Simulate the candidate's cooldown independently of the action actually sent.
            prior = self.config.by_id.get(memory.previous)
            state = replace(state, prev_profile_id=memory.previous, cooldown_remaining=memory.cooldown,
                            prev_cache_group=prior.cache_group if prior else None)
            ctx = replace(ctx, state=state, signals=ctx.signals.copy())
        proposal = recommend(state.progress, memory, conflicts=self.config.progress_conflicts)
        result = DecisionResult(chosen_profile=proposal.profile, confidence=1, decision_path="progress_rule",
                                signals=ctx.signals, reason=proposal.reason)
        self._govern(ctx, result, flags)
        gate = result.switch_penalty_details
        updated = proposal.after(result.chosen_profile, gate["next_cooldown_remaining"])
        if shadow:
            result.shadow_memory = updated
        else:
            result.progress_memory = updated
        delta = state.progress
        result.signals["progress_policy"] = dict(
            mode="shadow" if shadow else "active", rule=proposal.reason, recommended=proposal.profile,
            profile=result.chosen_profile, blocked_by=gate["blocked_by"], cooldown=gate["cooldown_remaining"],
            active_error=bool(ctx.signals["failure"] or ctx.signals["tool_loop"]),
            estimated_prompt_tokens=ctx.signals["estimated_prompt_tokens"],
            stall_observed=bool(delta and delta.progress == "unchanged" and delta.steps_without_progress >= 3),
            pending=len(updated.pending), used=len(updated.used),
        )
        return result

    def _govern(self, ctx: RoutingContext, result: DecisionResult, flags: frozenset[str]) -> None:
        """Compare dollar costs on one step, keeping state changes in the caller's transaction."""
        state = ctx.state
        policy = self.config.policy
        prev = self.config.by_id.get(state.prev_profile_id)
        target = self.config.by_id[result.chosen_profile]
        recommendation_reason = result.reason
        direction = "initial"
        if prev is not None:
            if target.tier > prev.tier:
                direction = "upgrade"
            elif target.tier < prev.tier:
                direction = "downgrade"
            else:
                direction = "stay" if target.id == prev.id else "lateral"

        previous_group = state.prev_cache_group
        if previous_group is None and prev is not None:
            previous_group = prev.cache_group
        same_group = previous_group == target.cache_group if previous_group is not None else None
        prompt_tokens = ctx.signals["estimated_prompt_tokens"]
        prefix_tokens = min(state.estimated_prefix_tokens, prompt_tokens)
        penalty = 0.0
        if same_group is False and "no_cache_penalty" not in flags:
            penalty = prefix_tokens * (target.cost_in_per_1m / 1_000_000) * (1 - target.cache_discount)
        weight = {"upgrade": policy.lambda_up, "downgrade": policy.lambda_down, "lateral": 1.0}.get(direction, 0.0)
        if "no_cache_penalty" in flags:
            weight = 0.0
        weighted = weight * penalty
        # The default forecast uses input only. An operator can supply an observed
        # output budget per profile to price different efforts on the same model.
        units = prompt_tokens / 1_000_000
        retry_cost = units * prev.cost_in_per_1m if prev else 0.0
        input_savings = units * (prev.cost_in_per_1m - target.cost_in_per_1m) if prev else 0.0
        output_savings = 0.0
        if prev:
            output_savings = (prev.expected_output_tokens * prev.cost_out_per_1m
                              - target.expected_output_tokens * target.cost_out_per_1m) / 1_000_000
        savings = input_savings + output_savings
        net = savings - weighted
        active_error = ctx.signals["failure"] or ctx.signals["tool_loop"]
        recovery = ctx.signals["consecutive_errors"] >= 2 or ctx.signals["tool_loop"]

        bypass = None
        if result.decision_path in {"explicit", "forced"}:
            bypass = result.decision_path
        elif prev and all(candidate.id != prev.id for candidate in ctx.candidates):
            bypass = "previous_profile_ineligible"

        blocked = None
        if not bypass and direction == "downgrade":
            if active_error:
                blocked = "active_error"
            elif state.cooldown_remaining and "no_cache_penalty" not in flags:
                blocked = "cooldown"
            elif net <= policy.hysteresis_margin:
                blocked = "hysteresis"
        elif not bypass and direction == "upgrade" and not recovery and weighted > retry_cost:
            blocked = "cache_penalty"

        if blocked:
            result.chosen_profile = prev.id
            result.reason = f"keep previous profile ({blocked})"
        remaining = state.cooldown_remaining if prev else 0
        if direction == "upgrade" and not blocked:
            remaining = policy.downgrade_cooldown_steps
        elif not active_error:
            remaining = max(0, remaining - 1)
        result.switch_penalty_details = {
            "applied": not bypass and direction in {"upgrade", "downgrade"},
            "direction": direction, "same_cache_group": same_group,
            "estimated_prefix_tokens": prefix_tokens,
            "cache_penalty_usd": penalty, "direction_weight": weight,
            "weighted_cache_penalty_usd": weighted, "penalty_usd": weighted,
            "estimated_input_savings_usd": input_savings, "estimated_output_savings_usd": output_savings,
            "estimated_savings_usd": savings, "net_savings_usd": net,
            "upgrade_retry_budget_usd": retry_cost, "hysteresis_margin": policy.hysteresis_margin,
            "cooldown_remaining": state.cooldown_remaining, "next_cooldown_remaining": remaining,
            "blocked_by": blocked, "bypassed_by": bypass, "cache_policy_ablated": "no_cache_penalty" in flags,
            "recommended_profile": target.id, "final_profile": result.chosen_profile,
            "recommendation_reason": recommendation_reason,
        }
