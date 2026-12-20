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

class WindowTest(unittest.TestCase):
    def test_expand_only_to_the_boundary_call(self):
        from .direct_windows import describe,stats
        history=[dict(role="system"),dict(role="user",content="issue")]
        native=[dict(role="user",content=[dict(type="text",text="issue")])]
        def batch(keys):
            history.append(dict(role="assistant",tool_calls=[{"id":k} for k in keys]))
            native.append(dict(role="assistant",content=[{"id":k} for k in keys]))
            for k in keys:
                history.append(dict(role="tool",tool_call_id=k))
                native.append(dict(role="user",content=[{"tool_call_id":k}]))
        opening=describe(history,native)
        self.assertEqual((opening["available"],opening["retained"]),(1,1))
        batch(["old"])
        batch(["a","b"])
        for i in range(4):batch([str(i)])
        # Counting ten would discard the assistant that issued both a and b.
        window=native[:1]+native[3:]
        observed=describe(history,window)
        self.assertEqual(observed,dict(available=14,retained=12,extended=1,dropped=2,
                                       retained_tools=6,available_tools=7))
        self.assertEqual(stats([dict(index=0,**r) for r in (opening,observed)]),
                         dict(n=2,dropped=1,affected=1,extended=1,overlap=1,max_extra=1,
                              max_window=12,max_available=14))
        with self.assertRaisesRegex(ValueError,"boundary"):describe(history,native)
        window[2]["content"][0]["tool_call_id"]="old"
        with self.assertRaisesRegex(ValueError,"unpaired"):describe(history,window)
        window[0]["content"][0]["text"]="other task"
        with self.assertRaisesRegex(ValueError,"different task"):describe(history,window)
