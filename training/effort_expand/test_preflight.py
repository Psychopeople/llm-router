from types import SimpleNamespace

import pytest

from . import preflight
from training.effort_pilot.prepare import read


def test_pull_has_durable_receipt_even_if_too_large(tmp_path,monkeypatch):
    case = {"job":"G601","image":"new:latest"}
    folder = tmp_path/"checks"/case["job"]
    folder.mkdir(parents=True)
    current = iter([None,"sha256:abc"])
    available = iter([9600,9600,1100])
    monkeypatch.setattr(preflight,"inspect_image",lambda _:next(current))
    monkeypatch.setattr(preflight,"disk",lambda _:next(available))
    monkeypatch.setattr(preflight.subprocess,"run",lambda *a,**kw:SimpleNamespace(returncode=0))
    with pytest.raises(ValueError,match="disk margin"):
        preflight.ensure_image(tmp_path,case,True)
    assert read(folder/"pull.json") == {"name":"new:latest","identity":"sha256:abc"}


def test_existing_tag_never_claimed_as_new(tmp_path,monkeypatch):
    monkeypatch.setattr(preflight,"inspect_image",lambda _:"sha256:previous")
    monkeypatch.setattr(preflight,"disk",lambda _:1800)
    assert preflight.ensure_image(tmp_path,{"job":"G601","image":"existing:latest"},True) == "sha256:previous"
    assert not list(tmp_path.rglob("pull.json"))
