"""Use in-memory transport records. No network access or LiteLLM needed."""
from copy import deepcopy
import unittest
from .lite_trace import compare, validate


class NativeBodyTest(unittest.TestCase):
    def setUp(self):
        self.tools=[dict(type="function",function=dict(name="bash",description="test",parameters={"type":"object"}))]
        def call(i):return dict(id=str(i),function=dict(name="bash",arguments='{"command":"echo '+str(i)+'"}'))
        self.prepared=[dict(role="system",content="s"),dict(role="user",content="u"),
                       dict(role="assistant",content="",tool_calls=[call(1),call(2)]),
                       dict(role="tool",tool_call_id="1",content="a"),dict(role="tool",tool_call_id="2",content="b")]
        items=[dict(role=m["role"],type="message",content=[dict(type="input_text",text=m["content"])])
               for m in self.prepared[:2]]
        items.extend(dict(type="function_call",call_id=str(i),**call(i)["function"]) for i in [1,2])
        items.extend(dict(type="function_call_output",call_id=str(i),output=[dict(type="input_text",text=s)])
                     for i,s in [(1,"a"),(2,"b")])
        self.raw=dict(model="gpt-6-luna",max_output_tokens=16384,reasoning=dict(effort="low"),
                      tools=[dict(type="function",strict=None,**self.tools[0]["function"])],input=items)
        self.via=deepcopy(self.raw)
        self.via.update(stream=False)
        self.logical=dict(model="low",messages=deepcopy(self.prepared),max_completion_tokens=16384,
                          tools=deepcopy(self.tools))
    def check(self):
        return compare(self.raw,self.via,self.prepared,self.tools,"low",self.logical)

    def test_no_lost_events_and_non_streaming(self):
        row=self.check()
        self.assertEqual((row["calls"],row["results"],row["stream_field_added"]),(2,2,True))
        self.assertNotEqual(row["alias_sha256"],row["direct_sha256"])

    def test_detect_lost_result_even_if_both_routes_agree(self):
        for b in [self.raw,self.via]:b["input"].pop()
        with self.assertRaises(ValueError):self.check()

    def test_tampered_fields_are_not_canonicalized_away(self):
        for path,x in [(("stream",),True),(("reasoning","effort"),"high"),(("input",0,"content",0,"text"),"changed"),
                       (("input",4,"call_id"),"wrong"),(("tools",0,"name"),"test"),(("max_output_tokens",),4)]:
            item=self.via=deepcopy(self.raw)
            for k in path[:-1]:item=item[k]
            item[path[-1]]=x
            with self.assertRaises(ValueError):self.check()
        self.via=deepcopy(self.raw)
        self.logical["messages"][2]["tool_calls"].reverse()
        with self.assertRaises(ValueError):self.check()

    def test_signed_cohort_uses_the_identical_trace_and_request(self):
        trace="0"*64
        args=dict(arm="alias",index=2,step=1,attempt=1,effort="low")
        e=dict(key="request",choice=dict(session="task"),**args)
        proof=dict(request_id=e["key"],alias="luna-low",session="task",trace_sha256=trace,**args,**self.check())
        self.assertEqual(validate([proof],[e],{"task":trace},True),[proof])
        for rows in ([proof,proof],[],[dict(proof,trace_sha256="1"*64)],[dict(proof,effort="high")]):
            with self.assertRaises(ValueError):validate(rows,[e],{"task":trace},True)
