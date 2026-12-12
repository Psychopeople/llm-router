import json
import subprocess
from itertools import product

import pytest
import yaml

from app.config import RouterConfig
from scripts import run_calibration as runner
from scripts.effort_plan import ACTIVE, RESERVED, arm_for, session_for, worker_profile


def test_dry_run_only_and_isolation_of_arms_repeats_and_trials(tmp_path, monkeypatch, capsys):
    def no_process(*args, **kwargs):
        pytest.fail("No subprocess in planning")

    monkeypatch.setattr(subprocess, "run", no_process)
    args = runner.options(["--run-id", "local", "--mode", "effort", "--repeats", "2",
                           "--output-root", str(tmp_path), "--stage", "all", "--dry-run",
                           "--strategies", *ACTIVE, RESERVED])
    runner.run(args)
    data = json.loads(capsys.readouterr().out)
    plan, gateway = runner.plan_for("local", mode="effort", repeats=2, strategies=(*ACTIVE, RESERVED))
    assert data["order"] == plan["order"]
    assert sorted(map(tuple, data["order"])) == sorted(product(plan["groups"], plan["instance_ids"]))
    assert data["sessions"] == len({session_for(plan, *p) for p in plan["order"]}) == 20
    assert all(arm["protocol"] == "native" for arm in data["arms"].values())
    assert [arm_for(plan, group)["repeat"] for group in plan["groups"]] == [1] * 5 + [2] * 5
    assert {arm_for(plan, group)["strategy"] for group in plan["groups"]} == {*ACTIVE, RESERVED}
    assert data["reserved"] == [RESERVED] and not list(tmp_path.iterdir())
    assert not gateway["slow_judge"]["enabled"]
    assert all(not item["enabled"] for item in gateway["context_engineering"].values())
    with pytest.raises(ValueError, match="runtime policy"):
        worker_profile(plan, RESERVED)
    with pytest.raises(SystemExit):
        runner.options(["--run-id", "local", "--mode", "effort", "--stage", "generate",
                        "--strategies", RESERVED])


def test_uniform_metering_and_opaque_deployment_fingerprint(tmp_path, monkeypatch):
    data = yaml.safe_load((runner.ROOT / "config/profiles.yaml").read_text(encoding="utf-8"))
    for profile in data["profiles"]:
        profile.update(base_url="https://example.invalid/private", api_key_env="PRIVATE_ENV")
        profile["extra_body"]["provider_setting"] = "private-setting"
    path = tmp_path / "profiles.yaml"
    path.write_text(yaml.safe_dump(data))
    monkeypatch.setenv("ROUTER_CONFIG_PATH", str(path))
    plan, gateway = runner.plan_for("local", mode="effort")
    manifest = json.dumps(plan)
    assert not any(value in manifest for value in ("example.invalid", "PRIVATE_ENV", "private-setting"))
    assert plan["groups"] == list(ACTIVE)
    config = RouterConfig.model_validate(gateway)
    for name in plan["groups"]:
        profile = worker_profile(plan, name)
        assert profile.id == (name if name != "auto-router" else "medium")
        assert arm_for(plan, name)["model"] == name
        assert all(getattr(profile, k) == value for k, value in config.usage_prices.model_dump().items())
    for profile in data["profiles"]:
        profile.update(base_url="https://different.invalid")
    path.write_text(yaml.safe_dump(data))
    other, _ = runner.plan_for("local", mode="effort")
    assert plan["config_sha256"] != other["config_sha256"]


@pytest.mark.parametrize("change", [{"supports_tools": False}, {"base_url": "https://elsewhere.local/v1"},
                                   {"tier": 1}, {"upstream_model": "different"}, {"cache_group": "cold"},
                                   {"extra_body": {"reasoning_effort": "low"}},
                                   {"extra_body": {"reasoning_effort": "high", "temperature": .8}}])
def test_refuse_noncomparable_profiles(tmp_path, monkeypatch, change):
    data = yaml.safe_load((runner.ROOT / "config/profiles.yaml").read_text(encoding="utf-8"))
    data["profiles"][2].update(change)
    path = tmp_path / "profiles.yaml"
    path.write_text(yaml.safe_dump(data))
    monkeypatch.setenv("ROUTER_CONFIG_PATH", str(path))
    with pytest.raises(ValueError, match="effort|options"):
        runner.plan_for("local", mode="effort")


def test_new_cases_and_mode_or_repeat_mismatch_never_start_work(tmp_path):
    cases = {"org__project-456": "tests/test_x.py"}
    for invalid in ({}, {"../bad": "a.py"}, {"org__project-456": "tests/../file.py"}):
        with pytest.raises(ValueError):
            runner.plan_for("run", mode="effort", cases=invalid)
    for invalid in ({"repeats": 0}, {"strategies": ("high", "high")}, {"strategies": ("typo",)}):
        with pytest.raises(ValueError):
            runner.plan_for("run", mode="effort", **invalid)
    plan, _ = runner.plan_for("run", mode="effort", cases=cases, repeats=2)
    root = tmp_path / "run"
    root.mkdir()
    (root / "manifest.json").write_text(json.dumps(plan))
    cases_file = tmp_path / "cases.yaml"
    cases_file.write_text(yaml.safe_dump(cases))
    common = ["--run-id", "run", "--output-root", str(tmp_path), "--stage", "generate"]
    with pytest.raises(ValueError, match="mode"):
        runner.run(runner.options(common))
    (root / "preparation.complete").touch()
    for iid in cases:
        directory = root / "baseline" / iid
        directory.mkdir(parents=True)
        (directory / "visible.json").write_text("{}")
    with pytest.raises(ValueError, match="changed configuration"):
        runner.run(runner.options([*common, "--mode", "effort", "--cases", str(cases_file)]))
    assert not (root / "generation.started").exists()
