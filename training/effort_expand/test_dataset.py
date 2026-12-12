from copy import deepcopy

import pytest

from .dataset import groups, weights, grade_of, load_split, check_job
from .design import assignment, build, point_key
from training.effort_pilot.prepare import fingerprint, sha, write


def test_task_state_repeat_weighting():
    rows = [dict(task="a", first_input="one"), dict(task="a", first_input="two"),
            dict(task="a", first_input="two"), dict(task="b", first_input="three")]
    assert weights(rows) == [.5, .25, .25, 1.]
    assert weights([r for r in rows for _ in range(3)]) == pytest.approx(
        [w/3 for w in weights(rows) for _ in range(3)])


def test_grade_binding():
    grade = dict(kind="official", instance_id="i", patch_sha256="x", resolved=1, report_sha256="a"*64,
                 tests={s:dict(success=1, failure=0) for s in ("FAIL_TO_PASS", "PASS_TO_PASS")})
    row = dict(task="i", patch_sha256="x", resolved=1, grade=grade)
    assert grade_of(row) == grade
    with pytest.raises(ValueError):
        grade_of(dict(row, resolved=0))
    with pytest.raises(ValueError):
        grade_of(dict(row, patch_sha256="y"))
    grade["tests"]["FAIL_TO_PASS"]["failure"] = 1
    with pytest.raises(ValueError):
        grade_of(row)
    empty = dict(kind="empty_submission", instance_id="i", patch_sha256=sha(b""), resolved=0)
    assert grade_of(dict(task="i", patch_sha256=sha(b""), resolved=0, grade=empty)) == empty


def example():
    plan = build()
    case = assignment(plan["cases"]["G101"], 1)
    samples, audited = [], []
    for rep in (1, 2):
        for i, e in enumerate(case["order"]["early"][rep-1], 1):
            r = dict(point=point_key("G101", "early", rep), effort=e, first_step=3, task=case["iid"],
                     repository=case["repository"], features={}, stratum="initial_context", first_input="input",
                     snapshot="workspace", order=i, cost=.01, calls=2)
            audited.append(r)
            samples.append(dict(r, prefix="p", input_digest="d", stage="early", repeat=rep, serial=0,
                                split="train", episode="G101"))
    gen = dict(case=case, branches=6, plan=fingerprint(plan), anchor=dict(calls=2, usd=.01),
               total=dict(calls=14,usd=.07), audited=fingerprint(audited))
    return plan, dict(job="G101", generation=gen, samples=samples, digest=fingerprint(samples))


def test_triples_and_repeats_fail_closed():
    plan, job = example()
    rows = job["samples"]
    assert check_job(job, plan, "train") == 0 and len(groups(rows)) == 2
    with pytest.raises(ValueError):
        check_job(job, plan, "validation")
    for bad in (rows[:-1], rows+[rows[0]], [dict(rows[0], first_input="other")]+rows[1:]):
        with pytest.raises(ValueError):
            groups(bad)
    for k, value in (("prefix","new"), ("split","validation"), ("first_step",5), ("serial",2)):
        changed = deepcopy(rows)
        changed[0][k] = value
        with pytest.raises(ValueError):
            check_job(dict(job, samples=changed, digest=fingerprint(changed)), plan, "train")


def test_no_partial_split(tmp_path):
    folder = tmp_path/"dataset/train"
    folder.mkdir(parents=True)
    plan, data = example()
    write(tmp_path/"dataset/plan.json", plan)
    write(folder/"G101.json", data)
    with pytest.raises(ValueError, match="Incomplete split"):
        load_split(tmp_path, "train")
