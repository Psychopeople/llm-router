from dataclasses import asdict
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import pytest

from .api import EFFORTS, Group, RouterState, RouterDecision, request_headers


def state(i=1, phase=None):
    return RouterState("study", "g", "sess", "issue", i, 1, f"key-{i}", "problem",
                       [{"role": "user", "content": "problem"}], [], [], [], [], [],
                       {"phase": phase} if phase else None, None, None, {}, .1, 31-i, 1800, [{}]*(i-1))


def external(mode="step", **kw):
    return Group(dict(group="g", mode="external_" + mode, router={"factory": __package__ + ".mock:Cycle"}, **kw))


def test_modes():
    for e in EFFORTS:
        fixed = Group(dict(group="g", mode="fixed_" + e)).session()
        assert fixed.select(state())["forced"] == e
    auto = Group(dict(group="g", mode="auto_progress")).session()
    assert not auto.select(state())["forced"]
    for mode, expected in (("step", ["low","medium","high","low"]), ("task", ["low"]*4),
                           ("stage", ["low","medium","medium","low"])):
        group = external(mode)
        session = group.session()
        selections = [session.select(state(i, phase)) for i, phase in enumerate((None, "a", "a", "b"), 1)]
        assert [s["forced"] for s in selections] == expected
        assert not group.session().select(state())["reused"]
    with pytest.raises(ValueError):
        RouterDecision("ultra")
    with pytest.raises(ValueError):
        RouterDecision("high", {"low": 1, "high": .3})


def test_mutation_and_constraints():
    class Mutating:
        def decide(self, state):
            state.messages.clear()
            return {"effort":"high", "metadata":{"raw":"custom"}}
    group = external(constraint={"factory":__package__ + ".mock:KeepPrevious"})
    group.router = Mutating()
    src = RouterState(**dict(asdict(state()), previous_effort="low"))
    row = group.session().select(src)
    assert src.messages and row["decision"]["effort"] == "high" and row["forced"] == "low"
    assert request_headers(row, group.config, {"X-Router-Ablation":"no_slow_path"}) == {"X-Force-Profile":"low"}


def test_http():
    requests = []
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"effort":"low"}')
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.handle_request, daemon=True)
        thread.start()
        group = Group(dict(group="g", mode="external_step", router={"url":f"http://127.0.0.1:{server.server_port}"}))
        assert group.session().select(state())["forced"] == "low"
        thread.join(2)
    assert requests == [("/decide", asdict(state()))]
