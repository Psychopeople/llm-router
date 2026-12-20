"""No LiteLLM or model required. See --probe for real upstream boundary tests."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
import unittest

from . import lite_sessions as s
from . import lite_session_router as hooks


class StubRouter:
    def __init__(self):
        self.seen = []

    async def async_pre_routing_hook(self, name, fields, messages, call_type):
        self.seen.append((name, deepcopy(fields), deepcopy(messages), call_type))
        fields.clear()
        messages.clear()
        return SimpleNamespace(model="luna-high", routing_decision=dict(cause=s.PIN))


def fixtures():
    rows = []
    transport = []
    for pos, (step, attempt, actual) in enumerate(((1,1,"low"),(2,1,"medium"),(2,2,"medium"))):
        base = dict(index=6, session="s", request_id=str(pos), step=step, attempt=attempt,
                    messages_sha256=str(pos)*64, trace_sha256="a"*64)
        transport.append(dict(**base, arm="complexity", effort=actual))
        causes = dict(every=s.CLASSIFY, anonymous=s.CLASSIFY, turn=s.TURN, affinity=s.PIN)
        if pos!=1:
            causes = {k: s.RETRY if attempt>1 else s.CLASSIFY for k in s.MODES}
        rows.append(dict(**base, formal=actual, native="medium", source_id="0",
                         native_hash=None if attempt>1 else "b"*64,
                         question_hash=None if attempt>1 else "c"*64, **causes))
    openings = [dict(index=6, arm="complexity", request_id="0", native="medium", native_hash="b"*64,
                     question_hash="c"*64, trace="a"*64, calls=2, same_as_opening=2, matched=2, matched_changes=1,
                     retry=1, matched_levels=1, state_chain=s.digest(["b"*64]*2))]
    return rows, openings, transport


class SessionPins(unittest.TestCase):
    def test_session_only_reaches_router(self):
        fields = dict(metadata=dict(case="ab"), tools=[{"name":"bash"}])
        messages = [dict(role="user", content="sample")]
        before = deepcopy((fields, messages))
        router = StubRouter()
        self.assertEqual(asyncio.run(hooks.route(router, messages, fields, "turn-1")), ("high", s.PIN))
        asyncio.run(hooks.route(router, messages, fields, None))
        self.assertEqual((fields, messages), before)
        self.assertEqual(router.seen[0][1]["metadata"], dict(case="ab", session_id="turn-1"))
        self.assertEqual(router.seen[1], ("complexity", fields, messages, "acompletion"))

    def test_no_conflicting_ids_or_efforts(self):
        router = StubRouter()
        for fields, ident in [({"metadata":{"session_id":"old"}}, "x"),
                              ({"litellm_metadata":{"session_id":"old"}}, "x"),
                              ({"metadata":{"litellm_session_id_generated":True}}, "x"),
                              ({"reasoning_effort":"low"}, "x"), ({"reasoning":{}}, "x"), ({}, " ")]:
            with self.assertRaises(ValueError):
                asyncio.run(hooks.route(router, [], fields, ident))
        self.assertFalse(router.seen)
        with self.assertRaises(ValueError):
            hooks.build("my_own_rule", object())

    def test_combines_real_http_client_with_mode_and_bound_endpoint(self):
        from unittest.mock import patch
        from .jev_systemone import SystemOne
        lite = SystemOne(9191,"custom-jev",timeout=12.125).litellm()
        with self.assertRaisesRegex(ValueError,"closed"):
            hooks.from_service("user_turn", lite)
        lite.client = object()
        with patch.object(hooks, "build") as mocked:
            self.assertIs(hooks.from_service("user_turn", lite), mocked.return_value)
            mocked.assert_called_once_with("user_turn", lite.client, model="custom-jev", timeout_ms=12125)
        for opts in (dict(model=""),dict(timeout_ms=True),dict(timeout_ms=-1)):
            with self.subTest(opts=opts),self.assertRaises(ValueError):
                hooks.build("user_turn", lite.client, **opts)

    def test_refuse_silent_classifier_fallback(self):
        from unittest.mock import AsyncMock
        router = SimpleNamespace(async_pre_routing_hook=AsyncMock())
        for reason in (None, "jev_unavailable", "default", ""):
            router.async_pre_routing_hook.return_value=SimpleNamespace(
                model="luna-high",routing_decision={"cause":reason})
            with self.subTest(reason=reason),self.assertRaises(ValueError):
                asyncio.run(hooks.route(router,[],{},"session-1"))

    def test_counts_exclude_retry(self):
        rows, op, wire = fixtures()
        actual = s.validate(list(reversed(rows)), op, wire)
        self.assertEqual(actual, rows)
        self.assertEqual(s.stats(actual), dict(tasks=1, requests=3, retries=1, changes=1,
                                              every=2, anonymous=2, turn=1, affinity=1))
        self.assertNotIn("changes", s.summary(actual, True))

    def test_export_independent_join(self):
        from unittest.mock import patch
        from . import verify_export as public
        rows, op, wire = fixtures()
        steps = [dict(w, kind=k, judge_question="c"*64) for w,k in zip(wire, ("opening","tool","retry"))]
        groups = {("complexity",6):steps}
        details = {"lite_sessions":s.stats(rows)}
        tables = dict(lite_transport=wire, native_inputs=op, lite_sessions=rows)
        with patch.object(public, "rows", side_effect=lambda folder, name:tables[name]):
            public.pin_effects(None, groups, details)
            for obj, k in [(op[0],"state_chain"),(wire[0],"messages_sha256"),
                           (rows[1],"affinity"),(rows[1],"session"),(details["lite_sessions"],"every")]:
                original = obj[k]
                obj[k] = "corrupt"
                with self.assertRaisesRegex(ValueError, "LiteLLM"):
                    public.pin_effects(None, groups, details)
                obj[k] = original

    def test_detect_replaced_choice_or_evidence(self):
        for p, k, v in [(0,"turn",s.TURN), (1,"affinity",s.CLASSIFY), (2,"every",s.CLASSIFY),
                        (1,"question_hash","1"*64), (0,"trace_sha256","x"), (0,"native","low"),
                        (2,"request_id","1"), (1,"formal","high"), (0,"source_id","1"), (2,"native_hash","b"*64),
                        (0,"session","other"), (1,"native_hash","d"*64), (1,"messages_sha256","z"*64)]:
            with self.subTest(k=k):
                rows, op, wire = fixtures()
                rows[p][k] = v
                with self.assertRaises(ValueError):
                    s.validate(rows, op, wire)
        for k, v in [("retry",0), ("matched_changes",0), ("calls",3), ("state_chain","a"*64),
                     ("same_as_opening",1), ("matched_levels",2)]:
            rows, op, wire = fixtures()
            op[0][k] = v
            with self.assertRaises(ValueError):
                s.validate(rows, op, wire)


if __name__=="__main__":
    unittest.main()
