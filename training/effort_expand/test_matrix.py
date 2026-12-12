import pytest

from .dataset import groups, state_key
from .matrix import TABLE, load_matrix
from training.effort_pilot.runtime import FEATURES


def test_portable_training_table_omits_verification_tasks_and_post_action_features(tmp_path):
    data = load_matrix()
    assert len(data) == 330 and len(groups(data)) == 110
    assert len({r["task"] for r in data}) == 38 and len({state_key(r) for r in data}) == 80
    assert all(set(r["features"]) == set(FEATURES) and r["split"] == "train" for r in data)
    assert all(r["point"][2:4] not in ("03","06") for r in data if r["point"].startswith("G"))
    other = tmp_path/"wrong.csv"
    other.write_bytes(TABLE.read_bytes().replace(b"train,",b"validation,",1))
    with pytest.raises(ValueError,match="Different training table"):
        load_matrix(other)
