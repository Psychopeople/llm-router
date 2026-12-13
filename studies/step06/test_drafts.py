import json
from pathlib import Path

import pytest

from .drafts import PATCHES, isolate, validate


def records():
    return json.loads((Path(__file__).parent/"evidence"/"drafts.json").read_bytes())


def test_full_control_must_reproduce_and_hashes_must_match():
    checked = validate(records())
    assert checked["mapped/24"]["fixed"] == 0
    assert PATCHES["mapped/21"] == checked["mapped/final"]["patch_sha256"]
    assert checked["mapped/final"]["resolved"] and not checked["mapped/18"]["resolved"]
    bad = records()
    next(r for r in bad if r["tag"] == "mapped/control")["kept"] = 73
    with pytest.raises(ValueError, match="drift"):
        validate(bad)
    bad = records()
    next(r for r in bad if r["tag"] == "lean/20")["network"] = "none"
    with pytest.raises(ValueError, match="binding"):
        validate(bad)


def test_do_not_run_a_different_test_script_or_conflate_partial_results():
    with pytest.raises(ValueError, match="Unrecognized"):
        isolate(b"test", b"other", "none")
    with pytest.raises(ValueError, match="Missing"):
        validate(records()[:-1])
