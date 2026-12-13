"""Offline end-to-end retry checks. Run with the isolated patched gateway's Python."""
from dataclasses import asdict
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import httpx
import yaml
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path.cwd() / "code"))
from app.main import create_app
from app.progress import ProgressDelta
from scripts.run_calibration import plan_for


def check(folder):
    _, cfg = plan_for("sync-check", mode="effort", strategies=["auto-progress"],
                      progress_version="v2", cases={"pytest-dev__pytest-7432": "unused.py"})
    for p in cfg["profiles"]:
        p.update(api_key_env="SYNC_CHECK", base_url="https://offline.invalid")
    os.environ["SYNC_CHECK"] = "offline"
    config = folder / "profiles.yaml"
    config.write_text(yaml.safe_dump(cfg))
    log = folder / "audit.jsonl"
    replies = iter(["incomplete", "incomplete", "completed", "incomplete", "completed",
                    "completed", "failed", "incomplete", "completed"])

    def respond(request):
        status = next(replies)
        return httpx.Response(200, json={"status": status, "id": "resp_offline", "output": []})

    session = "a" * 32
    app = create_app(config, log, httpx.MockTransport(respond))
    with TestClient(app) as client:
        def send(i, step, attempt, prior=None, *, wrong=False):
            ident = f"{i:032x}"
            headers = {"X-Session-Id": session, "X-Router-Calibration-Id": ident,
                       "X-Agent-Step": str(step), "X-Agent-Attempt": str(attempt)}
            if prior:
                last_step, last_attempt, kind = prior
                delta = ProgressDelta(
                    session=session, calibration_id="9"*32 if wrong else f"{i-1:032x}",
                    step=last_step, attempt=last_attempt, next_id=ident, kind=kind,
                    version="b"*64, previous_version="b"*64, revision=0, tested_version=None,
                    environment_id="c"*64, phase="blocked", progress="unknown",
                    tests="unknown", targets="unknown", steps_without_progress=0,
                    covered=0, new_failures=None, fixed=None)
                headers["X-Router-Progress"] = delta.header()
            res = client.post("/v1/chat/completions", headers=headers, json={
                "model": "auto-progress", "messages": [{"role": "user", "content": "Check"}]})
            assert res.status_code == (502 if i == 7 else 200), res.status_code
            return app.state.sessions.peek(session)

        assert send(1, 1, 1).step_index == 0
        assert send(2, 1, 2, (1, 1, "format_error")).last_attempt_index == 2
        first = send(3, 1, 3, (1, 2, "format_error"))
        assert first.step_index == 1 and first.pending_progress_step is None
        retry = send(4, 2, 1, (1, 3, "observation"))
        changed = {k for k, v in asdict(first).items() if v != asdict(retry)[k]}
        assert changed <= {"progress", "pending_progress_step", "last_attempt_id", "last_attempt_index"}
        assert retry.pending_progress_step == 2
        assert send(5, 2, 2, (2, 1, "format_error")).step_index == 2
        done = send(6, 3, 1, (2, 2, "observation"))
        assert send(7, 4, 1, (3, 1, "observation")) == done
        session = "e"*32
        send(8, 1, 1)
        send(9, 1, 2, (1, 1, "format_error"), wrong=True)
    statuses = [json.loads(s)["progress_status"] for s in log.read_text().splitlines()]
    assert statuses == ["initial"] + ["accepted"] * 6 + ["initial", "unmatched"], statuses
    print("PASS: initial and mid-session retries, state isolation, upstream failure, ID mismatch")


if __name__ == "__main__":
    with TemporaryDirectory() as name:
        check(Path(name))
