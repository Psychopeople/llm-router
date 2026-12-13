"""One decision, one receipt and at most one callback dispatch per request ID."""
from dataclasses import asdict
import json
import os
from pathlib import Path
from time import monotonic

from .api import RouterState, RouterDecision, HTTPRouter, detached, digest, encoded
from .observe import History


def write(path, value):
    with path.open("xb") as f:
        f.write(encoded(value) + b"\n")


def append(path, value):
    with path.open("ab") as f:
        f.write(encoded(value) + b"\n")


def check_feedback_claim(folder, claim):
    """Compare both markers without mutating either. Never retry an uncertain dispatch."""
    key = claim["event_id"]
    done = folder / (key + ".done")

    def conflict(reason, stored=None):
        append(folder / "conflicts.jsonl", dict(kind=claim["kind"], event_id=key, reason=reason,
               stored_digest=stored, incoming_digest=claim["payload_digest"], done_present=done.exists()))
        raise ValueError(f"Feedback conflict for event {key} ({reason})")

    def marker(path):
        try:
            value = json.loads(path.read_bytes())
        except (OSError, ValueError) as exc:
            # A concurrent writer or interrupted write may leave a partial marker.
            raise RuntimeError("Unconfirmed feedback, reconcile event " + key) from exc
        if not isinstance(value, dict):
            conflict("invalid marker")
        return value

    stored = marker(folder / key)
    original = stored.get("payload_digest")
    # Pre-upgrade claims stored only the identity and kind. Reconstruct the event ID.
    derived = digest([stored.get("kind"), stored.get("identity")])
    if derived != key or stored.get("event_id", derived) != key:
        conflict("claim identity", original)
    if original != claim["payload_digest"]:
        conflict("payload changed", original)
    if not done.exists():
        raise RuntimeError("Unconfirmed feedback, reconcile event " + key)
    confirmed = marker(done)
    if confirmed.get("event_id") != key:
        conflict("confirmation identity", original)
    legacy = "event_id" not in stored and "payload_digest" not in confirmed
    if not legacy and confirmed.get("payload_digest") != original:
        conflict("confirmation digest", confirmed.get("payload_digest"))


def feedback(group, directory, kind, identity, payload):
    """Claim BEFORE sending. A crash leaves a visible uncertain event, never an automatic resend."""
    if group.config.get("feedback", "frozen") not in (kind, "both"):
        return
    method = f"on_{kind}_complete"
    client = group.router
    if not isinstance(client, HTTPRouter) and not hasattr(client, method):
        return
    key = digest([kind, identity])
    folder = directory / "feedback"
    folder.mkdir(exist_ok=True)
    claim = dict(event_id=key, identity=identity, kind=kind, payload_digest=digest(payload))
    done = folder / (key + ".done")
    if done.exists():
        return check_feedback_claim(folder, claim)
    try:
        with (folder / key).open("xb") as stream:
            stream.write(encoded(claim))
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError:
        return check_feedback_claim(folder, claim)
    if isinstance(client, HTTPRouter):
        client.post(method, dict(payload, event_id=key), key)
    else:
        args = detached(payload)
        if kind == "request":
            args["state"] = RouterState(**args["state"])
            args["decision"] = RouterDecision(**args["decision"])
        getattr(client, method)(**args)
    write(done, dict(event_id=key, payload_digest=claim["payload_digest"]))


def episode_feedback(group, directory, instance_id, trajectory, verdict, total_cost, total_tokens):
    if type(verdict.get("resolved")) is not bool or verdict.get("issue") != instance_id or (
            verdict.get("arm") != group.config["group"] or verdict.get("outcome") not in ("passed", "failed")
            or not verdict.get("grade_id") or trajectory["group"] != group.config["group"]
            or verdict["resolved"] != (verdict["outcome"] == "passed")):
        raise ValueError("No final SWE-bench verdict for this task/group")
    identity = [trajectory[k] for k in ("experiment_id", "group", "session_id")] + [instance_id]
    feedback(group, directory, "episode", identity,
             dict(instance_id=instance_id, trajectory=trajectory, resolved=verdict["resolved"],
                  total_cost=total_cost, total_tokens=total_tokens))


class Session:
    def __init__(self, group, directory, experiment_id, session_id, instance_id, problem, limits):
        self.group, self.selection = group, group.session()
        self.directory = Path(directory)
        self.ids = dict(experiment_id=experiment_id, group=group.config["group"], session_id=session_id,
                        instance_id=instance_id)
        self.problem, self.limits = problem, limits
        self.start = monotonic()
        self.history = History()
        self.efforts = []
        self.previous = self.usage = self.pending = None
        self.cache = dict(read_tokens=0, write_tokens=0, last_read=None, last_write=None)
        self.cost_nano = self.tokens = 0
        self.calls = 0
        self.rows = []
        (self.directory / "inputs").mkdir()

    def remaining(self):
        return dict(remaining_budget=max(0, self.limits["cost_limit"] - self.cost_nano / 1e9),
                    remaining_steps=max(0, self.limits["step_limit"] - self.calls),
                    remaining_seconds=max(0, self.limits["wall_time_limit_seconds"] - (monotonic() - self.start)))

    def begin(self, attempt, messages, progress):
        key = attempt["calibration_id"]
        if self.pending is not None or attempt["session"] != self.ids["session_id"]:
            raise ValueError("Outstanding request or mismatched session")
        limits = self.remaining()
        if min(limits.values()) <= 0:
            raise RuntimeError("Episode limit reached")
        previous = progress or {}
        prior_calls = next((m["tool_calls"] for m in reversed(messages) if m.get("tool_calls")), [])
        pairs = self.history.recent if previous.get("kind") != "format_error" else []
        state = RouterState(**self.ids, **limits, problem_statement=self.problem, request_id=key,
                            step=attempt["step"], attempt=attempt["attempt"], messages=detached(messages),
                            recent_tool_calls=detached(prior_calls if pairs else []),
                            recent_tool_results=detached(pairs), modified_files=previous.get("paths", []),
                            error_history=detached(self.history.errors),
                            test_results=self.history.results(previous.get("version")),
                            progress=detached(progress), previous_effort=self.previous,
                            previous_usage=detached(self.usage), cache_statistics=detached(self.cache),
                            effort_history=detached(self.efforts))
        payload = asdict(state)
        write(self.directory / "inputs" / (key + ".json"), payload)
        base = dict(request_id=key, step=state.step, attempt=state.attempt, input_hash=digest(payload), **self.ids)
        try:
            choice = self.selection.select(state)
        except Exception as exc:
            append(self.directory / "decisions.jsonl", dict(base, router_error=type(exc).__name__))
            raise
        record = dict(base, **choice)
        append(self.directory / "decisions.jsonl", record)
        self.pending = (state, record)
        self.calls += 1
        return choice

    def complete(self, attempt, receipt, response):
        if self.pending is None:
            raise ValueError("No pending request or duplicate completion")
        state, decision = self.pending
        key = state.request_id
        if (attempt["calibration_id"] != key or receipt["calibration_id"] != key
                or receipt["session_id"] != state.session_id or receipt["step_index"] != state.step
                or receipt["attempt_index"] != state.attempt):
            raise ValueError("Mismatched receipt")
        self.pending = None
        status = receipt["status"]
        gateway, wire = receipt.get("profile"), receipt.get("wire_effort")
        usage = {k: receipt.get(k) for k in ("prompt_tokens", "completion_tokens", "reasoning_tokens",
                                            "cached_tokens", "cache_write_tokens", "cache_write_12h_tokens",
                                            "uncached_tokens")}
        price = receipt.get("estimated_cost_usd")
        after = dict(read=usage["cached_tokens"], write=usage["cache_write_tokens"])
        before = dict(read=self.cache["last_read"], write=self.cache["last_write"])
        changed = self.previous is not None and gateway is not None and gateway != self.previous
        event = dict(decision, recommended_effort=(decision["decision"] or {}).get("effort",
                         receipt.get("recommended_profile")), gateway_effort=gateway, upstream_effort=wire,
                     previous_effort=self.previous, switch_requested=changed,
                     switched=changed and status == "completed", cache_before=before, cache_after=after,
                     gateway_reason=receipt.get("reason"), status=status, receipt=receipt, usage=usage, cost=price,
                     outcome=attempt["outcome"], finish=attempt.get("finish"),
                     error_class=attempt.get("error_class"), response=response)
        append(self.directory / "requests.jsonl", event)
        self.rows.append(event)
        if price is not None:
            self.cost_nano += round(price * 1e9)
            self.tokens += usage["prompt_tokens"] + usage["completion_tokens"]
            self.usage = usage
            self.cache["read_tokens"] += after["read"] or 0
            self.cache["write_tokens"] += after["write"] or 0
            self.cache.update(last_read=after["read"], last_write=after["write"])
        if status not in ("completed", "incomplete"):
            if status != "failed" or attempt["outcome"] != "error":
                raise RuntimeError("Unconfirmed execution, inspect the gateway ledger")
            return
        if (not wire or wire != gateway or receipt.get("wire_model") != "gpt-6-luna"
                or receipt["prompt_cache_key"] != state.session_id
                or (decision["forced"] and wire != decision["forced"])
                or receipt.get("progress_status") != ("initial" if not self.efforts else "accepted")
                or (self.efforts and receipt.get("progress_from") != self.efforts[-1]["request_id"])):
            raise ValueError("Gateway selection, cache key or progress mismatch")
        if price is None or round(attempt["estimate"] * 1e9) != round(price * 1e9):
            raise ValueError("Worker and gateway price mismatch")
        self.efforts.append(dict(request_id=key, step=state.step, attempt=state.attempt,
                                 effort=wire, status=status, committed=status == "completed"))
        if status == "completed":
            self.previous = wire
        if decision["decision"]:
            feedback(self.group, self.directory, "request", [state.experiment_id, state.group, state.session_id, key],
                     dict(state=asdict(state), decision=decision["decision"],
                          response=dict(model_response=response, gateway=receipt), usage=usage, cost=price))
