"""Reduce executor facts into a versioned trace. No prompt parsing, routing or stopping."""

import re
from typing import Any

from scripts.workspace_evidence import fingerprint


def is_digest(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


def repair_evidence(checks, runs):
    """Use only verified call failures tied to code exercised in this run."""
    repairs, conflicts = set(), set()
    for check, run in zip(checks, runs):
        links = run.get("repair_links")
        if not isinstance(links, dict):
            continue
        direct = run.get("assertion_conflicts")
        for node in check["failed"]:
            scope = links.get(node)
            if not is_digest(scope):
                continue
            # Scope identifies changed code actually executed by this test.
            # A re-read or an unrelated workspace change must not renew it.
            key = fingerprint([check["environment"], check["selection"], node, scope])[:32]
            if node in check.get("target_repairs", ()):
                repairs.add(key)
            if isinstance(direct, list) and node in direct:
                conflicts.add(key)
    return {k: sorted(v)[:6] for k, v in (("repairs", repairs), ("conflicts", conflicts)) if v}


def action_issue(command, output, code, exception=False):
    """Classify only observed tool failures. Never read a user/model claim as a test result."""
    if exception:
        return "tool_error"
    if code == 0:
        return None
    if not isinstance(code, int):
        return "tool_error"
    sample = output[:2048] + "\n" + output[-2048:]
    if ((code in (126, 127) and re.search(r"command not found|No such file|Permission denied", sample))
            or re.search(r"(?i)no module named ['\"]?pytest(?:['\"]|\s|$)", sample)):
        return "environment_error"
    if code == 1 and not output.strip() and re.fullmatch(
            r"\s*(?:cd /testbed &&\s*)?(?:rg|grep)\s+[^;&|<>\n]+", command):
        return "search_empty"
    return "command_error"


def observation_facts(command, observation):
    """The raw tool observation stays in the executor's own trajectory."""
    output = observation.get("raw_output") or ""
    issue = action_issue(command, output, observation.get("returncode"), observation.get("exception_info"))
    invoked = re.search(r"(?:^|&&|;|\n)\s*(?:python[0-9.]*\s+-m\s+)?pytest(?:\s|$)", command)
    return dict(issue=issue, pytest_requested=bool(invoked),
                observation_sha256=fingerprint(output) if output.strip() else None)


def _results(run):
    """Require actual call-phase execution and a consistent complete pytest session."""
    outcomes = run.get("outcomes")
    if (not isinstance(outcomes, dict) or not outcomes or run.get("collection_errors") != []
            or type(run.get("selected")) is not int or type(run.get("executed")) is not int
            or run.get("duplicate_phase") is not False or run.get("selected") != len(outcomes)
            or type(run.get("exit_code")) is not int or run["exit_code"] not in (0, 1)):
        return None
    results = {}
    executed = 0
    for node, phases in outcomes.items():
        if (not isinstance(node, str) or not node or not isinstance(phases, dict)
                or phases.get("teardown") != "passed"):
            return None
        if phases.get("setup") == "skipped" and "call" not in phases:
            results[node] = "skipped"
        elif phases.get("setup") == "passed" and phases.get("call") in ("passed", "failed", "skipped"):
            results[node] = phases["call"]
            executed += 1
        else:
            return None
    if (executed != run.get("executed") or not executed
            or not any(v != "skipped" for v in results.values())
            or ("failed" in results.values()) != bool(run["exit_code"])):
        return None
    return results


class ProgressTracker:
    """One per episode. Baselines come only from this agent's own clean-tree actions."""

    def __init__(self, session, environment, initial, *, targets=()):
        self.session = session
        self.environment = environment
        self.environment_id = fingerprint(environment)
        self.targets = frozenset(targets)
        self.version = self._version(initial)
        self.original = self.version if not initial.get("paths") else None
        self.revision = 0
        self._next = (1, 1)
        self._seen = set()
        self._baseline = {}
        self._last = {}
        self._coverage = {}
        self._tested_env = None
        self._reproduced = set()
        self._observations = set()
        self._idle = 0
        self._blocked = False

    def _version(self, workspace):
        if (workspace.get("head") == self.environment.get("head") and workspace.get("head")
                and is_digest(workspace.get("version")) and isinstance(workspace.get("paths"), list)):
            return workspace["version"]
        return None

    def _validate(self, attempt, run):
        if (run.get("calibration_id") != attempt["calibration_id"] or run.get("session") != self.session
                or run.get("step") != str(attempt["step"]) or run.get("attempt") != str(attempt["attempt"])):
            return "unmatched_attempt"
        if (not self.version or run.get("version_start") != self.version or run.get("version_end") != self.version):
            return "stale_or_unknown_version"
        env = run.get("environment_version")
        selection = run.get("selection_version")
        if (not is_digest(env) or run.get("environment_end") != env
                or run.get("environment_id") != self.environment_id
                or any(run.get(k) != self.environment.get(k) for k in ("python", "cwd"))):
            return "different_environment"
        observed = _results(run)
        if not is_digest(selection) or not observed:
            return "incomplete_tests"
        return observed

    def _checks(self, attempt, runs):
        # Validate a compound shell action before mutating any baseline or
        # carrying conclusions into the next action.
        verified = [self._validate(attempt, run) for run in runs]
        if any(isinstance(v, str) for v in verified):
            return [{"invalid": v if isinstance(v, str) else "mixed_validity"} for v in verified]
        if len({run["environment_version"] for run in runs}) > 1:
            return [{"invalid": "mixed_environments"} for _ in runs]
        return [self._compare(run, observed) for run, observed in zip(runs, verified)]

    def _compare(self, run, observed):
        env, selection = run["environment_version"], run["selection_version"]
        if self._tested_env != env:
            self._coverage.clear()
            self._tested_env = env
        group = (env, selection, tuple(sorted(observed)))
        previous = self._last.get(group)
        failures = {node for node, v in observed.items() if v == "failed"}
        passes = {node for node, v in observed.items() if v == "passed"}
        signatures = run.get("failure_ids")
        signatures = signatures if isinstance(signatures, dict) else {}
        signatures = {n: signatures[n] for n in failures if is_digest(signatures.get(n))}
        links = run.get("repair_links")
        links = {n: links[n] for n in failures & self.targets
                 if isinstance(links, dict) and is_digest(links.get(n))}
        repeated = None
        targeted = []
        if previous and previous[0] != self.version:
            repeated = sorted(n for n, sig in signatures.items() if previous[1].get(n) == sig)
            # An unrelated edit changes the tree but not the implementation
            # exercised by this test. Preserve Step 02's broader observation.
            targeted = [n for n in repeated if n in links and links[n] != previous[2].get(n)]
        self._last[group] = (self.version, signatures, links)
        if self.version == self.original:
            # Conflicting results on unchanged code cannot establish a reliable baseline.
            if self._baseline.setdefault(group, observed) != observed:
                self._baseline[group] = None
        baseline = self._baseline.get(group)
        new_failures = fixed = existing = None
        if baseline is not None:
            new_failures = sorted(n for n in failures if baseline[n] == "passed")
            fixed = sorted(n for n in passes if baseline[n] == "failed")
            existing = sorted(n for n in failures if baseline[n] == "failed")

        reproduced = set()
        if self.version == self.original:
            reproduced = (failures & self.targets) - self._reproduced
            self._reproduced.update(reproduced)
        new_coverage = 0
        for node, outcome in observed.items():
            if outcome == "skipped":
                continue
            prior = self._coverage.get(node)
            if prior is None:
                self._coverage[node] = outcome
                new_coverage += 1
            elif prior != outcome:
                self._coverage[node] = "conflict"
        return dict(selection=selection, environment=env, passed=len(passes), failed=sorted(failures),
                    skipped=len(observed) - len(failures) - len(passes), new_coverage=new_coverage,
                    first_reproductions=sorted(reproduced), existing_failures=existing,
                    new_failures=new_failures, fixed=fixed, same_failure_after_edit=repeated,
                    **({"target_repairs": targeted} if targeted else {}))

    def _status(self, nodes):
        values = {self._coverage.get(node) for node in nodes}
        if not values or "conflict" in values:
            return "unknown"
        if "failed" in values:
            return "failed"
        if None in values:
            return "partial" if "passed" in values else "unknown"
        return "passed"

    def observe(self, attempt, *, action=None, workspace=None, sessions=(), budget=None):
        """Reduce one attempt, including a rejected generation with no action."""
        key, outcome = attempt["calibration_id"], attempt["outcome"]
        step, retry = attempt["step"], attempt["attempt"]
        if (attempt["session"] != self.session or key in self._seen or self._next != (step, retry)
                or outcome not in ("action", "format_error", "error")
                or (outcome == "action") != (action is not None)
                or (action is not None and action.get("calibration_id") != key)
                or (action is None and (workspace is not None or sessions))):
            raise ValueError("Out-of-order or mismatched executor evidence")
        self._seen.add(key)
        self._next = (step + 1, 1) if action is not None else (step, retry + 1)
        previous = self.version
        changed = None
        checks: list[dict[str, Any]] = []
        progress = "unknown"
        kind = "request_error" if outcome == "error" else outcome
        phase = "blocked"
        if action is not None:
            workspace = workspace or {}
            self.version = self._version(workspace)
            if self.version != previous:
                self.revision += 1
                self._observations.clear()
            if self.version and previous:
                changed = self.version != previous
            if changed is not False:
                self._coverage.clear()
            issue = action.get("issue")
            if sessions is None or (action.get("pytest_requested") and not sessions):
                checks = [{"invalid": "probe_unavailable"}]
            elif issue in ("tool_error", "environment_error"):
                checks = [{"invalid": "execution_interrupted"}] if sessions else []
            else:
                checks = self._checks(attempt, sessions)
            if issue in ("tool_error", "environment_error") or any("invalid" in c for c in checks):
                # The relative order of a stale, interrupted or unbound test cannot prove a pass.
                self._coverage.clear()
            if action.get("submitted"):
                kind = "empty_submission" if action.get("empty") else "submitted"
                phase = "submission"
            elif issue in ("tool_error", "environment_error"):
                kind = issue
            elif checks:
                phase = "verification"
                if any("invalid" in c for c in checks) or "conflict" in self._coverage.values():
                    kind = "unverified_tests"
                elif any(c["new_failures"] for c in checks):
                    kind = "new_regression"
                elif any(c["first_reproductions"] for c in checks):
                    kind = "first_reproduction"
                elif any(c["same_failure_after_edit"] for c in checks):
                    kind = "repeated_failure"
                elif any(c["failed"] for c in checks):
                    kind = "test_failure"
                else:
                    kind = "tests_passed"
            elif issue:
                kind = issue
            elif changed:
                kind, phase = "edited", "repair"
            elif action.get("exit_code") == 0:
                kind, phase = "observation", "exploration"
            else:
                kind = "command_error"

            observation = action.get("observation_sha256")
            fresh = (kind == "observation" and is_digest(observation) and observation not in self._observations)
            if fresh:
                self._observations.add(observation)
            recovered = self._blocked and phase != "blocked" and action.get("exit_code") == 0
            self._blocked = kind in ("environment_error", "tool_error")
            if changed or fresh or recovered or (self._coverage and any(c.get("new_coverage") for c in checks)):
                progress = "observed"
            elif (self.version and (checks or is_digest(observation)) and phase in ("verification", "exploration")
                  and kind != "unverified_tests"):
                progress = "unchanged"
            self._idle = self._idle + 1 if progress == "unchanged" else 0

        row = dict(session=self.session, calibration_id=key, step=step, attempt=retry, outcome=outcome,
                    environment_id=self.environment_id, previous_version=previous, version=self.version,
                    revision=self.revision, changed=changed, paths=(workspace or {}).get("paths"),
                    exit_code=(action or {}).get("exit_code"), phase=phase, kind=kind, progress=progress,
                    steps_without_progress=self._idle, tests=self._status(self._coverage),
                    targets=self._status(self.targets), covered=len(self._coverage),
                    tested_version=self.version if self._coverage else None, checks=checks,
                    remaining=budget)
        if (checks and self.original and self.version != self.original and row["tests"] == "failed"
                and kind in ("test_failure", "new_regression", "repeated_failure")):
            links = repair_evidence(checks, sessions)
            if links:
                row["evidence"] = links
        # Only an executor that constrains its next action can issue this
        # one-request contract. Never derive it from a command or tool output.
        contract = (action or {}).get("completion_contract")
        if (isinstance(contract, dict) and self.original and self.version and self.version != self.original
                and contract.get("version") == self.version and contract.get("mechanical_only") is True
                and contract.get("requirements_verified") is True and not action.get("issue")
                and row["exit_code"] == 0 and kind in ("tests_passed", "observation")
                and row["tests"] == row["targets"] == "passed"):
            row["evidence"] = dict(requirements_verified=True, mechanical_only=True)
        return row
