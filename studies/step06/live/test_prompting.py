"""No Docker or model required. Capture exactly what episode hands to mini-swe-agent."""
from contextlib import nullcontext
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from ..observations import digest, read
from . import prompting, review
from .audit import fingerprint, verify_task
from .campaign import validate as validate_release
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


def test_devskills_only_changes_system_advice(baseline):
    plain = prompting.configure(baseline, "official")
    plan = prompting.configure(baseline, prompting.DEFAULT)
    assert prompting.validate(plan) == "official-devskills"
    assert plan["prompt_sha256"] != plain["prompt_sha256"]
    assert plan["system"].startswith(plain["system"])
    assert {k for k in plan if plan[k] != plain[k]} == {"system", "prompt_profile", "prompt_sha256"}
    lines = plan["system"].splitlines()
    advice = [line for line in lines if line[:1].isdigit()]
    assert [line[:3] for line in advice] == [f"{i}. " for i in range(1, 8)]
    assert "project's test runner" in advice[3] and "Zero tests" in advice[3]
    assert "exit status" in advice[4] and "log" in advice[4]
    assert "patch review" in advice[6]
    assert "pytest" not in plan["system"] and "{{" not in plan["system"]
    with pytest.raises(ValueError):
        prompting.validate(dict(plan, prompt_profile="official"))


def test_openai_is_independent_of_devskills(baseline):
    plain = prompting.configure(baseline, "official")
    plan = prompting.configure(baseline, "official-openai")
    assert prompting.validate(plan) == "official-openai"
    assert {k for k in plan if plan[k] != plain[k]} == {"system", "prompt_profile", "prompt_sha256"}
    assert plan["system"].startswith(plain["system"])
    assert "## Solving the issue" in plan["system"] and "## Working efficiently" not in plan["system"]
    assert "boundary conditions" in plan["system"] and "tool call" in plan["system"]
    assert "pytest" not in plan["system"] and "apply_patch" not in plan["system"]
    assert prompting.DEFAULT == "official-devskills"


@pytest.mark.parametrize("profile", prompting.GUIDANCE)
def test_distributed_release_pins_both_prompt_files(tmp_path, baseline, profile):
    plan = prompting.configure(baseline, profile)
    for name, item in (("manifest", plan), ("versions", {}), ("probe", {"ok": True})):
        (tmp_path / (name + ".json")).write_text(json.dumps(item), encoding="utf8")
    live = Path(__file__).parent
    names = ("design.py", "experiment.py", "__init__.py", "review.py", "search.py", "plan.json",
             "prompting.py", "prompts/swebench.yaml", "prompts/" + prompting.GUIDANCE[profile])
    rows = [f"{fingerprint(live / name)}  live/{name}\n" for name in names]
    release = tmp_path / "frozen.sha256"
    release.write_text("".join(rows), encoding="utf8")
    assert validate_release(tmp_path, plan, [], [], tmp_path) == []
    release.write_text("".join(rows[:-1]), encoding="utf8")
    with pytest.raises(ValueError, match="Incomplete release"):
        validate_release(tmp_path, plan, [], [], tmp_path)
    release.write_text("".join(rows[:-1]) + "0" * 64 + "  live/" + names[-1] + "\n", encoding="utf8")
    with pytest.raises(ValueError, match="Changed protocol"):
        validate_release(tmp_path, plan, [], [], tmp_path)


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
