"""SWE worker only. All mini and Step04 imports must resolve inside the private deployment."""
from contextlib import contextmanager
import json
import time

import httpx
from minisweagent.exceptions import Submitted
from native.executor import (DefaultAgent, RecordingEnvironment, RoutedModel, TEMPLATE, agent, official,
                             settings, session_for, worker_profile)
from holdout.worker import check_workspace
from live.design import GROUP
from live.experiment import require
from scripts.progress_tracker import ProgressTracker

from .api import digest, request_headers
from .observe import analyze
from .session import Session, append, write


def capture(env, actual):
    """Run an isolated reader over stdin. No env settings, installs or generated testbed files."""
    source = (agent.ROOT / "scripts/workspace_evidence.py").read_text(encoding="utf8")
    source = source.split('if __name__ == "__main__":')[0] + "\nprint(json.dumps(snapshot(sys.argv[1])))\n"

    def read():
        return json.loads(agent.docker(env, actual["python"], "-I", "-B", "-", actual["cwd"],
                                       stdin=source).stdout)
    return read


class Recorder:
    def __init__(self, session, environment, reader):
        self.session, self.reader = session, reader
        self.last = None
        self.last_test = None
        initial = self.snapshot()
        self.tracker = ProgressTracker(session.ids["session_id"], environment, initial)
        write(session.directory / "initial_workspace.json", {"workspace": initial})

    def snapshot(self):
        try:
            return self.reader()
        except Exception as exc:
            append(self.session.directory / "observer_errors.jsonl", {"error": type(exc).__name__})
            return {}

    def record(self, row, action=None):
        started = time.monotonic()
        workspace = self.snapshot() if action else None
        calls = action["calls"] if action else []
        if action:
            action["workspace"] = workspace
            # No injected pytest sessions. Keep raw parser evidence separate.
            action["pytest_requested"] = False
        budget = self.session.remaining()
        # Format errors are recorded in MeasuredModel.finally, before receipt settlement.
        if not action and row.get("estimate") is not None:
            budget["remaining_budget"] = max(0, budget["remaining_budget"] - row["estimate"])
        prior_idle = self.tracker._idle
        p = self.tracker.observe(row, action=action, workspace=workspace, sessions=[],
                                 budget=dict(requests=budget["remaining_steps"], seconds=budget["remaining_seconds"],
                                             estimated_usd=budget["remaining_budget"]))
        if not action:
            p["paths"] = self.last["paths"] if self.last else []
            self.session.history.errors.append(dict(step=row["step"], attempt=row["attempt"],
                error=row["outcome"], error_class=row.get("error_class"), request_id=row["calibration_id"]))
        history = self.session.history
        observed = history.add(row["step"], calls, p, requested=action.get("requested") if action else None)
        if calls:
            # RecordingEnvironment.flush copies the final call before it invokes the recorder.
            action["evidence"] = calls[-1]["evidence"]
            if "error" in calls[-1]:
                action["error"] = calls[-1]["error"]
        prior = self.last_test
        if action:
            self.last_test = None
        if observed and p["kind"] not in ("submitted", "empty_submission", "environment_error", "tool_error"):
            test = observed[0]
            if test["verified"]:
                self.last_test = (test["version"], test["command_sha256"], test["status"], test["result_digest"])
                repeated = prior == self.last_test
                # The pinned tracker cannot see passive summaries. Keep its next counter in sync.
                self.tracker._idle = prior_idle + 1 if repeated else 0
                kind = "tests_passed" if test["status"] == "passed" else (
                    "repeated_failure" if repeated else "test_failure")
                p.update(kind=kind, phase="verification", progress="unchanged" if repeated else "observed",
                         steps_without_progress=self.tracker._idle, checks=[{"new_failures": None, "fixed": None}])
            elif not p["changed"]:
                p.update(kind="unverified_tests", phase="verification")
        active = [t for t in history.latest.values() if t["verified"]]
        if active:
            status = "partial" if len(active) < len(history.latest) else "passed"
            if any(t["status"] == "failed" for t in active):
                status = "failed"
            p.update(tests=status, tested_version=p["version"], covered=len(active))
        p["capture_ms"] = 1000 * (time.monotonic() - started)
        self.last = p
        append(self.session.directory / "progress.jsonl", p)


class PassiveEnvironment(RecordingEnvironment):
    """Use native tool batching and submission handling, without ROUTER_* or pytest injection."""
    def execute(self, action):
        row = self.model.current
        command = action["command"]
        index = len(self.events)
        item = dict(command=command, command_sha256=agent.digest(command), submitted=False,
                    tool_call_id=self.model.call_ids[index], index=index)
        start = time.monotonic()
        terminal = True
        try:
            result = self.env.execute(action)
            terminal = False
            output, code = result["output"], result["returncode"]
            item.update(output=output, returncode=code, exit_code=code,
                        observation_sha256=agent.fingerprint(output) if output.strip() else None,
                        exception=bool(result.get("exception_info")))
            try:
                item.update(analyze(command, output, code, result.get("exception_info")))
            except Exception as exc:
                item.update(error="observer_error", observer_error=type(exc).__name__)
            kind = item["error"]
            if kind in ("tool_missing", "dependency_missing", "permission", "observer_error"):
                item["issue"] = "environment_error"
            elif kind in ("timeout", "tool_error"):
                item["issue"] = "tool_error"
            elif kind and (code or kind != "suspected_test_failure"):
                item["issue"] = "search_empty" if kind == "empty_search" else "command_error"
            return result
        except Submitted as exc:
            patch = exc.messages[-1]["extra"]["submission"]
            item.update(returncode=0, exit_code=0, submitted=True, empty=not patch.strip(),
                        patch_sha256=agent.digest(patch))
            raise
        except Exception as exc:
            item.update(issue="tool_error", error="tool_error", exception=type(exc).__name__)
            raise
        finally:
            item["action_ms"] = round(1000 * (time.monotonic() - start), 4)
            if not terminal and index + 1 < self.model.batch_size:
                # The final boundary is read by Recorder.record. Never execute skipped tools after submission.
                recorder = self.model.recorder
                item["boundary_version"] = recorder.tracker._version(recorder.snapshot())
            self.events.append(item)
            if terminal or len(self.events) == self.model.batch_size:
                self.flush(row)


def get_receipt(port, session, key):
    # A small read can race the native gateway's post-delivery commit. Never resend the POST.
    with httpx.Client(timeout=5, trust_env=False) as client:
        for _ in range(25):
            r = client.get(f"http://127.0.0.1:{port}/step06/receipt/{session}/{key}")
            if r.status_code == 404:
                time.sleep(.02)
                continue
            r.raise_for_status()
            return r.json()
    raise RuntimeError("Missing receipt, reconcile the gateway ledger before continuing")


class ExternalModel(RoutedModel):
    def _query(self, messages, **kwargs):
        if self.dispatched:
            raise RuntimeError("Unexpected implicit transport retry")
        choice = self.run_state.begin(self.current, self.history_snapshot, self.recorder.last)
        kwargs["extra_headers"] = request_headers(choice, self.run_state.group.config, kwargs["extra_headers"])
        self.dispatched = True
        self.response = super()._query(messages, **kwargs)
        return self.response

    def query(self, messages, **kwargs):
        # The native preparation only receives the original official messages.
        self.history_snapshot = json.loads(json.dumps(messages, ensure_ascii=True))
        self.response, self.dispatched = None, False
        try:
            result = super().query(messages, **kwargs)
            self.call_ids = [tc["id"] for tc in result.get("tool_calls") or []]
            return result
        finally:
            if self.dispatched:
                try:
                    receipt = self.lookup(self.session, self.current["calibration_id"])
                    raw = self.response.model_dump(mode="json") if self.response is not None else None
                    self.run_state.complete(self.current, receipt, raw)
                except Exception as exc:
                    append(self.directory / "exceptions.jsonl", dict(request_id=self.current["calibration_id"],
                                                                   error=type(exc).__name__))
                    raise


@contextmanager
def sandbox(instance, pin):
    config = official()
    config["environment"]["run_args"] = ["--rm", "--network=none", "--pull=never"]
    env = agent.get_sb_environment(config, instance)
    try:
        actual = check_workspace(agent, env, instance)
        require(actual["image"] == pin["image"] and actual["base_commit"] == pin["base_commit"], "Image drift")
        if "environment" in pin:
            require(actual == pin["environment"], "Environment drift")
        yield env, actual
    finally:
        env.cleanup()


def episode(home, plan, instance, pin, group, port, *, workspace=sandbox, lookup=None, reader=capture):
    iid, arm = pin["issue"], group.config["group"]
    directory = home / "runs" / arm / iid
    directory.mkdir(parents=True, exist_ok=False)
    session = session_for(dict(plan, run_id=home.name + "-" + arm), GROUP, iid)
    state = Session(group, directory, home.name, session, iid, instance["problem_statement"], plan["limits"])
    model_cfg = official()["model"]
    model_cfg["model_name"] = GROUP
    model_cfg["model_kwargs"].update(api_base=f"http://127.0.0.1:{port}/v1", api_key="router-local",
                                     custom_llm_provider="openai", max_completion_tokens=plan["output_limit"],
                                     timeout=150, num_retries=0)
    model = ExternalModel(profile=worker_profile(plan, GROUP), output_dir=directory, protocol="native",
                          session=session, targets_declared=False, **model_cfg)
    model.lookup = lookup or (lambda sid, key: get_receipt(port, sid, key))
    model.run_state = state
    cfg = settings(plan, "P2")
    start = time.monotonic()
    with workspace(instance, pin) as (env, actual):
        write(directory / "environment.json", actual)
        model.recorder = Recorder(state, actual, reader(env, actual))
        runner = DefaultAgent(model, PassiveEnvironment(env, model),
                              output_path=directory / (iid + ".traj.json"), **cfg)
        write(directory / "options.json", dict(session=session, source=TEMPLATE, config=cfg,
                                              group_config_hash=digest(group.config),
                                              problem=agent.digest(instance["problem_statement"])))
        info = runner.run(instance["problem_statement"])
        require(state.calls == runner.n_calls == len(state.rows) and
                state.cost_nano == round(runner.cost * 1e9), "Meter mismatch")
        patch = info.get("submission") or ""
        write(directory / "agent_tests.json", state.history.tests)
        write(directory / "prediction.json", dict(instance_id=iid, model_name_or_path=arm, model_patch=patch))
        result = dict(status=info["exit_status"], session=session, model_calls=runner.n_calls,
                      cost=runner.cost, total_tokens=state.tokens, duration_s=round(time.monotonic()-start, 3),
                      patch_sha256=agent.digest(patch), patch_bytes=len(patch.encode()))
        write(directory / "result.json", result)
        return result
