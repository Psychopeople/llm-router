"""Audit a terminal verification deadline independently from the official reward.

This is an offline reporting rule. Never write to the worker, retry a submission,
publish a reward or send synthetic feedback. An unaudited hole remains an error.
"""
import json
from pathlib import Path

from .replay import digest

CASE=("adaptive",20)
SESSION="a197573af817c5701449ac6ff6d91dc0"
PATCH="09defbc6bbd12c0aabdd32361a3a72c79ca9563284a826b59ee17e42a0a2211a"
EVIDENCE="361ee9ab74e2a356134fad049efc95586409dc88e3cb9cb139cb1fd05bd1d641"
LEASE="884dac9842a2e9eefe3aa25080f0329782cf1f07c3ee27a41f46ecf56a11dedc"
FILES={
    "20.lease":"de7f2b0c510b5eebcdee291935905a873b64bbe56ee8e8bea8113a4f1a44ff66",
    "worker_compare.py":"97a732cf784afd9308a16ec03d0315348967d1f9ccab12988b07cb3b6588bdb0",
    "worker05.py":"0cc43dbdad297c65c06f8532720230295ae807fba1ebb81c9658c14e617c9f3e",
    "generated.json":"90417a58a5f4782855a824c002fe248b2aeaeebb18efc8570aa98e500bf17ffc",
    "model.patch":PATCH,
    "traj.json":"3c26dd008f7c29b153001da68b4d3cac333897ffe93923b7902ffb31adaa87f2",
    "choices.jsonl":"994b059aa99b87102e3579da168a1543fbc58e6f4c291b4bc4ea93350b1009e2",
    "attempts.jsonl":"d27a772ec6c2673137fdcce060a4c8e98a0b4a28cd680ea6daef9071faf4bdf6",
    "verification.log":"0e1f022df265da3d28870476353dd652db757011d36285b39096122f2cd97b63",
}
PREFIXES={"20-adaptive.log":[2099,"69444a5bea105a2f71ae16238f1072155dce22e8dfd42faa2cf6d558384e0b33"],
          "run.log":[19572,"27f5cf8f608f6c5be8efbfc6fed4b3bab76b5a53fa10f69f6fee8ca532266598"]}
CONTAINER="e4aaf6b21608433c1902ba210586c1df85238585b66ffac5004e395430a72113"
LOG=Path(__file__).with_name("timeout20.json")
PIN="e23051d212b9107b8eba40578a272ae0572509899cd050d4b7f96adb5ce14a24"  # Both terminal logs and their live prefixes were independently checked.


def require(condition,message):
    if not condition:raise ValueError("adaptive #20 verifier: "+message)


def check_submission(arm,index,v):
    require((arm,index)==CASE and v.get("generated") and v.get("patch")==PATCH and
            v.get("trace_sha256")==FILES["traj.json"],"submission source")
    require(not set(v).intersection(("passed","required","result","reward","resolved")),"grade present")
    require(digest([v["submission"],v["choices"],v["attempts"]])==EVIDENCE and
            v["submission"]["session"]==SESSION and v["submission"]["sha256"]==PATCH and
            digest(v["choices"][0]["lease"])==LEASE,"generation or attempt chain")
    require(all(a["effort"]=="low" for a in v["attempts"]) and
            sum(round(a["estimate"]*1e9) for a in v["attempts"])==2655075,"request cost")


def proof(v):
    check_submission(*CASE,v)
    rec=v["verifier_timeout"]
    files=rec["files"]
    require((rec["arm"],rec["index"])==CASE and rec["node"]==2 and rec["session"]==SESSION and
            rec["reason"]=="verifier_timeout" and rec["limit_s"]==3000 and rec["container_sha256"]==CONTAINER,
            "wrong process")
    require(rec["started_scheduler_s"]==1797732802 and rec["reported_wait_s"]=="2999.9999852150213" and
            rec["worker_log_mtime_ns"]//10**9>=1797732802+2999,"time limit")
    require(rec["prefixes"]==PREFIXES and set(files)==set(FILES)|set(PREFIXES) and
            all(files[k]==h for k,h in FILES.items()) and all(files[k]!=p[1] for k,p in PREFIXES.items()),
            "log or patch changed")
    lease=v["choices"][0]["lease"]
    d=lease["decision"]
    decision=dict(sequence=lease["sequence"]+1,index=lease["index"],role=d["role"],
                  incumbent_before=d["incumbent_before"],incumbent_after=d["incumbent"],
                  effort=d["effort"],reason=d["reason"],tests_used_before=d["tests_used"],
                  started=lease["started"],prior_hash=lease["prior_hash"])
    return dict(**rec,submission_digest=EVIDENCE,selection_digest=LEASE,selection=decision,main_nano=2655075,
                request_ids=v["submission"]["ids"],feedback_received=False)


def record(node,arm,index,v):
    """Build generation metadata in memory only. No elapsed time or reward is imputed."""
    require(node==2 and (arm,index)==CASE and "row" not in v,"unexpected record")
    doc=proof(v)
    require(digest(doc)==PIN and json.loads(LOG.read_bytes())==doc,"unreviewed or modified timeout proof")
    return dict(v,row=dict(v["submission"],estimated_nano=doc["main_nano"]))


def validate(arm,index,v):
    require(v==record(2,arm,index,{k:u for k,u in v.items() if k!="row"}),"modified derived metadata")


def last_decision(e,episode):
    if "verifier_timeout" not in episode:return False
    validate("adaptive",e["index"],episode)
    require(e["sequence"]==49 and digest(e)==LEASE and
            not set(e).intersection(("feedback","finished","patch")),"unexpected or nonterminal feedback")
    return True
