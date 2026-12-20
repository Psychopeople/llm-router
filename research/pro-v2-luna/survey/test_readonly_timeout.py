from copy import deepcopy
from hashlib import sha256
import json
import unittest
from . import readonly_timeout as t, recovery


class ReadOnlyRecovery(unittest.TestCase):
    def setUp(self):
        self.lease = dict(index=t.INDEX, sequence=42, decision={"effort":"low"})
        self.messages = [dict(role="system"),dict(role="user")]
        self.a, self.c = [], []
        for j,command in enumerate(t.COMMANDS):
            key = str(j)
            call = dict(id=key,function=dict(name="bash",arguments=json.dumps({"command": command})))
            self.messages.append(dict(role="assistant",extra=dict(calibration_id=key,timestamp=100+j),
                                      tool_calls=[call]))
            self.messages.append(dict(role="tool",tool_call_id=key,
                                      extra=dict(returncode=(127,2,123,0)[j],timestamp=101+j)))
        self.messages.append(dict(role="exit"))
        for i in range(5):
            c = dict(session=t.SESSION,policy=t.ARM,effort="low",step=i+1,attempt=1,
                     calibration_id=str(i) if i<4 else t.FAILED)
            self.c.append(c)
            if i<4:
                self.a.append(dict(c,outcome="action",estimate=(t.MAIN_NANO-3)/1e9 if not i else 1e-9,
                                   elapsed_s=1))
            else:
                self.a.append(dict(c,outcome="error",http_status=504,error_class="Timeout",elapsed_s=68.96))
        self.c[0]["lease"] = deepcopy(self.lease)

    def test_forbid_new_actions_and_retry(self):
        inputs=[self.messages,self.a,self.c,self.lease]
        ids,elapsed=t.inspect(*inputs)
        self.assertEqual((ids[-1],elapsed),(t.FAILED,73.96))
        for field, value in (("arguments",'{"command":"touch x"}'),("name","read")):
            tmp = deepcopy(inputs)
            tmp[0][2]["tool_calls"][0]["function"][field]=value
            with self.assertRaises(ValueError):t.inspect(*tmp)
        for k, change in [(0,{"role":"assistant"}),(1,{"estimate":0}),(1,{"http_status":500}),
                          (2,{"effort":"high"}),(2,{"attempt":2}),(2,{"calibration_id":"retry"})]:
            tmp=deepcopy(inputs)
            tmp[k][-1].update(change)
            with self.assertRaises(ValueError):t.inspect(*tmp)
        self.lease["sequence"]+=1
        with self.assertRaises(ValueError):t.inspect(*inputs)

    def test_proof_cost_and_session_are_bound(self):
        proof = sha256(t.PROOF).hexdigest()
        self.assertEqual(proof,"8770e3edfac19fe57e0bfad31cad257d5f500aecd72b72a39bf4aaea9c58f54a")
        row = dict(sha256=t.PATCH,patch_bytes=0,seconds=73.96,status="Timeout",session=t.SESSION,
                   export_recovery="read_only",ids=["a","b","c","d",t.FAILED],unpriced=[t.FAILED],
                   seconds_source="last_tool_minus_first_response_plus_first_and_failed_elapsed",
                   estimated_nano=t.MAIN_NANO)
        sample = dict(row=row,export_hashes={**t.ORIGINAL,"export-proof.json":proof})
        recovery.verify(t.ARM,t.INDEX,sample)
        for key, value in [("estimated_nano",0),("unpriced",[]),("session","x"),("status","Submitted"),
                           ("sha256","x"),("patch_bytes",3),("seconds",0)]:
            modified=deepcopy(sample)
            modified["row"][key]=value
            with self.assertRaises(ValueError):recovery.verify(t.ARM,t.INDEX,modified)
        sample["export_hashes"]["traj.json"]="x"
        with self.assertRaises(ValueError):recovery.verify(t.ARM,t.INDEX,sample)

    def test_saving_server_error_has_its_own_chain_and_no_workflow_lease(self):
        t2=t.SAVING
        self.assertEqual(sha256(t2.proof).hexdigest(),"33268a2f2526940010b46e37411a595fe1be051a14cd8e1468d0b69860df37cb")
        self.messages=self.messages[:6]+self.messages[-1:]
        self.messages[4]["tool_calls"][0]["function"]["arguments"]=json.dumps(dict(command=t2.COMMANDS[1]))
        self.messages[5]["extra"]["returncode"]=0
        attempts=self.a[:2]+self.a[-1:]
        choices=self.c[:2]+self.c[-1:]
        choices[0].pop("lease")
        for i,(a,c) in enumerate(zip(attempts,choices,strict=True)):
            key=t2.FAILED if i==2 else str(i)
            for x in (a,c):
                x.update(policy=t2.ARM,session=t2.SESSION,step=i+1,calibration_id=key)
            c["judge"]=dict(arm=t2.ARM,id=key)
        attempts[0]["estimate"]=(t2.MAIN_NANO-1)/1e9
        attempts[-1].update(error_class="InternalServerError",http_status=500,elapsed_s=68.88)
        ids,_=t.inspect(self.messages,attempts,choices,None,t2)
        self.assertEqual(ids,["0","1",t2.FAILED])
        with self.assertRaises(ValueError):t.inspect(self.messages,attempts,choices,self.lease,t2)
        choices[0]["judge"]["id"]=t.FAILED
        with self.assertRaises(ValueError):t.inspect(self.messages,attempts,choices,None,t2)
