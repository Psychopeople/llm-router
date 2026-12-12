"""Optional trainer checks run in the CPU environment, separate from the dependency-free verifier."""
import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("catboost")

from training.effort_pilot.model import normalized_weights


def test_unweighted_compatibility_and_nested_sampling():
    tasks = ["one", "one", "two"]
    np.testing.assert_allclose(normalized_weights(tasks), [.75, .75, 1.5])
    orig = np.array([.25, .75, 1.])
    np.testing.assert_allclose(normalized_weights(tasks, orig), [.375, 1.125, 1.5])
    np.testing.assert_array_equal(orig, [.25, .75, 1.])


@pytest.mark.parametrize("w", [[0], [-1], [float("nan")], [1,2], [float("inf")]])
def test_invalid_weights(w):
    with pytest.raises(ValueError):
        normalized_weights(["one"], w)
