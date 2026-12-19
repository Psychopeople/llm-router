from copy import deepcopy
import unittest
from .stage_replay import projected,stats,validate


class StageReplayTest(unittest.TestCase):
    def test_remove_only_the_status_for_composite_tool_batch(self):
        msgs=[dict(role="system",content="do not change"),dict(role="user",content="fix"),
              dict(role="assistant",content="a",tool_calls=[dict(id="1"),dict(id="2")]),
              dict(role="tool",content='{"returncode":2,"output":"still running"}',tool_call_id="1"),
              dict(role="tool",content='{"output_head":"first","output_tail":"last"}',
                   tool_call_id="2",extra=dict(returncode=-1,other="y"))]
        src=deepcopy(msgs)
        out,codes=projected(msgs)
        self.assertEqual(msgs,src)
        self.assertEqual(codes,[2,-1])
        self.assertEqual(out[:3],msgs[:3])
        self.assertEqual(out[3],dict(role="tool",content="still running",tool_call_id="1"))
        self.assertEqual(out[4],dict(role="tool",content="first\nlast\n",tool_call_id="2",extra=dict(other="y")))

    def test_unknown_and_nested_status(self):
        old=dict(role="tool",content="echo exit 1",tool_call_id="one")
        self.assertEqual(projected([old]),([old],[]))
        with self.assertRaises(ValueError):
            projected([dict(role="tool",content=dict(returncode=0,output='{"returncode":1}'))])

    def test_match_ids_and_do_not_confuse_scores_with_efforts(self):
        shared=dict(index=0,step=2,attempt=1,effort="medium")
        c=dict(input_sha256="i",session="s",reason="dimensions",diagnostics=dict(signed_score=0,severity=1),
               evidence=dict(kind="tools",calls=[dict(returncode=2),dict(returncode=0)]))
        e=dict(**shared,key="k",arm="stage",choice=c)
        row=dict(**shared,request_id="k",input_sha256="i",session="s",reason="dimensions",trace_sha256="h",
                 score=0,severity=1,plain_score=.1,plain_severity=0,plain_effort="medium",score_changed=1,
                 severity_changed=1,effort_changed=0,current_tools=2,current_nonzero=1)
        x=stats(validate([row],[e],{"s":"h"},True))
        self.assertEqual((x["different"],x["score"],x["multiple"],x["nonzero"]),(0,1,1,1))
        for rows in ([],[row,row],[dict(row,effort_changed=1)],[dict(row,trace_sha256="x")]):
            with self.assertRaises(ValueError):validate(rows,[e],{"s":"h"},True)
