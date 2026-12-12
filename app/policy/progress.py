"""One-step effort proposals. No prompt parsing, network, tool execution or stopping."""

from dataclasses import dataclass

from ..progress import ProgressDelta


MAX_USED = 256


@dataclass(frozen=True, slots=True)
class EffortMemory:
    """Updated on successful requests only. A tool outcome acknowledges the last proposal."""
    previous: str | None = None
    cooldown: int = 0
    used: frozenset[str] = frozenset()
    pending: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Proposal:
    profile: str
    reason: str
    used: frozenset[str]
    pending: tuple[str, ...] = ()

    def after(self, profile: str, cooldown: int) -> EffortMemory:
        return EffortMemory(profile, cooldown, self.used, self.pending if profile == "high" else ())


def recommend(delta: ProgressDelta | None, memory: EffortMemory, *, conflicts: bool) -> Proposal:
    used = memory.used
    if delta is None:
        return Proposal("medium", "M_no_evidence", used)
    if delta.kind == "format_error":
        # A rejected generation does not count as a repair or spend its evidence.
        return Proposal(memory.previous or "medium", "retry_same_effort", used, memory.pending)
    if delta.kind not in ("request_error", "tool_error"):
        used = used.union(memory.pending)

    facts = delta.evidence
    if (not delta.version or delta.tested_version != delta.version or not delta.covered
            or delta.kind in ("environment_error", "command_error", "tool_error", "search_empty",
                              "unverified_tests", "request_error", "first_reproduction")):
        return Proposal("medium", "M_" + delta.kind, used)

    if (facts and delta.kind in ("observation", "tests_passed") and delta.revision > 0
            and facts.mechanical_only and facts.requirements_verified
            and delta.tests == delta.targets == "passed" and not delta.new_failures
            and not (facts.repairs or facts.regressions or facts.conflicts)):
        return Proposal("low", "L_verified_mechanical", used)

    if (not facts or delta.phase != "verification" or delta.revision < 1 or delta.tests != "failed"
            or delta.kind not in ("repeated_failure", "new_regression", "test_failure")):
        return Proposal("medium", "M_" + delta.kind, used)

    # One high covers all eligible causes observed in this action. Keep the most
    # important reason for explanation, even when a batch has several failures.
    triggers = (
        ("H2_regression", facts.regressions if delta.kind == "new_regression" and delta.new_failures else ()),
        ("H1_target_persists", facts.repairs if delta.kind in ("repeated_failure", "new_regression")
         and delta.targets == "failed" else ()),
        ("H3_assertion_conflict", facts.conflicts if conflicts else ()),
    )
    pending = tuple(dict.fromkeys(k for _, keys in triggers for k in keys if k not in used))
    if len(used) + len(pending) > MAX_USED:
        return Proposal("medium", "M_evidence_limit", used)
    if pending:
        reason = next(rule for rule, keys in triggers if pending[0] in keys)
        return Proposal("high", reason, used, pending)
    if any(keys for _, keys in triggers):
        return Proposal("medium", "M_already_handled", used)
    return Proposal("medium", "M_insufficient_evidence", used)
