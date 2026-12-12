"""A small self-contained example to test verification without the development archive."""
from copy import deepcopy

import pytest

from training.effort_pilot.verify import COHORT_SHA, verify_rows
from training.effort_pilot.prepare import EFFORTS


def build():
    cohort = {"P01": dict(instance_id="repo-1", features={}, request=3, v2="low",
                          order=EFFORTS, remaining=dict(requests=28))}
    grade = dict(kind="empty_submission", resolved=0, instance_id="repo-1", patch_sha256="x")
    tokens = dict(prompt_tokens=1, cached_tokens=0, cache_write_tokens=0, cache_write_12h_tokens=0,
                  uncached_tokens=1, completion_tokens=1, reasoning_tokens=0)
    rows = []
    for pos, e in enumerate(EFFORTS, 1):
        events = [dict(request=e+str(j), step=step, attempt=attempt, status=200, target=target,
                       reported_effort=target, estimate=6e-7, **tokens)
                  for j, (step, attempt, target) in enumerate([(3, 1, e), (3, 2, e), (4, 1, "medium")])]
        rows.append(dict(point="P01", task="repo-1", features={}, first_step=3, v2="low", snapshot="same",
                         first_input="input", grade=deepcopy(grade), cost=18e-7, patch_sha256="x",
                         resolved=0, calls=3, receipts=events, effort=e, order=pos,
                         tokens={k: v*3 for k, v in tokens.items()}))
    return cohort, dict(samples=rows, cohort=COHORT_SHA)


def test_receipt_and_treatment_integrity():
    cohort, data = build()
    assert verify_rows(cohort, data) == 9
    for change in ({"snapshot": "another"}, {"cost": .01}, {"resolved": 1}, {"order": 3}):
        bad = deepcopy(data)
        bad["samples"][0].update(change)
        with pytest.raises(ValueError):
            verify_rows(cohort, bad)
    data["samples"][0]["receipts"][-1].update(target="low", reported_effort="low")
    with pytest.raises(ValueError):
        verify_rows(cohort, data)
