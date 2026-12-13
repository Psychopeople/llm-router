from .stability import shift, sensitivity, by_repo
from ..live.design import ARMS


def cohort(reduction, solved):
    return [dict(arm=k, issue=f"{repo}__a-{i}", nano=1000 if k=="base" else 1000-reduction,
                 resolved=k!="base" and solved, status="Submitted")
            for repo in ("foo","bar") for i in range(4) for k in ARMS]


def test_compare_effects_within_each_sample():
    old, new = cohort(250, True), cohort(500, False)
    result = shift(old,new,200)
    assert result["both"] == {"pass_pp":[-100,-100],"saving_pp":[25,25]}
    assert by_repo(old)["foo"]["tools"]["saving_pct"] == 25
    assert sensitivity(new,"both")["without_top_two"] == dict(issues=6,saving_pct=50,pass_diff=0)
