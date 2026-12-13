"""Check the previous 5x3 ledger against the patched ASGI gateway without real model calls."""
from collections import Counter
import sys
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from check_sync import ProgressDelta, TestClient, create_app, httpx, os, plan_for, yaml


def rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]


def replay(snapshot, out):
    plan, config = plan_for("offline", mode="effort", strategies=["auto-progress"],
                            progress_version="v2", cases={"pytest-dev__pytest-7432": "unused.py"})
    assert all(v["upstream_api"] == "responses" for v in plan["profiles"].values())
    for profile in config["profiles"]:
        profile.update(api_key_env="SYNC_CHECK", base_url="https://offline.invalid")
    os.environ["SYNC_CHECK"] = "offline"
    cfg = out / "settings.yaml"
    cfg.write_text(yaml.safe_dump(config), encoding="utf8")
    trace = out / "routing.jsonl"
    old = {v["calibration_id"]: v for v in rows(snapshot / "deepswe/fleet/routing.jsonl")}
    events = []
    for path in sorted(snapshot.glob("*/runs/*/*/progress.jsonl")):
        prev = None
        for fact, attempt in zip(rows(path), rows(path.parent / "attempts.jsonl"), strict=True):
            key = fact["calibration_id"]
            assert key == attempt["calibration_id"] and attempt["finish"] in ("length", "tool_calls")
            headers = {"X-Session-Id": fact["session"], "X-Router-Calibration-Id": key,
                       "X-Agent-Step": str(fact["step"]), "X-Agent-Attempt": str(fact["attempt"])}
            if prev:
                headers["X-Router-Progress"] = ProgressDelta.for_request(prev, key, targets_declared=False).header()
            events.append((key, attempt["finish"], headers, "initial" if not prev else "accepted"))
            prev = fact
    assert len(events) == len(old) == 167
    replies = iter(events)

    def mock(request):
        key, finish, _, _ = next(replies)
        return httpx.Response(200, json={"id": "resp_" + key, "output": [],
                                         "status": "incomplete" if finish == "length" else "completed"})

    with TestClient(create_app(cfg, trace, httpx.MockTransport(mock))) as client:
        for _, _, headers, _ in events:
            response = client.post("/v1/chat/completions", headers=headers, json={
                "model": "auto-progress", "messages": [{"role": "user", "content": "Check"}]})
            assert response.status_code == 200
    changes = Counter()
    for new, (key, _, _, expected) in zip(rows(trace), events, strict=True):
        assert new["calibration_id"] == key and new["progress_status"] == expected
        prev = old.pop(key)
        changes[prev["progress_status"], expected] += 1
        if prev["progress_status"] == "accepted":
            assert prev["progress_digest"] == new["progress_digest"]
    assert not old
    print(changes)


if __name__ == "__main__":
    with TemporaryDirectory() as name:
        replay(Path(sys.argv[1]), Path(name))
