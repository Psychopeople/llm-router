"""Offline contract tests. Executed by the SWE venv before opening the gateway."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import litellm
import yaml
from minisweagent.environments.docker import DockerEnvironment
from minisweagent.exceptions import Submitted

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.calibration_agent import MeasuredAgent, make_model
from scripts.effort_plan import DEFAULT_STRATEGIES, PROGRESS, session_for
from scripts.progress_recorder import ProgressRecorder
from scripts.replay_progress import replay
from scripts.run_calibration import plan_for
from scripts.workspace_evidence import fingerprint


SUBMIT = "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT && cat patch.txt"
FENCE = "```mswea_bash_command\npwd\n```"


class Shell:
    def __init__(self):
        self.executed = []
        self.config = type("Config", (), {"env": {}})()

    def get_template_vars(self):
        return {}

    def serialize(self):
        return {}

    def execute(self, action):
        command = action["command"]
        self.executed.append(command)
        result = {"returncode": 0, "exception_info": "", "output": "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT\npatch"
                  if command == SUBMIT else "/testbed"}
        DockerEnvironment._check_finished(self, result)
        return result


def fake_response(content=None, calls=(), *, finish=None):
    msg = {"role": "assistant", "content": content}
    if calls:
        msg["tool_calls"] = [{"id": f"call_{i}", "type": "function", "function": {
            "name": "bash", "arguments": args}} for i, args in enumerate(calls)]
    return litellm.ModelResponse(
        model="gpt-6-luna", choices=[{"index": 0, "message": msg,
        "finish_reason": finish or ("tool_calls" if calls else "stop")}],
        usage={"prompt_tokens": 100, "completion_tokens": 20,
               "prompt_tokens_details": {"cached_tokens": 40, "cache_write_tokens": 50,
                                         "cache_write_tokens_details": {"ttl_30m_tokens": 50, "ttl_12h_tokens": 0}},
               "completion_tokens_details": {"reasoning_tokens": 15}})


def valid(protocol, command):
    if protocol == "native":
        return fake_response(calls=[json.dumps({"command": command})])
    return fake_response(FENCE.replace("pwd", command))


class PairedTest(unittest.TestCase):
    def test_bad_optional_progress_never_retries_or_prevents_a_request(self):
        plan, _ = plan_for("local", mode="effort")
        with tempfile.TemporaryDirectory() as tmp:
            model = make_model(plan, Path(tmp), "low", 12345)
            model.recorder = type("Observer", (), {"last": {"checks": []}})()
            with patch("litellm.completion", return_value=valid("native", "pwd")) as api:
                model.query([{"role": "user", "content": "test"}])
            self.assertEqual(api.call_count, 1)
            self.assertNotIn("X-Router-Progress", api.call_args.kwargs["extra_headers"])
            self.assertTrue(model.current["progress_unavailable"])

    def test_effort_progress_records_retries_without_executing_a_second_action(self):
        plan, _ = plan_for("local", mode="effort")
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            model = make_model(plan, directory, "auto-router", 12345)
            shell = Shell()
            copies = []

            def capture(offset):
                copies.append(offset)
                state = {"head": "head", "paths": [], "version": fingerprint("clean")}
                return {"cursor": offset + 1, "workspace": state, "sessions": []}

            model.recorder = ProgressRecorder(directory, model.session, {"head": "head"}, plan["limits"], [], capture)
            agent = MeasuredAgent(model, shell, system_template=plan["system"]+plan["action"]["native"],
                                  instance_template=plan["task"], output_path=directory / f"{directory.name}.traj.json",
                                  **plan["limits"])
            replies = [fake_response("no action"), valid("native", "pwd"), valid("native", SUBMIT)]
            with patch("litellm.completion", side_effect=replies) as api:
                result = agent.run("mock")
            self.assertEqual(result["submission"], "patch")
            self.assertEqual(shell.executed, ["pwd", SUBMIT])
            self.assertEqual(copies, [0, 1, 2])  # initial tree and two executed commands
            self.assertEqual(api.call_count, 3)
            events = [json.loads(x) for x in (directory / "progress.jsonl").read_text().splitlines()]
            self.assertEqual([e["kind"] for e in events], ["format_error", "observation", "submitted"])
            self.assertEqual([e["remaining"]["requests"] for e in events], [29, 28, 27])
            self.assertEqual(shell.config.env["ROUTER_ATTEMPT_ID"], events[-1]["calibration_id"])
            self.assertAlmostEqual(events[-1]["remaining"]["estimated_usd"], plan["limits"]["cost_limit"] - agent.cost)
            self.assertNotIn("ROUTER_ATTEMPT", json.dumps(api.call_args.kwargs["messages"]))
            self.assertNotIn("X-Router-Progress", api.call_args_list[0].kwargs["extra_headers"])
            for index in (1, 2):
                sent = api.call_args_list[index].kwargs
                delta = json.loads(sent["extra_headers"]["X-Router-Progress"])
                self.assertEqual(delta["calibration_id"], events[index-1]["calibration_id"])
                self.assertEqual(delta["next_id"], events[index]["calibration_id"])
                self.assertNotIn("paths", delta)
                self.assertNotIn("checks", delta)
            (directory / "environment.json").write_text(json.dumps({"head": "head"}))
            (directory / "result.json").write_text(json.dumps({"session": model.session}))
            (directory / "agent_tests.json").write_text(json.dumps(model.recorder.tests))
            self.assertEqual(replay(directory, plan), events)

    def test_native_effort_arms_share_the_tool_contract_and_never_force_auto(self):
        strategies = (*DEFAULT_STRATEGIES, PROGRESS)
        plan, _ = plan_for("fixture", mode="effort", strategies=strategies)
        with tempfile.TemporaryDirectory() as tmp:
            sessions = set()
            for group in strategies:
                directory = Path(tmp) / group / "instance"
                directory.mkdir(parents=True)
                model = make_model(plan, directory, group, 12345)
                self.assertEqual(model.session, session_for(plan, group, directory.name))
                sessions.add(model.session)
                with patch("litellm.completion", return_value=valid("native", "pwd")) as api:
                    model.query([{"role": "user", "content": "test"}])
                sent = api.call_args.kwargs
                self.assertEqual(sent["model"], group)
                self.assertEqual(sent["tool_choice"], "required")
                self.assertFalse(sent["parallel_tool_calls"])
                self.assertEqual(sent["extra_headers"]["X-Agent-Attempt"], "1")
                self.assertNotIn("X-Force-Profile", sent["extra_headers"])
            self.assertEqual(len(sessions), len(strategies))

    def episode(self, protocol, replies):
        with tempfile.TemporaryDirectory() as tmp:
            plan = yaml.safe_load((ROOT / "config/calibration.yaml").read_text())
            plan.update(profile={"id": "medium", "tier": 2, "upstream_model": plan["model"],
                                 "base_url": "http://localhost", "cache_group": "test", **plan["prices"]},
                        run_id="mock")
            shell = Shell()
            model = make_model(plan, Path(tmp), protocol, 12345)
            agent = MeasuredAgent(model, shell, system_template=plan["system"]+plan["action"][protocol],
                                  instance_template=plan["task"], **plan["limits"])
            with patch("litellm.completion", side_effect=replies) as api:
                result = agent.run("mock")
            events = [json.loads(line) for line in (Path(tmp) / "attempts.jsonl").read_text().splitlines()]
            self.assertEqual(len(events), len(replies))
            self.assertEqual(len(set(e["calibration_id"] for e in events)), len(events))
            self.assertAlmostEqual(agent.cost, len(events)*0.00001765)
            for call in api.call_args_list:
                self.assertEqual("tools" in call.kwargs, protocol == "native")
                self.assertEqual(call.kwargs["num_retries"], 0)
            return result, shell.executed, events, agent.messages

    def test_zero_action_then_success_and_submit_once(self):
        for protocol in ("text", "native"):
            result, actions, events, messages = self.episode(
                protocol, [fake_response("no command"), valid(protocol, "pwd"), valid(protocol, SUBMIT)])
            self.assertEqual(result["submission"], "patch")
            self.assertEqual(actions, ["pwd", SUBMIT])
            self.assertEqual([(e["step"], e["attempt"]) for e in events], [(1, 1), (1, 2), (2, 1)])
            self.assertEqual(messages[-3]["role"], "tool" if protocol == "native" else "user")
            if protocol == "native":
                self.assertEqual(messages[-3]["tool_call_id"], "call_0")

    def test_rejected_commands_never_reach_shell(self):
        args = json.dumps({"command": "pwd"})
        for protocol, invalid in (("text", fake_response(FENCE+"\n"+FENCE)),
                                  ("text", fake_response(FENCE.replace("pwd", " "))),
                                  ("text", fake_response(FENCE, finish="length")),
                                  ("native", fake_response(calls=[args, args])),
                                  ("native", fake_response(calls=["{"])),
                                  ("native", fake_response(calls=['{"command": 123}'])),
                                  ("native", fake_response(calls=['{"command": "pwd", "other": 1}']))):
            with self.subTest(protocol=protocol, invalid=invalid):
                result, actions, events, _ = self.episode(protocol, [invalid, invalid])
                self.assertEqual(result["exit_status"], "RepeatedFormatError")
                self.assertFalse(actions)
                self.assertEqual([e["outcome"] for e in events], ["format_error"] * 2)

    def test_nonzero_exit_or_echo_elsewhere_cannot_submit(self):
        for code, text in [(1, "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT\n"),
                           (0, "error\nCOMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT\n")]:
            DockerEnvironment._check_finished(None, {"output": text, "returncode": code})

    def test_empty_submission_is_observable_as_empty_not_a_repaired_task(self):
        with self.assertRaises(Submitted) as signal:
            DockerEnvironment._check_finished(None, {"output": "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT\n",
                                                     "returncode": 0})
        self.assertEqual(signal.exception.messages[0]["extra"]["submission"], "")

    def test_unknown_tool_does_not_execute_and_format_counter_resets_after_a_valid_action(self):
        invalid = valid("native", "pwd")
        invalid.choices[0].message.tool_calls[0].function.name = "unknown"
        result, executed, events, _ = self.episode("native", [
            invalid, valid("native", "pwd"), fake_response("missing tool"), valid("native", SUBMIT)])
        self.assertEqual(executed, ["pwd", SUBMIT])
        self.assertEqual(result["exit_status"], "Submitted")
        self.assertEqual([row["attempt"] for row in events], [1, 2, 1, 2])


if __name__ == "__main__":
    unittest.main(verbosity=2)
