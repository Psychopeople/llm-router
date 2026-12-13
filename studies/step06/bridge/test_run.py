import sys
from types import SimpleNamespace

import pytest

from .api import Group
from .run import allocation, grade_episode, main
from .session import write


def test_allocation_and_no_paid_default(monkeypatch):
    spec = dict(groups=[dict(group=k) for k in ("m", "r")],
                cases=[dict(host=h) for h in ("a", "b", "a")])
    assert [o for _, o in allocation(spec, "a")] == [["m", "r"], ["r", "m"]]
    with pytest.raises(ValueError):
        list(allocation(spec, "unassigned"))
    monkeypatch.setattr(sys, "argv", ["run", "worker"])
    monkeypatch.setattr("os.umask", lambda mask: None)
    with pytest.raises(SystemExit):
        main()


def test_after_official_grade_only(tmp_path, monkeypatch):
    group = Group(dict(group="g", mode="external_step", feedback="episode",
                       router={"factory":__package__+".mock:Cycle"}))
    events = []
    group.router.on_episode_complete = lambda **kw: events.append(kw)
    pin = dict(issue="iid", base_commit="base")
    result = dict(session="sid", cost=.03, total_tokens=100)
    folder = tmp_path / "runs/g/iid"
    folder.mkdir(parents=True)
    write(folder / "iid.traj.json", {"messages":[]})
    write(folder / "requests.jsonl", {"key":"req"})
    write(folder / "progress.jsonl", {"step":1})

    def grade(home, client, case, arm, example):
        assert not events and example["patch"] == "hidden"
        if client == "error":
            raise RuntimeError("infrastructure failure")
        return dict(arm=arm, issue=case["issue"], grade_id="job", outcome="failed", resolved=False)

    monkeypatch.setitem(sys.modules, "swebench.harness.utils", SimpleNamespace(
        load_swebench_dataset=lambda *a: [dict(base_commit="base", patch="hidden")]))
    monkeypatch.setitem(sys.modules, "live.grade", SimpleNamespace(grade=grade))
    with pytest.raises(RuntimeError):
        grade_episode(tmp_path, group, pin, result, "error")
    assert events == [] and not (tmp_path / "scores").exists()
    grade_episode(tmp_path, group, pin, result, "ok")
    assert len(events) == 1 and "hidden" not in str(events)
    assert events[0]["total_tokens"] == 100 and events[0]["resolved"] is False
    assert events[0]["trajectory"]["requests"] == [{"key":"req"}]
    assert (tmp_path / "scores/g/iid.json").is_file()
