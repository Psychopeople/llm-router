import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from scripts import workspace_evidence as evidence


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def git(root, *args):
    subprocess.run(["git", "-c", "user.name=Offline", "-c", "user.email=offline@example.invalid",
                    "-c", "commit.gpgsign=false", *args], cwd=root, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init")
    (root / "impl.py").write_text("value = 0\n")
    (root / "test_example.py").write_text("import local_module\ndef test_target():\n    assert local_module.value\n")
    (root / "local_module.py").write_text("value = 0\n")
    git(root, "add", ".")
    git(root, "commit", "-m", "baseline")
    return root


def test_snapshot_tracks_staged_edits_untracked_contents_and_deleted_files(repo, tmp_path, monkeypatch):
    baseline = evidence.snapshot(repo)
    assert baseline["version"] and baseline["paths"] == []
    (repo / "patch.txt").write_text("submitted diff")
    assert evidence.snapshot(repo) == baseline
    (repo / "impl.py").write_text("value = 1\n")
    changed = evidence.snapshot(repo)
    assert changed["version"] != baseline["version"]
    git(repo, "add", "impl.py")
    assert evidence.snapshot(repo) == changed
    new = repo / "new file.py"
    new.write_text("first")
    first = evidence.snapshot(repo)
    new.write_text("other")
    assert evidence.snapshot(repo)["version"] != first["version"]
    (repo / "impl.py").unlink()
    assert evidence.snapshot(repo)["paths"] == ["impl.py", "new file.py"]
    assert evidence.snapshot(tmp_path)["version"] is None
    monkeypatch.setattr(evidence, "MAX_BYTES", 1)
    assert evidence.snapshot(repo)["version"] is None


def test_enabled_probe_links_failed_public_execution_and_only_direct_exception_comparisons(repo, tmp_path):
    impl = repo / "impl.py"
    impl.write_text("def target():\n    return 0\ndef other():\n    return 1\n"
                    "def message():\n    raise ValueError('old')\n")
    (repo / "test_example.py").write_text(
        "import pytest, impl\n"
        "def test_target():\n    assert impl.target() > 0\n"
        "def test_contract():\n    with pytest.raises(ValueError) as exc:\n"
        "        impl.message()\n    assert exc.value.args[0] == 'old'\n"
        "def test_irrelevant():\n    with pytest.raises(ValueError) as exc:\n"
        "        impl.message()\n    assert 'unrelated' == 'old'\n"
        "def test_coincidental():\n    with pytest.raises(ValueError) as exc:\n"
        "        impl.message()\n    assert 'new' == 'old'\n"
        "def test_same_object_other_assert():\n    with pytest.raises(ValueError) as exc:\n"
        "        impl.message()\n    other = exc.value.args[0]\n    assert other == 'old'\n"
    )
    git(repo, "add", ".")
    git(repo, "commit", "-m", "baseline with failing target")
    target = "test_example.py::test_target"
    events = tmp_path / "events"
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(SCRIPTS),
               PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTEST_PLUGINS="calibration_probe",
               ROUTER_SESSION="d" * 32, ROUTER_STEP="2", ROUTER_ATTEMPT_ID="a" * 32, ROUTER_ATTEMPT="1",
               ROUTER_ENVIRONMENT_ID="0" * 64, ROUTER_TEST_LOG=str(events), ROUTER_REPO=str(repo),
               ROUTER_REPAIR_TARGETS=evidence.fingerprint(target)[:32], ROUTER_PROBE_CONFLICTS="1")
    env.pop("PYTEST_ADDOPTS", None)

    def run():
        result = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_example.py"],
                                cwd=repo, env=env, capture_output=True, text=True, timeout=30)
        assert result.returncode == 1, result.stdout + result.stderr
        return json.loads(events.read_text().splitlines()[-1])

    baseline = impl.read_text()
    impl.write_text(baseline.replace("return 1", "return 42"))
    assert not run().get("repair_links")
    impl.write_text(baseline.replace("return 0", "return -1").replace("'old'", "'new'"))
    observed = run()
    contract = "test_example.py::test_contract"
    assert set(observed.get("repair_links", {})) == {target, contract}
    assert observed["assertion_conflicts"] == [contract]
    assert "unrelated" not in json.dumps(observed)
    impl.write_text(impl.read_text().replace("return 1", "return 10"))
    assert run()["repair_links"] == observed["repair_links"]
    tests = repo / "test_example.py"
    trusted = tests.read_text()
    tests.write_text(trusted.replace("== 'old'", "== 'rewritten'"))
    changed = run()
    assert not changed["repair_links"] and not changed["assertion_conflicts"]
    tests.write_text(trusted)
    env["ROUTER_PROBE_CONFLICTS"] = "0"
    assert set(run()["repair_links"]) == {target}


def test_probe_links_real_pytest_to_the_code_that_ran_and_binds_selection(repo, tmp_path):
    events = tmp_path / "events"
    events.touch()
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(SCRIPTS),
               PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTEST_PLUGINS="calibration_probe",
               ROUTER_SESSION="d" * 32, ROUTER_STEP="2", ROUTER_ATTEMPT_ID="a" * 32, ROUTER_ATTEMPT="1",
               ROUTER_ENVIRONMENT_ID="0" * 64, ROUTER_TEST_LOG=str(events), ROUTER_REPO=str(repo))
    env.pop("PYTEST_ADDOPTS", None)

    def run(offset, expected):
        result = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_example.py"],
                                cwd=repo, env=env, capture_output=True, text=True, timeout=30)
        assert result.returncode == expected, result.stdout + result.stderr
        data = subprocess.check_output([sys.executable, "-I", str(SCRIPTS / "workspace_evidence.py"), str(repo),
                                        str(events), str(offset)], cwd=repo, text=True, timeout=30)
        item = json.loads(data)
        record, = item["sessions"]
        assert item["workspace"]["version"] == record["version_start"] == record["version_end"]
        assert record["environment_version"] == record["environment_end"]
        assert record["selection_version"] and record["session"] == env["ROUTER_SESSION"]
        assert record["calibration_id"] == env["ROUTER_ATTEMPT_ID"]
        return item["cursor"], record

    offset, failed = run(0, 1)
    assert failed["failure_ids"].keys() == {"test_example.py::test_target"}
    assert failed["executed"] == 1 and failed["exit_code"] == 1
    (repo / "local_module.py").write_text("value = 42\n")
    env.update(ROUTER_STEP="3", ROUTER_ATTEMPT_ID="b" * 32)
    offset, passed = run(offset, 0)
    assert passed["failure_ids"] == {} and passed["version_end"] != failed["version_end"]
    assert passed["selection_version"] == failed["selection_version"]
    # Editing the test invalidates comparison even when the node ID is unchanged.
    with (repo / "test_example.py").open("a") as f:
        f.write("    assert True\n")
    _, edited = run(offset, 0)
    assert edited["selection_version"] != passed["selection_version"]


def test_truncated_invalid_or_reset_probe_records_are_unknown(tmp_path):
    path = tmp_path / "events"
    for data in (b"{}", b"corrupt\n", b"null\n"):
        path.write_bytes(data)
        assert evidence.read_delta(path, 0) == (len(data), None)
    path.write_bytes(b"{}\n")
    assert evidence.read_delta(path, 10) == (3, None)
    assert evidence.read_delta(path, 3) == (3, [])
