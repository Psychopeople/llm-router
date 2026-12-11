"""A signal plugin enriches context; a classifier chooses from its candidates."""

from collections.abc import Awaitable
from typing import Protocol

from ..schemas import DecisionResult, RoutingContext


class SignalPlugin(Protocol):
    def extract(self, ctx: RoutingContext) -> None: ...


class DecisionClassifier(Protocol):
    def classify(self, ctx: RoutingContext) -> DecisionResult | Awaitable[DecisionResult | None]: ...
