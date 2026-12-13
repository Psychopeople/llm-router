from collections import Counter
from pathlib import Path

from .design import ARMS, CONFIG, IDS, read
from .experiment import require


def test_every_task_is_paired_and_position_balanced():
    data = read(Path(__file__).with_name("plan.json"))
    cases = data["cases"]
    assert len(cases) == len(IDS) == 18 and data["config"] == CONFIG
    assert len({c["issue"] for c in cases}) == 18
    assert Counter(c["issue"].split("__")[0] for c in cases) == {"astropy": 9, "sphinx-doc": 9}
    for c in cases:
        require(set(c["order"]) == set(ARMS) and len(c["order"]) == 4, "four independent runs")
        assert set(c) == {"issue", "environment", "order", "target"}
        assert len(c["environment"]["image"]) == 71
    for pos in range(4):
        assert sorted(Counter(c["order"][pos] for c in cases).values()) == [4, 4, 5, 5]
