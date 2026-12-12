"""SWE-venv worker. Run via scripts.run_calibration, never pass upstream credentials here."""

import argparse
from contextlib import contextmanager
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time
from uuid import uuid4

from datasets import load_dataset
from minisweagent.agents.default import DefaultAgent
from minisweagent.config import get_config_from_spec
from minisweagent.exceptions import FormatError, Submitted
from minisweagent.models.litellm_model import LitellmModel
from minisweagent.models.litellm_textbased_model import LitellmTextbasedModel
from minisweagent.run.benchmarks.swebench import get_sb_environment, get_swebench_docker_image_name
from minisweagent.utils.serialize import recursive_merge

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.progress import ProgressDelta
from app.telemetry import AuditRecord
from scripts.effort_plan import ABLATIONS, arm_for, session_for, worker_profile
from scripts.progress_recorder import ProgressRecorder, append
from scripts.progress_tracker import observation_facts
from scripts.run_swebench_suite import DATASETS, EVAL_DATASETS, write_json
from scripts.workspace_evidence import fingerprint


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class MeasuredModel:
    """Keep mini's protocol-specific parser and charge even the generations it rejects."""

    def __init__(self, *, profile, output_dir, protocol, session, **kwargs):
        super().__init__(**kwargs)
        self.profile = profile
        self.directory = output_dir
        self.protocol = protocol
        self.session = session
        self.step, self.attempt = 1, 0
        self.current = {}
        self.recorder = None

    def _calculate_cost(self, response):
        audit = AuditRecord()
        usage = response.usage.model_dump() if response.usage else {}
        audit.capture_usage(usage, self.profile)
        self.current.update(model=response.model, finish=response.choices[0].finish_reason,
                            estimate=audit.estimated_cost_usd, usage=usage)
        # Do not substitute zero for an unpriced call. Stop at the first missing measurement.
        if audit.estimated_cost_usd is None:
            raise ValueError("Unpriced response: check the raw usage before continuing")
        return {"cost": audit.estimated_cost_usd}

    def _parse_actions(self, response):
        actions = super()._parse_actions(response)
        msg = response.choices[0].message
        if self.protocol == "native":
            calls = msg.tool_calls or []
            valid = (len(calls) == 1 and calls[0].type == "function"
                     and isinstance(calls[0].id, str) and calls[0].id.strip()
                     and set(json.loads(calls[0].function.arguments)) == {"command"})
        else:
            valid = not msg.tool_calls
        if (not valid or len(actions) != 1 or not isinstance(actions[0]["command"], str)
                or not actions[0]["command"].strip() or "\x00" in actions[0]["command"]
                or response.choices[0].finish_reason in ("length", "content_filter")):
            raise FormatError({"role": "user", "content": "Rejected. Submit one complete, nonempty bash action.",
                               "extra": {"interrupt_type": "FormatError", "n_actions": len(actions)}})
        return actions

    def query(self, messages, **kwargs):
        self.attempt += 1
        key = uuid4().hex
        row = self.current = {"calibration_id": key, "step": self.step, "attempt": self.attempt,
                              "session": self.session, "outcome": "error"}
        headers = {"X-Session-Id": self.session, "X-Agent-Step": str(self.step),
                   "X-Agent-Attempt": str(self.attempt),
                   "X-Router-Calibration-Id": key, "X-Router-Ablation": ",".join(ABLATIONS)}
        if self.recorder is not None and self.recorder.last is not None:
            try:
                delta = ProgressDelta.for_request(self.recorder.last, key)
                headers["X-Router-Progress"] = delta.model_dump_json()
            except (KeyError, TypeError, ValueError):
                # An unusable observation is a trace gap, not a reason to retry a model action.
                row["progress_unavailable"] = True
        started = time.monotonic()
        try:
            result = super().query(messages, extra_headers=headers, **kwargs)
            result["extra"]["calibration_id"] = key
            row["outcome"] = "action"
            self.step += 1
            self.attempt = 0
            return result
        except FormatError as exc:
            info = exc.messages[0]["extra"]
            info["calibration_id"] = key
            message = info["response"]["choices"][0]["message"]
            count = len(message.get("tool_calls") or []) if self.protocol == "native" else info.get("n_actions")
            row.update(outcome="format_error", actions_found=count)
            raise
        except Exception as exc:
            row.update(error_class=type(exc).__name__, http_status=getattr(exc, "status_code", None))
            raise
        finally:
            row["elapsed_s"] = round(time.monotonic() - started, 4)
            append(self.directory / "attempts.jsonl", row)
            if self.recorder is not None and row["outcome"] != "action":
                self.recorder.record(row)
            print(self.protocol, self.directory.name, row["step"], row["attempt"], row["outcome"],
                  row.get("http_status", ""), row.get("estimate", "?"), flush=True)


class TextModel(MeasuredModel, LitellmTextbasedModel):
    pass


class ToolModel(MeasuredModel, LitellmModel):
    pass


class MeasuredAgent(DefaultAgent):
    def execute_actions(self, message):
        action, = message["extra"]["actions"]
        row = self.model.current
        self.env.config.env["ROUTER_STEP"] = str(row["step"])
        recorder = self.model.recorder
        if recorder is not None:
            self.env.config.env.update(ROUTER_ATTEMPT_ID=row["calibration_id"], ROUTER_ATTEMPT=str(row["attempt"]))
        event = {"calibration_id": row["calibration_id"], "command_sha256": digest(action["command"])}
        started = time.monotonic()
        try:
            observations = super().execute_actions(message)
            observation, = observations
            if self.model.protocol == "native" and (
                    observation["role"] != "tool" or observation["tool_call_id"] != action["tool_call_id"]):
                raise ValueError("Unpaired tool response")
            result = observation["extra"]
            event.update(exit_code=result["returncode"], exception=bool(result.get("exception_info")),
                         returned_as=observation["role"], submitted=False)
            if recorder is not None:
                event.update(observation_facts(action["command"], result))
            return observations
        except Submitted as exc:
            patch = exc.messages[-1]["extra"]["submission"]
            event.update(exit_code=0, submitted=True, empty=not patch.strip(), patch_sha256=digest(patch))
            raise
        except Exception:
            event.update(exception=True, submitted=False, issue="tool_error")
            raise
        finally:
            event["action_ms"] = round((time.monotonic() - started) * 1000, 4)
            if recorder is not None:
                recorder.record(row, event)
            append(self.model.directory / "actions.jsonl", event)


def docker(env, *args, stdin=None, check=True):
    return subprocess.run(["docker", "exec", "-i", env.container_id, *args], text=True, input=stdin,
                          capture_output=True, check=check, timeout=45)


def install_probe(env):
    where = "/tmp/router-probe-" + uuid4().hex
    docker(env, "mkdir", "-m", "700", where)
    plugin = (ROOT / "scripts/calibration_probe.py").read_text(encoding="utf-8")
    docker(env, "sh", "-c", 'cat > "$1/probe.py" && touch "$1/events"', "sh", where, stdin=plugin)
    env.config.env.update(PYTHONPATH=where, PYTEST_PLUGINS="probe", ROUTER_TEST_LOG=where + "/events")


def test_sessions(env):
    return [json.loads(line) for line in docker(env, "cat", env.config.env["ROUTER_TEST_LOG"]).stdout.splitlines()]


def observe_workspace(env, actual, model, plan):
    """Read snapshots with a separate process. Its stdout never enters the tool observation."""
    log = env.config.env["ROUTER_TEST_LOG"]
    helper = log.rsplit("/", 1)[0] + "/workspace_evidence.py"
    source = (ROOT / "scripts/workspace_evidence.py").read_text(encoding="utf-8")
    docker(env, "sh", "-c", 'cat > "$1"', "sh", helper, stdin=source)
    env.config.env.update(ROUTER_SESSION=model.session, ROUTER_ENVIRONMENT_ID=fingerprint(actual),
                          ROUTER_REPO=actual["cwd"])

    def capture(cursor):
        result = docker(env, actual["python"], "-I", helper, actual["cwd"], log, str(cursor))
        return json.loads(result.stdout)

    targets = plan.get("public_targets", {}).get(model.directory.name, ())
    options = plan.get("progress_policy", {})
    if options.get("active") or options.get("shadow"):
        # Identical probe settings for every arm, including the fixed controls.
        hook = (ROOT / "scripts/repair_probe.py").read_text(encoding="utf-8")
        docker(env, "sh", "-c", 'cat > "$1"', "sh", log.rsplit("/", 1)[0] + "/repair_probe.py", stdin=hook)
        env.config.env.update(ROUTER_REPAIR_TARGETS=",".join(fingerprint(n)[:32] for n in targets),
                              ROUTER_PROBE_CONFLICTS="1" if options.get("conflicts") else "0")
    return ProgressRecorder(model.directory, model.session, actual, plan["limits"], targets, capture)


def check_environment(env, instance):
    command = """python - <<'PY'
import json,os,sys,shutil,pytest
info = dict(cwd=os.getcwd(),python=sys.executable,pytest_path=shutil.which("pytest"),pytest=pytest.__version__)
if CHECK_ASTROPY:
    import numpy,astropy
    info.update(numpy=numpy.__version__,astropy=astropy.__version__)
print(json.dumps(info))
PY"""
    command = command.replace("CHECK_ASTROPY", str(instance["instance_id"].startswith("astropy__")))
    result = env.execute({"command": command})
    if result["returncode"] != 0:
        raise RuntimeError("testbed Python dependency check failed")
    info = json.loads(result["output"].strip().splitlines()[-1])
    commit = instance["base_commit"]
    head = docker(env, "git", "rev-parse", "HEAD").stdout.strip()
    if head != commit and docker(env, "git", "rev-parse", "HEAD^").stdout.strip() != commit:
        raise RuntimeError("Docker checkout does not match the selected base commit")
    if (info["cwd"] != "/testbed" or info["python"] != "/opt/miniconda3/envs/testbed/bin/python"
            or info["pytest_path"] != "/opt/miniconda3/envs/testbed/bin/pytest"
            or docker(env, "git", "status", "--porcelain").stdout.strip()):
        raise RuntimeError("Unexpected interpreter, directory or non-clean checkout")
    image = subprocess.check_output(["docker", "inspect", "--format", "{{.Image}}", env.container_id],
                                    text=True, timeout=15).strip()
    return {**info, "head": head, "base_commit": commit, "image": image}


@contextmanager
def workspace(instance, expected):
    config = recursive_merge(get_config_from_spec("swebench_backticks.yaml"),
                             get_config_from_spec(ROOT / "config/miniswe_swebench.yaml"))
    config["environment"]["run_args"] = ["--rm", "--network=none", "--pull=never"]
    env = get_sb_environment(config, instance)
    try:
        install_probe(env)
        actual = check_environment(env, instance)
        if expected and actual != expected:
            raise RuntimeError("Environment changed between runs")
        yield env, actual
    finally:
        subprocess.run(["docker", "stop", "-t", "2", env.container_id], check=True,
                       stdout=subprocess.DEVNULL, timeout=45)
        env.container_id = None


def visible_check(instance, test, directory, expected, patch=None):
    # Never feed these checks, targets or results back into the model.
    with workspace(instance, expected) as (env, actual):
        record = {"environment": actual, "target": test}
        if patch is not None:
            apply = docker(env, "git", "apply", "-", stdin=patch, check=False)
            record.update(applied=apply.returncode == 0, patch_sha256=digest(patch))
            if apply.returncode:
                write_json(directory / "visible.json", record)
                return actual
        env.config.env["ROUTER_STEP"] = "baseline" if patch is None else "submitted"
        out = env.execute({"command": "python -m pytest -q " + shlex.quote(test)}, timeout=180)
        (directory / "visible.log").write_text(out["output"], encoding="utf-8")
        sessions = test_sessions(env)
        record.update(exit_code=out["returncode"], sessions=sessions)
        write_json(directory / "visible.json", record)
        if patch is None and (len(sessions) != 1 or sessions[0]["executed"] <= 0
                              or out["returncode"] not in (0, 1) or sessions[0]["exit_code"] != out["returncode"]):
            raise RuntimeError("No trustworthy baseline test execution")
        return actual

def make_model(plan, directory, group, port):
    arm = arm_for(plan, group)
    protocol = arm["protocol"]
    cfg = get_config_from_spec(ROOT / "config/miniswe_swebench.yaml")["model"]
    kwargs = dict(cfg["model_kwargs"], api_base=f"http://127.0.0.1:{port}/v1",
                  num_retries=0, timeout=150, max_completion_tokens=plan["output_limit"])
    if protocol == "native":
        kwargs.update(parallel_tool_calls=False, tool_choice="required")
    profile = worker_profile(plan, group)
    cls = ToolModel if protocol == "native" else TextModel
    return cls(profile=profile, output_dir=directory, protocol=protocol,
               session=session_for(plan, group, directory.name),
               model_name=arm["model"], model_kwargs=kwargs,
               format_error_template="Invalid action. Submit one complete action.\n" + plan["action"][protocol],
               observation_template=get_config_from_spec("swebench_backticks.yaml")["model"]["observation_template"])


def episode(plan, root, port, group, instance, expected):
    iid = instance["instance_id"]
    directory = root / group / iid
    directory.mkdir(parents=True, exist_ok=False)
    model = make_model(plan, directory, group, port)
    path = directory / f"{iid}.traj.json"
    print("BEGIN", group, iid, flush=True)
    started = time.monotonic()
    with workspace(instance, expected) as (env, actual):
        write_json(directory / "environment.json", actual)
        if plan.get("mode") == "effort":
            model.recorder = observe_workspace(env, actual, model, plan)
        agent = MeasuredAgent(model, env, system_template=plan["system"] + plan["action"][model.protocol],
                              instance_template=plan["task"], output_path=path, **plan["limits"])
        try:
            info = agent.run(instance["problem_statement"])
        except Exception as exc:
            info = {"exit_status": type(exc).__name__, "submission": ""}
        finally:
            tests = model.recorder.tests if model.recorder is not None else test_sessions(env)
            write_json(directory / "agent_tests.json", tests)
        patch = info["submission"] or ""
        result = {"instance_id": iid, "model_name_or_path": group, "model_patch": patch}
        write_json(directory / "prediction.json", result)
        write_json(directory / "result.json", {"status": info["exit_status"], "session": model.session,
                   "model_calls": agent.n_calls, "cost": agent.cost, "duration_s": round(time.monotonic()-started, 3),
                   "patch_sha256": digest(patch), "patch_bytes": len(patch.encode())})
    print("END", group, iid, info["exit_status"], len(patch), flush=True)


def select(plan):
    selected = {}
    for dataset in (DATASETS["verified"], EVAL_DATASETS["verified"]):
        rows = load_dataset(dataset, split="test").select_columns(["instance_id", "problem_statement", "base_commit"])
        group = {r["instance_id"]: r for r in rows if r["instance_id"] in plan["cases"]}
        if set(group) != set(plan["cases"]) or selected and selected != group:
            raise ValueError("Inconsistent dataset IDs, statements or base revisions")
        selected = group
    return selected


def run(root, port, phase):
    plan = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    instances = select(plan)
    if phase == "prepare":
        write_json(root / "versions.json", {n: version(n) for n in ("mini-swe-agent", "swebench", "litellm", "datasets")})
        for iid, instance in instances.items():
            directory = root / "baseline" / iid
            directory.mkdir(parents=True, exist_ok=False)
            print("BASELINE", iid, get_swebench_docker_image_name(instance), flush=True)
            visible_check(instance, plan["cases"][iid], directory, None)
        return
    for group, iid in plan["order"]:
        baseline = json.loads((root / "baseline" / iid / "visible.json").read_text(encoding="utf-8"))
        directory = root / group / iid
        if phase == "generate":
            episode(plan, root, port, group, instances[iid], baseline["environment"])
        elif phase == "verify":
            patch = json.loads((directory / "prediction.json").read_text(encoding="utf-8"))["model_patch"]
            if patch.strip():
                print("VERIFY", group, iid, flush=True)
                visible_check(instances[iid], plan["cases"][iid], directory, baseline["environment"], patch)


if __name__ == "__main__":
    opts = argparse.ArgumentParser()
    opts.add_argument("root", type=Path)
    opts.add_argument("--phase", choices=("prepare", "generate", "verify"), required=True)
    opts.add_argument("--port", type=int, required=True)
    args = opts.parse_args()
    if os.environ.get("MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT") != "1":
        raise RuntimeError("Disable hidden retries to preserve per-attempt accounting")
    run(args.root.resolve(), args.port, args.phase)
