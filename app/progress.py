"""Optional, bounded executor facts. No messages, commands, file names, test IDs or grades."""

import hashlib
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

if TYPE_CHECKING:
    from .state import SessionState


MAX_HEADER = 2048
Opaque = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Count = Annotated[int, Field(ge=0, le=10**9)]
Index = Annotated[int, Field(ge=1, le=10**9)]
Status = Literal["unknown", "passed", "failed", "partial"]


class EffortEvidence(BaseModel):
    """Opaque, per-test evidence for a single executor update. No raw paths or diagnostics."""
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    repairs: tuple[Opaque, ...] = Field(default=(), max_length=6)
    regressions: tuple[Opaque, ...] = Field(default=(), max_length=6)
    conflicts: tuple[Opaque, ...] = Field(default=(), max_length=6)
    requirements_verified: bool = False
    mechanical_only: bool = False


class ProgressDelta(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    session: Opaque
    calibration_id: Opaque
    next_id: Opaque
    step: Index
    attempt: Index
    environment_id: Digest
    revision: Count
    previous_version: Digest | None
    version: Digest | None
    tested_version: Digest | None
    kind: Literal["format_error", "request_error", "command_error", "environment_error", "tool_error",
                  "search_empty", "unverified_tests", "test_failure", "tests_passed", "new_regression",
                  "first_reproduction", "repeated_failure", "edited", "observation", "submitted", "empty_submission"]
    phase: Literal["exploration", "repair", "verification", "submission", "blocked"]
    progress: Literal["unknown", "observed", "unchanged"]
    steps_without_progress: Count
    tests: Status
    targets: Status
    covered: Count
    new_failures: Count | None
    fixed: Count | None
    evidence: EffortEvidence | None = None

    @model_validator(mode="after")
    def consistent(self):
        if self.covered:
            if not self.version or self.tested_version != self.version:
                raise ValueError("Stale test evidence")
        elif self.tested_version is not None or self.tests != "unknown" or self.targets != "unknown":
            raise ValueError("No verified observations")
        if not self.covered and (self.new_failures is not None or self.fixed is not None
                                 or self.kind in ("tests_passed", "new_regression", "first_reproduction",
                                                  "repeated_failure", "test_failure")):
            raise ValueError("Unverified test conclusion")
        if self.kind == "format_error" and self.previous_version != self.version:
            raise ValueError("A rejected command cannot edit the workspace")
        if self.kind == "new_regression" and not self.new_failures:
            raise ValueError("Regression without a comparison")
        return self

    @classmethod
    def for_request(cls, row, key):
        def count(name):
            checks = row["checks"]
            if not row["tested_version"] or not checks or row["tests"] == "unknown":
                return None
            # Count only confirmed, distinct changes. An incomparable selection
            # cannot erase a known regression, nor justify reporting zero.
            known = {node for check in checks for node in check.get(name) or ()}
            if not known and any(check.get(name) is None for check in checks):
                return None
            return len(known)

        evidence = dict(row.get("evidence") or {})
        if row["kind"] == "new_regression" and count("new_failures"):
            # A regression remains the same problem across unrelated changes or reruns.
            evidence["regressions"] = sorted({
                hashlib.sha256((check["environment"] + check["selection"] + node).encode()).hexdigest()[:32]
                for check in row["checks"] for node in check.get("new_failures") or ()
            })[:6]
        for name in ("repairs", "regressions", "conflicts"):
            if name in evidence:
                evidence[name] = tuple(evidence[name])
        fields = cls.model_fields.keys() - {"next_id", "new_failures", "fixed", "evidence"}
        return cls(**{k: row[k] for k in fields}, next_id=key, new_failures=count("new_failures"),
                   fixed=count("fixed"), evidence=EffortEvidence(**evidence) if evidence else None)

    def digest(self) -> str:
        # Preserve the digest of existing Step 02 packets that had no optional evidence.
        raw = self.model_dump_json(exclude={"evidence"} if self.evidence is None else None)
        return hashlib.sha256(raw.encode("ascii")).hexdigest()


def receive_progress(raw: str | None, previous: "SessionState", *, session: str, key: str | None,
                     step: int | None, attempt: int | None) -> tuple[str, ProgressDelta | None]:
    """Bind the previous execution to this request while holding the session lock."""
    if raw is None:
        initial = key and previous.step_index == 0 and (step, attempt) == (1, 1)
        return ("initial" if initial else "missing"), None
    if len(raw) > MAX_HEADER or not raw.isascii():
        return "invalid", None
    try:
        event = ProgressDelta.model_validate_json(raw)
    except ValidationError:
        return "invalid", None
    if (event.session != session or event.next_id != key or event.calibration_id == key
            or event.calibration_id != previous.last_attempt_id or event.step != previous.step_index
            or event.attempt != previous.last_attempt_index):
        return "unmatched", None
    if event.kind in ("submitted", "empty_submission", "request_error"):
        return "terminal", None
    next_pair = (event.step, event.attempt + 1) if event.kind == "format_error" else (event.step + 1, 1)
    if (step, attempt) != next_pair:
        return "out_of_order", None
    last = previous.progress
    if last and (event.previous_version != last.version or event.environment_id != last.environment_id):
        return "stale", None
    expected = (last.revision if last else 0) + int(event.version != event.previous_version)
    if event.revision != expected or (last is None and (event.step, event.attempt) != (1, 1)):
        return "stale", None
    return "accepted", event
