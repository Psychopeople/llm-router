"""Keep mini's native execution, parsing and observation path. Collect one progress delta per response."""
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import time

from minisweagent.config import builtin_config_dir
from minisweagent.agents.default import DefaultAgent
from minisweagent.exceptions import Submitted
from minisweagent.models.litellm_model import LitellmModel
from scripts import calibration_agent as agent
from scripts.effort_plan import session_for, worker_profile
from live.design import GROUP
from live.experiment import require, save

TEMPLATE = "9a9c86ac10428b86b932c972b15fefc2f7b6e92230bac5ebdc47e83232a8315e"
GUIDES = {"P2": None, "P3": "devskills.txt", "P4": "openai.txt"}


def official():
    source = builtin_config_dir / "benchmarks/swebench.yaml"
    require(sha256(source.read_bytes()).hexdigest() == TEMPLATE, "Unexpected mini template")
    return agent.get_config_from_spec("swebench.yaml")


def settings(plan, arm):
    cfg = official()["agent"]
    if guide := GUIDES[arm]:
        text = (Path("live/prompts") / guide).read_text(encoding="utf8").strip()
        cfg["system_template"] += "\n" + text + "\n"
    for key in ("step_limit", "cost_limit", "wall_time_limit_seconds"):
        cfg[key] = plan["limits"][key]
    # Leave max_consecutive_format_errors and both templates at official defaults.
    return cfg


class RoutedModel(agent.MeasuredModel, LitellmModel):
    """Use the existing query headers and price ledger, with the upstream parser."""
    def _parse_actions(self, response):
        actions = LitellmModel._parse_actions(self, response)
        self.batch_size = len(actions)
        return actions


def model_for(plan, directory, port):
    cfg = official()["model"]
    cfg["model_name"] = GROUP
    cfg["model_kwargs"].update(api_base=f"http://127.0.0.1:{port}/v1", api_key="router-local",
                               custom_llm_provider="openai", max_completion_tokens=plan["output_limit"],
                               timeout=150, num_retries=0)
    return RoutedModel(profile=worker_profile(plan, GROUP), output_dir=directory, protocol="native",
                       session=session_for(plan, GROUP, directory.name), targets_declared=False, **cfg)


class RecordingEnvironment:
    """Delegate each action to Docker. A submission may end a batch before its last call."""
    def __init__(self, env, model):
        self.env, self.model = env, model
        self.events = []

    def __getattr__(self, name):
        return getattr(self.env, name)

    def execute(self, action):
        row = self.model.current
        self.env.config.env.update(ROUTER_STEP=str(row["step"]), ROUTER_ATTEMPT=str(row["attempt"]),
                                   ROUTER_ATTEMPT_ID=row["calibration_id"])
        event = dict(command_sha256=agent.digest(action["command"]), submitted=False)
        start = time.monotonic()
        terminal = True
        try:
            result = self.env.execute(action)
            event.update(exit_code=result["returncode"], exception=bool(result.get("exception_info")))
            event.update(agent.observation_facts(action["command"], {**result, "raw_output": result["output"]}))
            terminal = False
            return result
        except Submitted as exc:
            patch = exc.messages[-1]["extra"]["submission"]
            event.update(exit_code=0, submitted=True, empty=not patch.strip(), patch_sha256=agent.digest(patch))
            raise
        except Exception:
            event.update(issue="tool_error", exception=True)
            raise
        finally:
            event["action_ms"] = round(1000 * (time.monotonic() - start), 4)
            self.events.append(event)
            if terminal or len(self.events) == self.model.batch_size:
                self.flush(row)

    def flush(self, row):
        items, self.events = self.events, []
        # Preserve all exit codes. A successful last command must not hide an earlier failure.
        issues = [x.get("issue") for x in items]
        problem = next((v for v in ("tool_error", "environment_error", "command_error", "search_empty")
                        if v in issues), None)
        batch = dict(items[-1], calibration_id=row["calibration_id"], calls=items,
                     requested=self.model.batch_size, issue=problem,
                     exit_code=next((x["exit_code"] for x in items if x.get("exit_code")), items[-1].get("exit_code")),
                     pytest_requested=any(x.get("pytest_requested") for x in items))
        if len(items) > 1:
            batch["observation_sha256"] = agent.fingerprint([x.get("observation_sha256") for x in items])
        self.model.recorder.record(row, batch)
        agent.append(self.model.directory / "actions.jsonl", batch)


@contextmanager
def workspace(instance, pin):
    from holdout.worker import check_workspace
    cfg = official()
    cfg["environment"]["run_args"] = ["--rm", "--network=none", "--pull=never"]
    env = agent.get_sb_environment(cfg, instance)
    try:
        agent.install_probe(env)
        actual = check_workspace(agent, env, instance)
        require(actual == pin["environment"], "Different environment from the pilot")
        yield env, actual
    finally:
        env.cleanup()


def episode(home, plan, instance, pin, arm, port):
    iid = pin["issue"]
    directory = home / "runs" / arm / iid
    directory.mkdir(parents=True, exist_ok=False)
    plan = dict(plan, run_id=home.name + "-" + arm)
    model = model_for(plan, directory, port)
    cfg = settings(plan, arm)
    print("BEGIN", arm, iid, flush=True)
    start = time.monotonic()
    with workspace(instance, pin) as (env, actual):
        save(directory / "environment.json", actual)
        model.recorder = agent.observe_workspace(env, actual, model, plan)
        runner = DefaultAgent(model, RecordingEnvironment(env, model),
                              output_path=directory / (iid + ".traj.json"), **cfg)
        save(directory / "options.json", dict(session=model.session, source=TEMPLATE,
                                              config=cfg, problem=agent.digest(instance["problem_statement"])))
        info = runner.run(instance["problem_statement"])
        save(directory / "agent_tests.json", model.recorder.tests)
        patch = info.get("submission") or ""
        save(directory / "prediction.json", dict(instance_id=iid, model_name_or_path=arm, model_patch=patch))
        result = dict(status=info["exit_status"], session=model.session, model_calls=runner.n_calls,
                      cost=runner.cost, duration_s=round(time.monotonic()-start, 3),
                      patch_sha256=agent.digest(patch), patch_bytes=len(patch.encode()))
        save(directory / "result.json", result)
        print("END", arm, iid, result["status"], runner.n_calls, runner.cost, flush=True)
        return result
