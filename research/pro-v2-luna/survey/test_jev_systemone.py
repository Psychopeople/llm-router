"""Local fixtures. No Jev weights, LiteLLM, SSH, model calls or private traces."""
import copy
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import patch, Mock

from . import jev_systemone as api, jev_systemone_replay as replay


def fixture():
    q={"route":dict(type="choice",instructions="tier?",criteria=dict(low="simple",medium="normal",high="hard"))}
    a=dict(type="choice",choice="medium",confidence=.4,probabilities=dict(low=.1,medium=.7,high=.2))
    response=dict(model=replay.MODEL,usage=dict(input_tokens=9,output_tokens=0),answers=dict(route=a))
    request=dict(state=[dict(role="user",content="original")],questions=q,model="open-jev")
    old=dict(logical=9,processed=8,logits=dict(route=[.1,.7,.2]),scores={"route":a["probabilities"]},
             answers=response["answers"],state_hash=replay.digest(request["state"]),
             question_hash=replay.digest(request["questions"]))
    return request,response,old


class Client(unittest.TestCase):
    def test_loopback_switchyard(self):
        request,response,_=fixture()
        seen=[]
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append((self.path,json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(response).encode())
            def log_message(self,*args):
                pass
        with HTTPServer(("127.0.0.1",0),Handler) as server:
            server.timeout=3
            thread=threading.Thread(target=server.handle_request,daemon=True)
            thread.start()
            svc=api.SystemOne(server.server_port,timeout=3)
            self.assertEqual(svc.switchyard(dict(input=request["state"],questions=request["questions"])),response)
            thread.join(4)
            self.assertFalse(thread.is_alive())
        self.assertEqual(seen,[("/v1/systemone",request)])

    def test_literal_loopback_and_limits(self):
        req,_,_=fixture()
        for args in ({"port":False},{"port":0},{"port":65536},{"port":80,"model":""},
                     {"port":80,"timeout":float("inf")},{"port":80,"timeout":0.0001}):
            with self.assertRaises(ValueError):api.SystemOne(**args)
        with patch.object(api,"HTTPConnection") as transport:
            svc=api.SystemOne(32123)
            for state,q in ((1,req["questions"]),("x",{}),("x",dict(q=dict(type="noul"))),
                            ("x"*(4*1024*1024),req["questions"])):
                with self.assertRaises(ValueError):svc.decide(state,q)
            transport.assert_not_called()
            resp=transport.return_value.getresponse.return_value
            for status,data in ((302,b"{}"),(500,b"{}"),(200,b"x"*(1024*1024+1)),(200,b"{}")):
                resp.status=status
                resp.read.return_value=data
                with self.assertRaises(ValueError):svc.decide(req["state"],req["questions"])
            self.assertEqual(transport.return_value.close.call_count,4)
            transport.assert_called_with("127.0.0.1",32123,timeout=180)

    def test_receipt(self):
        request,response,_=fixture()
        self.assertIs(api.receipt(response,request["questions"]),response)
        for key,value in (("model",None),("usage",{}),("usage.input_tokens",True),
                          ("usage.output_tokens",-1),("usage.inputTokens",9),("answers",{}),
                          ("answers.route.type","score"),("answers.route.choice",["low"]),
                          ("answers.route.choice","high"),("answers.route.probabilities.low",.8),
                          ("answers.route.confidence",float("nan")),("answers.route.confidence",True)):
            bad=copy.deepcopy(response)
            parts=key.split(".")
            target=bad
            for name in parts[:-1]:target=target[name]
            target[parts[-1]]=value
            with self.subTest(key=key),self.assertRaises(ValueError):api.receipt(bad,request["questions"])

    def test_multiline_user_does_not_go_through_summary_parser(self):
        svc=api.SystemOne(32123)
        cw=Mock()
        cw.JOINT={"strong":{"high":"high"}}
        raw="Coding task: keep the literal prefix\nsecond line\n"
        body={"latest_request":raw,"recent_context":"earlier"}
        def call(name, **kwargs):
            if name=="request":
                self.assertEqual(kwargs,body)
                return dict(state=body)
            self.assertEqual(name,"select")
            return dict(tier="strong",default_thinking="high",decision={})
        cw._call.side_effect=call
        with patch.object(svc,"decide",return_value={"answers":{}}) as decide:
            self.assertEqual(svc.codewhale_user(cw,raw,recent_context="earlier")[0],"high")
            decide.assert_called_once_with(body,cw.questions())
            cw.state.assert_not_called()
            for arg in ({"latest_request":None}, {"latest_request":" "}, {"latest_request":raw,"saving":1},
                        {"latest_request":raw,"recent_context":[]}, {"latest_request":raw,"recent_context":None}):
                with self.subTest(arg=arg),self.assertRaises(ValueError):
                    svc.codewhale_user(cw,**arg)
            self.assertEqual(cw._call.call_count,2)
            self.assertEqual(decide.call_count,1)

    def test_codewhale_native_select_and_default(self):
        svc=api.SystemOne(32123)
        cw=Mock()
        cw.JOINT={"strong":{"high":"high"},"fast":{"high":"low","max":"medium"}}
        reply=dict(decision={},tier=None,default_thinking="high")
        cw._call.return_value=reply
        with patch.object(svc,"decide",return_value={"answers":{}}) as decide:
            for saving,level in ((True,"low"),(False,"high")):
                self.assertEqual(svc.codewhale(cw,"x",saving)[0],level)
                cw._call.assert_called_with("select",saving=saving,response=decide.return_value)
            reply.update(decision={"thinking":"max"},tier="fast")
            self.assertEqual(svc.codewhale(cw,"x",False)[0],"medium")
            with self.assertRaises(ValueError):svc.codewhale(cw,"x",1)


class Binding(unittest.TestCase):
    def setUp(self):
        self.request,self.response,self.old=fixture()
        self.scorer=replay.BoundScorer()
        self.record=[dict(id="route",answer_keys=["low","medium","high"])]
        self.scorer.arm(self.old)

    def test_single_use_and_input_binding(self):
        def predict(req):
            logits,counters=self.scorer.score_request(self.record,batch_size=5)
            self.assertEqual(logits,[self.old["logits"]["route"]])
            self.assertEqual(counters["reused_input_tokens"],1)
            return self.response
        host=replay.BoundPredictor(SimpleNamespace(model_name=replay.MODEL,method="fixture",predict=predict),self.scorer)
        for extra in ({"state":"other"},{"model":"other"},{"questions":{}}):
            with self.assertRaises(ValueError):host.predict(self.request|extra)
        self.assertFalse(self.scorer.used)
        self.assertEqual(host.predict(self.request),self.response)
        with self.assertRaises(ValueError):host.predict(self.request)
        with self.assertRaises(ValueError):self.scorer.score_request(self.record,batch_size=5)
        self.assertEqual(host.finish()["request"],self.request)
        with self.assertRaises(ValueError):host.finish()

    def test_rust_checks_receive_unchanged_client_body(self):
        from .cw_native import contract_wire as cw
        item=dict(arm="dual",request_id="x",request=self.request,request_sha256=replay.digest(self.request),
                  response={**self.response,"server_timing":1.25})
        def validate(protocol,pairs):
            self.assertEqual(protocol,{"mode":"protocol"})
            self.assertEqual(pairs[0]["response"]["server_timing"],1.25)
            return [dict(request_valid=True,response=dict(full=True,usage_complete=True,
                                                           checks={"thinking":{"valid":True}}))]
        with patch.object(cw.up,"compiler",return_value="mock"),patch.object(cw,"validator") as validator:
            validator.return_value.__enter__.return_value=validate
            replay.rust_checks([item])
        self.assertEqual(item["cw_valid"],1)
        self.assertNotIn("request",item)
        self.assertEqual(item["response"],self.response)

    def test_order_of_options_is_significant(self):
        with self.assertRaises(ValueError):self.scorer.arm(self.old)
        self.record[0]["answer_keys"].reverse()
        with self.assertRaises(ValueError):self.scorer.score_request(self.record,batch_size=5)

    def test_validate_refuses_mutated_call(self):
        src=dict(arm="classifier",index=1,step=1,attempt=1,effort="medium")
        event=dict(**src,key="first",choice=dict(judge=self.old,session="s"))
        item=dict(**src,request_id="first",session="s",trace_sha256="t",node=0,cw_valid=None,
                  response=self.response,tier=None,request_sha256=replay.digest(self.request),
                  judge_sha256=replay.judgement_hash(self.old))
        def validate(items,final=False):
            return replay.validate(items,[event],{0:[1]},{"s":"t"},final)
        self.assertEqual(replay.stats(validate([item]))["classifier"]["different"],0)
        for extra in ({"effort":"low"},{"request_id":"bad"},{"trace_sha256":"other"},{"session":"x"},
                      {"request":{}},{"tier":"SIMPLE"},{"step":2},{"judge_sha256":"x"},{"request_sha256":"?"},
                      {"response":self.response|{"usage":dict(input_tokens=9,output_tokens=1)}}):
            with self.assertRaises(ValueError):validate([item|extra])
        with self.assertRaises(ValueError):validate([item,item])
        with self.assertRaisesRegex(ValueError,"missing"):validate([],True)
        with self.assertRaisesRegex(ValueError,"frozen"):validate([item],True)

class NativeHTTP(unittest.TestCase):
    def test_worker_notice_does_not_corrupt_binary_protocol(self):
        from contextlib import redirect_stderr, redirect_stdout
        import gzip,io,json
        out,err = io.StringIO(),io.StringIO()
        def noisy(payload):
            print("The library is running for the first time")
            return payload
        with patch.object(replay,"worker",noisy),redirect_stderr(err),redirect_stdout(out):
            compressed = replay.encode_worker({"ok":True})
        self.assertEqual(out.getvalue(),"")
        self.assertIn("first time",err.getvalue())
        self.assertEqual(json.loads(gzip.decompress(compressed)),{"ok":True})

    def test_transport_control_keeps_original_billing_and_decision(self):
        from . import native_http as combo
        old = dict(state_hash="old",question_hash="q")
        new = dict(old,state_hash="native")
        event = dict(key="k",index=1,arm="classifier",effort="high",choice=dict(judge=old))
        row = dict(index=1,request_id="k",eligible=1,native="low",summary="high",native_hash="native")
        scores = {"k":{"native":new}}
        controls,selected = combo.targets([row,{"eligible":0}],scores,[event])
        self.assertEqual(selected,{"k":row})
        self.assertEqual(event["effort"],"high")
        self.assertIs(event["choice"]["judge"],old)
        self.assertIs(controls[0]["choice"]["judge"],new)
        self.assertEqual(controls[0]["effort"],"low")
        for mod in (dict(index=4),dict(summary="medium"),dict(native_hash="old"),dict(arm="saving")):
            with self.subTest(change=mod),self.assertRaises(ValueError):
                combo.targets([row|mod],scores,[event])
        with self.assertRaises(ValueError):
            combo.targets([row,row],scores,[event])

    def test_codewhale_credit_only_from_matching_dual_opening(self):
        from . import native_http as combo
        old = dict(question_hash="q")
        scores = {"d":{"native":dict(old,state_hash="h")}}
        first = dict(key="d",index=4,arm="dual",effort="high",choice=dict(judge=old))
        second = dict(first,key="s",arm="saving",effort="low")
        row = dict(source_id="d",request_id="s",arm="saving",index=4,eligible=1,
                   native="medium",summary="low",native_hash="h")
        combo.targets([row],scores,[first,second])
        for change in (dict(index=2),dict(arm="saving")):
            with self.assertRaises(ValueError):
                combo.targets([row],scores,[first|change,second])

    def test_input_change_stays_separate_from_transport_change(self):
        from . import native_http as combo
        src = dict(native="medium",summary="low",different=1,native_hash="h")
        item = dict(request_id="k",state_sha256="h",arm="complexity",index=4,step=1,
                    question_sha256="q",trace_sha256="t",request_sha256="z",actual="medium",native="medium",
                    model="m",cw_valid=None,input_tokens=12,probability_gap=1e-8,confidence_gap=1e-7,
                    different=0,answer_changes=0)
        def validate(rows):
            return combo.compare(rows,{"k":src},{"k":12})
        csvrow = validate([item])[0]
        self.assertEqual([csvrow[k] for k in ("formal","local","http","input_changed","http_changed","continuations")],
                         ["low","medium","medium",1,0,12])
        for rows in ([],[item,item]):
            with self.assertRaises(ValueError):
                validate(rows)
        for mod in (dict(probability_gap=.1),dict(confidence_gap=float("nan")),dict(actual="low"),
                    dict(native="low"),dict(state_sha256="n"),dict(answer_changes=1)):
            with self.subTest(change=mod),self.assertRaises(ValueError):
                validate([item|mod])
