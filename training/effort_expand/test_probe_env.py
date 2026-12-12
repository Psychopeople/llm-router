from types import SimpleNamespace

import pytest

from . import probe_env as probe
from training.effort_pilot.prepare import fingerprint


def test_clone_only_installs_launcher_for_bound_overlay(monkeypatch):
    calls = []
    monkeypatch.setattr(probe,"execute_in",lambda env,script: calls.append(script))
    probe.after_clone(None,{})
    assert not calls
    with pytest.raises(ValueError):
        probe.after_clone(None,dict(pytest_bundle="changed"))
    probe.after_clone(None,dict(pytest_bundle=fingerprint(probe.WHEELS)))
    assert calls == [probe.LAUNCHER]


def test_requires_fixed_content_and_private_probe(monkeypatch,tmp_path):
    monkeypatch.setattr(probe,"isolated",lambda *args:None)
    env = SimpleNamespace(config=SimpleNamespace(env={"PYTHONPATH":"/tmp/unverified"}))
    with pytest.raises(ValueError,match="Wrong probe"):
        probe.activate(tmp_path,env,"base")
    folder = tmp_path/"wheels"
    folder.mkdir()
    name = next(iter(probe.WHEELS))
    (folder/(name+"-py3-none-any.whl")).write_bytes(b"wrong")
    with pytest.raises(ValueError,match="Wrong pytest"):
        probe.wheel(tmp_path,name)
