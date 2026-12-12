import pytest

from .retire import validate_owned
from . import score
from training.effort_pilot.prepare import fingerprint


def test_reject_existing_unrelated_and_changed_images():
    name = "swebench/sweb.eval.x86_64.pytest-dev_1776_pytest-10051:latest"
    image = "sha256:1"
    record = dict(name=name, identity=image)
    baseline = "user:latest sha256:0"
    validate_owned(name, image, baseline, record)
    for inv in ("", "bad line", name+" sha256:0", "user:latest "+image, "docker.io/"+name+" sha256:3"):
        with pytest.raises(ValueError):
            validate_owned(name, image, inv, record)
    for receipt in ({}, dict(record, identity="sha256:3"), dict(record, name="other:latest")):
        with pytest.raises(ValueError):
            validate_owned(name, image, baseline, receipt)


def test_export_preserves_identity(tmp_path, monkeypatch):
    raw = [dict(point="G101A1", cost=.01)]
    monkeypatch.setattr(score, "assemble_points",
                        lambda *args: [dict(raw[0], resolved=1, grade={})])
    data = {"G101A1":dict(stage="early", repeat=1, prefix_sha256="a", input_digest="b")}
    good = dict(audited=fingerprint(raw), case=dict(serial=0, split="train"))
    result = score.export(tmp_path/"G101", data, good)
    assert result["samples"][0]["prefix"] == "a" and result["samples"][0]["resolved"] == 1
    assert result["digest"] == fingerprint(result["samples"])
    with pytest.raises(ValueError):
        score.export(tmp_path/"G101", data, dict(good, audited="changed"))
