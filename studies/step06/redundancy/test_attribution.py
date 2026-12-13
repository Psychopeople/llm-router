from .attribute import label
from .reader import HERE
from .verify import verify

ROW = dict(issue="repo__project-1",arm="base",resolved=0,no_pytest=True)


def item(n,cmd,raw,*,revision=0,changed=False,code=0,detail="other",action="other",kind="observation",checks=None):
    e = dict(step=n,attempt=1,request=str(n),detail=detail,action=action)
    s = dict(changed=changed,revision=revision,checks=checks or [],kind=kind,version="v",tests="unknown",
             environment_id="test",tested_version=None)
    return dict(e=e,s=s,cmd=cmd,raw=raw,visible=raw,code=code,n=n,nano=1,output=0,reasoning=0,submitted=action=="submit")


def run(*events,patch=""):
    return list(label("live",ROW,list(events),patch))


def test_coverage_and_environment_are_not_the_same_as_an_eliminable_call():
    result = dict(selection="s",new_coverage=1,environment="a",failed=[])
    old = item(1,"python -m pytest a","ok",checks=[result],kind="tests_passed")
    again = item(2,"python -m pytest a && git diff","ok",checks=[dict(result,new_coverage=0)],kind="tests_passed")
    assert run(old,again)[1]["bucket"]=="no_coverage"
    assert run(old,again)[1]["pure_test"]==0
    again["s"]["checks"][0]["environment"]="b"
    assert run(old,again)[1]["bucket"]=="other"
    missing="/test/bin/python: No module named pytest"
    one=item(1,"python -m pytest a",missing,code=1)
    two=item(2,"python edit.py && python -m pytest a",missing,changed=True,code=1)
    first,second=run(one,two)
    assert first["pure_miss"] and not second["pure_miss"] and second["bucket"]=="blocked_again"


def test_never_claim_a_reread_after_a_change_or_an_invisible_output():
    payload="abcdef"*12
    one=item(1,"cat file",payload)
    two=item(2,"sed -n '1p' file",payload)
    assert run(one,two)[1]["bucket"]=="seen_output"
    one["visible"]="truncated"
    assert run(one,two)[1]["bucket"]=="other"
    one["visible"]=payload
    edited=item(2,"python edit.py","",changed=True)
    assert run(one,edited,two)[-1]["bucket"]=="other"


def test_online_trigger_does_not_look_ahead_and_submission_is_not_waste():
    patch="diff --git a/a b/a"
    preview=item(1,"cat patch.txt",patch,revision=1,detail="inspect")
    preview["s"].update(tests="passed",tested_version="v")
    retry=item(2,"","",action="format_error",kind="format_error")
    submit=item(3,"echo submit","",action="submit",detail="submit",kind="submitted")
    a,b,c=run(preview,retry,submit,patch=patch)
    assert a["first_gate"] and b["bucket"]=="terminal_reject"
    assert c["terminal"] and c["bucket"]=="other"
    later=item(2,"python edit.py","",changed=True)
    first,second=run(preview,later,patch="different")
    assert first["first_gate"] and first["changed_later"] and not second["terminal"]


def test_reconcile_published_steps():
    result=verify(HERE/"evidence")
    assert (result["steps"],result["runs"],result["issues"],result["nano"])==(2697,216,54,753781105)
