"""Deterministic test doubles. No model, API key or network."""
from .api import EFFORTS, RouterDecision


class Cycle:
    def decide(self, state):
        effort = EFFORTS[len(state.effort_history) % 3]
        return RouterDecision(effort, {effort: 1.0}, {"reason": "offline cycle"})

    def stage(self, state):
        return "start" if state.progress is None else state.progress["phase"]


class KeepPrevious:
    """Fixture for testing the optional constraint boundary, not a research strategy."""
    def apply(self, state, decision):
        return RouterDecision(state.previous_effort or decision.effort, metadata={"reason": "fixture"})
