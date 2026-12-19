"""Never initiate a new generation when reconstructing a prior request."""
from hashlib import sha256
import json
from types import SimpleNamespace
import unittest
from .redelivery import authorize, same, ticket, reordered_first, readonly_environment


class RedeliveryTest(unittest.TestCase):
    def setUp(self):
        self.session=s=sha256(b"survey05n/adaptive/xxx").hexdigest()[:32]
        self.req=k="1"*32
        self.a=a=dict(session=s,step=1,attempt=1,calibration_id=k,effort="low",policy="adaptive",
                      outcome="action",estimate=.001,usage={"prompt_tokens":44},model="gpt-6-luna")
        self.v=v=dict(attempts=[a],choices=[dict(a)],generated=True)
        self.q=q=dict(session_id=s,step_index=1,attempt_index=1,profile="low",calibration_id=k,
            upstream_model=a["model"],http_status_code=200,status_code=200,estimated_cost_usd=.001)
        self.meta=[dict(routing=[q],wire=[dict(session=s,id=k,wire_effort="low",wire_model=a["model"])]),
                   dict(exported={}),dict(exported={"adaptive":{"xxx":v}})]
        self.request=SimpleNamespace(method="POST",url="http://127.0.0.1:28708/v1/chat/completions",
                    content=json.dumps({"model":"low"}).encode(),headers={"x-session-id":s,
                    "x-agent-step":"1","x-agent-attempt":"1","x-router-calibration-id":k})

    def make(self):
        return ticket(self.meta,[dict(id="xxx")],0,"adaptive",2,1)

    def test_confirmed_receipt_only(self):
        self.assertEqual(self.make()["session"],self.session)
        authorize(self.a,self.request)
        for field,value in (("profile","medium"),("http_status_code",504),("calibration_id","x"),
                            ("estimated_cost_usd",.0019),("session_id","another")):
            prev=self.q[field]
            self.q[field]=value
            with self.assertRaises(ValueError):self.make()
            self.q[field]=prev

    def test_not_partial_or_graded(self):
        self.v["generated"]=False
        with self.assertRaises(ValueError): self.make()
        self.v.update(generated=True,row={})
        with self.assertRaises(ValueError): self.make()

    def test_no_new_headers_or_other_endpoint(self):
        for field in list(self.request.headers):
            prv=self.request.headers[field]
            self.request.headers[field]="outside"
            with self.assertRaises(ValueError):authorize(self.a,self.request)
            self.request.headers[field]=prv
        self.request.url="http://127.0.0.1:28708/workflow/finish"
        with self.assertRaises(ValueError):authorize(self.a,self.request)

    def test_stream_retry_applies_to_only_the_reviewed_read(self):
        cmd='cd /app && pwd && rg -n "useShouldMoveOut|ConversationView" . --glob \'!node_modules\''
        a=dict(command_hash=sha256(cmd.encode()).hexdigest(),issue="missing",returncode=127,output_hash="a")
        b=dict(a,output_hash="b")
        self.assertTrue(reordered_first([a],[b]))
        self.assertFalse(reordered_first([a],[a]))
        self.assertFalse(reordered_first([a],[dict(b,returncode=0)]))
        self.assertFalse(reordered_first([a],[b,b]))
        self.assertFalse(reordered_first([dict(a,command_hash="c")],[dict(b,command_hash="c")]))

    def test_repeat_only_first_read_and_use_real_result(self):
        import contextlib
        import io
        cmd='cd /app && pwd && rg -n "useShouldMoveOut|ConversationView" . --glob \'!node_modules\''
        seen=[]
        results=[dict(output=v,returncode=127) for v in ("B","A","C")]
        class Tool:
            def execute(self,action):
                seen.append(action)
                return results[len(seen)-1]
        ev=dict(command_hash=sha256(cmd.encode()).hexdigest(),returncode=127,output_hash=sha256(b"A").hexdigest())
        helper=readonly_environment(Tool,[{},dict(evidence={"calls":[ev]})])
        instance=helper()
        with self.assertRaises(ValueError): helper().execute({"command":"other"})
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIs(instance.execute({"command":cmd}),results[1])
            self.assertIs(instance.execute({"command":"next"}),results[2])
        self.assertEqual([u["command"] for u in seen],[cmd,cmd,"next"])

    def test_different_evidence_is_rejected(self):
        self.assertTrue(same({"key":1,"latency_us":7},{"key":1,"latency_us":9},{"latency_us"}))
        self.assertFalse(same({"key":1,"latency_us":7},{"key":2,"latency_us":7},{"latency_us"}))
        self.request.content=b'{"model":"high"}'
        with self.assertRaises(ValueError):authorize(self.a,self.request)
