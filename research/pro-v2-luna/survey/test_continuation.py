"""Only the two local transport failures may restore an unsent request."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from . import continuation as check, resume_unsent as src


class TestLocalTransport(unittest.TestCase):
    def test_probe_source_is_pinned(self):
        self.assertEqual(check.digest(Path(src.__file__).read_bytes().replace(b"\r\n",b"\n")),check.PROGRAM)
        self.assertEqual(set(src.H),{"task","complexity"})

    def test_refusal_identity_and_cost(self):
        with TemporaryDirectory() as tmp:
            d=Path(tmp)
            session,key,n,*_=src.H["complexity"]
            a=dict(session=session,calibration_id=key,step=n,attempt=1,policy="complexity",
                   outcome="error",http_status=500,effort="high")
            trace=dict(info=dict(model_stats=dict(api_calls=1,instance_cost=0)),
                       messages=[dict(role="system"),dict(role="user"),dict(role="exit",content="Connection refused")])
            def fixture():
                for name,obj in zip(src.FILES,(a,a,trace)):
                    (d/name).write_text(json.dumps(obj))
                return (*src.H["complexity"][:3],*(check.digest((d/f).read_bytes()) for f in src.FILES))
            with patch.dict(src.H,complexity=fixture()):
                _,_,p,cost=src.read_history(d,"complexity")
                self.assertEqual((len(p),cost),(2,0))
                (d/"traj.json").write_text("[]")
                with self.assertRaisesRegex(ValueError,"source changed"):src.read_history(d,"complexity")
            trace["info"]["model_stats"]["instance_cost"]=.1
            with patch.dict(src.H,complexity=fixture()),self.assertRaisesRegex(ValueError,"cost"):
                src.read_history(d,"complexity")
            trace["messages"][-1]["content"]="actual provider failure"
            with patch.dict(src.H,complexity=fixture()),self.assertRaisesRegex(ValueError,"refusal"):
                src.read_history(d,"complexity")

    def test_continuation_preserves_previously_billed_prefix_and_time(self):
        with TemporaryDirectory() as tmp:
            d=Path(tmp)
            target=d/"live"/"case"
            target.mkdir(parents=True)
            session,key,n,*hashes=src.H["task"]
            before=[dict(calibration_id=str(i),policy="task",session=session,estimate=.00001,outcome="action")
                    for i in range(n-1)]
            initial=before+[dict(calibration_id=key,policy="task",session=session,outcome="error")]
            choices=[dict(calibration_id=x["calibration_id"],policy="task",session=session,input_sha256="f"*64)
                     for x in initial]
            final=before+[dict(initial[-1],estimate=.000001,outcome="action")]
            messages=[dict(role="assistant",extra=dict(calibration_id=x["calibration_id"])) for x in final]
            prefix=messages[:-1]
            cost=sum(x["estimate"] for x in before)
            rec=dict(prior_files=hashes,workspace=check.WORKSPACE,
                     history=check.digest(json.dumps(prefix,sort_keys=True).encode()),request_input="f"*64,cost=cost,
                     session=session,key=key,step=n,arm="task",start=40,image="same")
            (d/"task.probe.json").write_text(json.dumps(rec))
            (target/"before.json").write_text(json.dumps(rec))
            (target/"timing.json").write_text(json.dumps(dict(start=40,resumed=100,end=160)))
            (target/"generated.json").write_text(json.dumps(dict(session=session,image="same",id="case",
                 status="Submitted",patch_bytes=0,sha256=check.digest(b""),seconds=58)))
            (target/"model.patch").write_bytes(b"")
            (target/"attempts.jsonl").write_text("\n".join(map(json.dumps,final)))
            (target/"choices.jsonl").write_text("\n".join(map(json.dumps,choices)))
            trace=dict(info=dict(exit_status="Submitted",model_stats=dict(api_calls=n,instance_cost=cost+.000001)),
                       messages=messages+[dict(role="exit")])
            (target/"traj.json").write_text(json.dumps(trace))
            with patch.object(src,"read_history",return_value=(initial,choices,prefix,cost)):
                proof,out=check.validate_arm(d,d/"case",target,"task",src)
                self.assertEqual(proof["nano"],141000)
                self.assertEqual(json.loads(out["generated.json"])["seconds"],120)
                trace["messages"][0]["content"]="changed"
                (target/"traj.json").write_text(json.dumps(trace))
                prefix[0].pop("content")
                with self.assertRaisesRegex(ValueError,"history"):check.validate_arm(d,d/"case",target,"task",src)

    def test_archive_never_allows_rebilling_or_a_changed_request(self):
        data=[dict(wire=[],routing=[],redeliveries=[],relay_before=deepcopy(check.BEFORE)),{}]
        proof=dict(program=check.PROGRAM,arms={},preflight=deepcopy(check.BEFORE))
        data[1]["continued"]=proof
        evidence={}
        for arm,(session,key,n,*hashes) in src.H.items():
            data[0]["wire"].append(dict(id=key))
            data[0]["routing"].append(dict(calibration_id=key,status_code=200))
            proof["arms"][arm]=dict(session=session,key=key,step=n,prior_files=hashes,
                workspace=check.WORKSPACE if arm=="task" else None,
                nano=1000,elapsed_s=3,requests=n,request_input="a"*64,cost=0,
                final_files={"model.patch":"e"*64})
            row=dict(continued_at=key,ids=["prefix"]*(n-1)+[key],session=session,seconds=3,
                     estimated_nano=1000,sha256="e"*64)
            evidence[arm]={27:dict(row=row,choices=[dict(input_sha256="a"*64)]*n,attempts=[dict(estimate=0)]*n)}
        with patch.object(check,"load",return_value=deepcopy(proof)):
            check.verify(data,evidence,True)
            for field in ("wire","routing","redeliveries"):
                altered=deepcopy(data)
                altered[0][field].append(data[0]["routing" if field=="routing" else "wire"][0])
                with self.assertRaisesRegex(ValueError,"nonunique"):check.verify(altered,evidence,True)
            altered=deepcopy(data)
            altered[0]["relay_before"]["wire"][0]+=1
            with self.assertRaisesRegex(ValueError,"prefix"):check.verify(altered,evidence,True)
            altered=deepcopy(evidence)
            altered["task"][27]["row"]["ids"][-1]="a"*32
            with self.assertRaisesRegex(ValueError,"evidence"):check.verify(data,altered,True)
            altered=deepcopy(evidence)
            altered["complexity"][27]["row"]["estimated_nano"]=1001
            with self.assertRaisesRegex(ValueError,"charge"):check.verify(data,altered,True)
            with self.assertRaisesRegex(ValueError,"missing"):check.verify([{},{}],evidence,True)
