import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

from .api import Group
from .session import Session, episode_feedback
from .test_session import LIMITS, perform


def test_http_callbacks_stage_and_constraint(tmp_path):
    posted = []
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            posted.append((self.path, self.headers["Idempotency-Key"], body))
            response = {"/stage":{"stage":"read"}, "/decide":{"effort":"high", "probabilities":{"raw":1.0}},
                        "/apply":{"effort":"low", "metadata":{"reason":"gate"}}}.get(self.path, {})
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(response).encode())

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, args=(.02,), daemon=True)
        thread.start()
        try:
            url = dict(url=f"http://127.0.0.1:{server.server_port}")
            group = Group(dict(group="arm", mode="external_stage", router=url, constraint=url, feedback="both"))
            session = Session(group, tmp_path, "example", "sess", "iid", "task", LIMITS)
            perform(session, 1, "incomplete")
            assert perform(session, 2)["reused"]
            for _ in range(2):
                episode_feedback(group, tmp_path, "iid", session.ids, dict(issue="iid", arm="arm",
                                 grade_id="job", outcome="failed", resolved=False), .02, 26)
        finally:
            server.shutdown()
            thread.join(2)
    assert [p for p, *_ in posted] == ["/stage", "/decide", "/apply", "/on_request_complete",
                                       "/stage", "/apply", "/on_request_complete", "/on_episode_complete"]
    for path, key, body in posted:
        if path.startswith("/on_"):
            assert body["event_id"] == key
        if path == "/on_request_complete":
            assert body["decision"]["effort"] == "high"
            assert body["response"]["gateway"]["wire_effort"] == "low"
            assert "resolved" not in body["state"]
    assert len(set(k for _, k, _ in posted)) == len(posted)
