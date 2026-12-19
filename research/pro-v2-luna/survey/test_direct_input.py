from types import SimpleNamespace
import unittest
from .direct_input import direct,size_of,stats


class InputTest(unittest.TestCase):
    def test_structured_state_passes_to_the_decision_backend(self):
        history=[{"role":"system","content":"private"},{"role":"user","content":"ticket"}]
        state=[{"role":"user","content":[{"type":"text","text":"ticket"}]}]
        questions={"route":{"type":"choice","criteria":{"low":"easy","high":"hard"}}}
        def upstream(msgs,mode,answer):
            self.assertIs(msgs,history)
            self.assertEqual(mode,"classifier")
            return answer({"input":state,"questions":questions})
        def choose(received,q):
            self.assertIs(received,state)
            self.assertIs(questions,q)
            return "selected"
        self.assertEqual(direct(history,choose,SimpleNamespace(libsy=upstream)),"selected")

    def test_limits_include_json_escaping_and_full_request(self):
        self.assertTrue(size_of("t"*11998,{}, "f"*32)["fits"])
        self.assertFalse(size_of("t"*11999,{}, "f"*32)["fits"])
        self.assertFalse(size_of("中"*2000,{}, "f"*32)["fits"])
        self.assertFalse(size_of("t",{"route":"x"*20000},"a"*32)["fits"])

    def test_no_silent_fallback(self):
        for val in ("short",[],{}):
            def upstream(msgs,mode,answer):
                return answer({"input":val,"questions":{"route":{}}})
            with self.assertRaises(ValueError):
                direct([],None,SimpleNamespace(libsy=upstream))

    def test_statistics_only_from_matched_ids(self):
        ev=dict(arm="classifier",index=1,key="x",choice=dict(state_sha256="s",judge=dict(question_hash="q")))
        row=dict(index=1,request_id="x",summary_hash="s",question_hash="q",kind="tools",native_fits=0,omitted_tool_details=2)
        out=stats([row],[ev])
        self.assertEqual((out["over"],out["omitted_batches"],out["omitted_calls"]),(1,1,2))
        for rows in ([],[row,row],[dict(row,question_hash="y")]):
            with self.assertRaises(ValueError):stats(rows,[ev])
