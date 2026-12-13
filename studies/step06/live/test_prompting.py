"""No Docker or model required. Capture exactly what episode hands to mini-swe-agent."""
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from ..observations import digest, read
from . import prompting, review
from .audit import verify_task
from .design import ARMS
from .experiment import episode


@pytest.fixture
def baseline():
    path = Path(__file__).resolve().parents[3] / "config" / "calibration.yaml"
    return yaml.safe_load(path.read_text(encoding="utf8"))


def test_controls_preserve_calibration(baseline):
    legacy = prompting.configure(baseline, "legacy")
    assert prompting.validate(legacy) == "legacy" and legacy == baseline
    auto = prompting.configure(baseline, "auto-tests")
    assert auto["task"] == legacy["task"].replace("\nwith python -m pytest.", ".")
    assert auto["system"] == legacy["system"]
    assert "python -m pytest" in baseline["task"]
    with pytest.raises(ValueError, match="test instruction"):
        prompting.configure(dict(baseline, task="a different task"), "auto-tests")


def test_official_prompt_is_offline_and_uses_single_action(baseline):
    plan = prompting.configure(baseline, "official")
    assert plan["action"] == baseline["action"]
    assert "exactly one bash tool call" in plan["action"]["native"]
    assert "## Recommended Workflow" in plan["task"] and "edge cases" in plan["task"]
    assert "Internet access is disabled" in plan["task"]
    assert "test runner" in plan["task"] and "pytest" not in plan["task"]
    assert plan["task"].count("{{task}}") == 1
    assert plan["task"].count("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT && cat patch.txt") == 1
    assert "MULTIPLE" not in plan["task"] and "THOUGHT" not in plan["task"]
    with pytest.raises(ValueError):
        prompting.configure(baseline, "unsupported")
    for key in ("system", "task", "prompt_sha256"):
        with pytest.raises(ValueError, match="Prompt changed"):
            prompting.validate(dict(plan, **{key: plan[key]+"x"}))


@pytest.mark.parametrize("profile", prompting.PROFILES)
@pytest.mark.parametrize("arm", ARMS)
def test_episode_and_audit_agree(tmp_path, baseline, profile, arm):
    plan = prompting.configure(baseline, profile)
    issue = "demo__project-42"
    case = dict(issue=issue, environment={})
    instance = dict(problem_statement="A bug in {{user_text}}\nwith a second line")
    model = SimpleNamespace(session="session", protocol="native", format_observation_messages=None)
    env = SimpleNamespace(execute=lambda *a, **kw: dict(returncode=0, output="rg=0\ngrep=1\nfind=1\n"))
    messages = []

    def measured_agent(m, e, system_template, instance_template, **kwargs):
        def run(problem):
            messages.extend([dict(role="system", content=system_template.rstrip()),
                             dict(role="user", content=instance_template.replace("{{task}}", problem).rstrip())])
            return dict(exit_status="Submitted")
        return SimpleNamespace(run=run, n_calls=1, cost=0)

    agent = SimpleNamespace(make_model=lambda *a: model, workspace=lambda *a: nullcontext((env, {})),
                            observe_workspace=lambda *a: SimpleNamespace(tests=[]), MeasuredAgent=measured_agent,
                            digest=digest)
    episode(agent, tmp_path, case, instance, plan, 0, arm)
    opts = read(tmp_path/"runs"/arm/issue/"options.json")
    assert verify_task(plan, arm, opts, messages) == digest("<pr_description>\n" + instance["problem_statement"] + "\n")
    assert instance["problem_statement"] in messages[1]["content"]
    assert ("ripgrep" in opts["template"]) == (arm in ("tools", "both"))
    assert (review.REVIEW in opts["template"]) == (arm in ("review", "both"))
    assert (review.OLD in opts["template"]) != (arm in ("review", "both"))
    assert ("prompt_profile" in opts) == (profile != "legacy")
    if profile != "legacy":
        with pytest.raises(ValueError, match="effective prompt"):
            verify_task(plan, arm, dict(opts, prompt_sha256="wrong"), messages)
    messages[0]["content"] += "changed"
    with pytest.raises(ValueError, match="Rendered task"):
        verify_task(plan, arm, opts, messages)
