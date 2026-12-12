"""Compare complete outbound payloads with and without shadow routing on frozen native prefixes."""

import argparse
import asyncio
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import httpx
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.main import create_app
from app.policy.engine import RoutingEngine
from scripts.effort_plan import ABLATIONS, DEFAULT_STRATEGIES, PROGRESS
from scripts.replay_effort import build_inputs, policy_config, run_policy, timing
from scripts.replay_progress import lines, read


# Historical receipts include tool calls but not the original schema. Use the
# same fixed schema in both members of a comparison, never execute a command.
TOOLS = [{"type": "function", "function": {"name": "bash", "parameters": {
    "type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}}}]


async def capture(batches, config, model, *, shadow):
    wire = []
    settings = config.model_dump(mode="json")
    settings["progress_shadow"] = shadow
    for profile in settings["profiles"]:
        profile.update(base_url="http://offline.invalid/v1", api_key_env="")

    def offline(request):
        assert request.url.host == "offline.invalid"
        assert not any(h.startswith(("x-agent-", "x-router-")) for h in request.headers)
        body = json.loads(request.content)
        updates = [item["reasoning"]["effort"] for item in body.get("input", [])
                   if item.get("type") == "configuration_update"]
        effort = updates[-1] if updates else body.get("reasoning", {}).get("effort", body.get("reasoning_effort"))
        wire.append((sha256(request.content).hexdigest(), effort))
        return httpx.Response(200, json={"id": f"resp_{len(wire)}", "model": body["model"], "status": "completed",
                                         "output": [{"type": "message", "content": [
                                             {"type": "output_text", "text": "mock"}]}]})

    with TemporaryDirectory(prefix="router-shadow-") as temp:
        path, log = Path(temp) / "gateway.yaml", Path(temp) / "routing.jsonl"
        path.write_text(yaml.safe_dump(settings), encoding="utf-8")
        app = create_app(path, log, httpx.MockTransport(offline))
        async with app.router.lifespan_context(app), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://router") as client:
            for samples in batches.values():
                for request, row, delta in samples:
                    retry = delta.attempt + 1 if delta and delta.kind == "format_error" else 1
                    headers = {"X-Session-Id": row["session_id"], "X-Router-Calibration-Id": row["calibration_id"],
                               "X-Agent-Step": str(row["step_index"]), "X-Agent-Attempt": str(retry),
                               "X-Router-Ablation": ",".join(ABLATIONS)}
                    if delta:
                        headers["X-Router-Progress"] = delta.model_dump_json()
                    payload = dict(request.model_dump(exclude_unset=True), model=model, tools=TOOLS,
                                   parallel_tool_calls=False, tool_choice="required")
                    reply = await client.post("/v1/chat/completions", json=payload, headers=headers)
                    assert reply.status_code == 200, reply.status_code
        records = lines(log)
    assert len(records) == len(wire) == sum(map(len, batches.values()))
    assert [r["target_effort"] for r in records] == [v for _, v in wire]
    return wire, records


async def audit_shadow(batches, plan, *, conflicts=None):
    config = policy_config(plan, conflicts)
    expected, _ = await run_policy(RoutingEngine(config, None), batches, PROGRESS)
    active, records = await capture(batches, config, PROGRESS, shadow=False)
    assert [v for _, v in active] == [r["profile"] for r in expected]
    accepted = len(active) - len(batches)
    assert Counter(r["progress_status"] for r in records) == {"initial": len(batches), "accepted": accepted}
    reference = [{k: v for k, v in r["progress_policy"].items() if k != "mode"} for r in records]
    pairs = 0
    for model in DEFAULT_STRATEGIES:
        before, base = await capture(batches, config, model, shadow=False)
        after, logged = await capture(batches, config, model, shadow=True)
        assert before == after
        for a, b, simulated in zip(base, logged, reference, strict=True):
            for field in ("profile", "decision_path", "reason", "recommended_profile", "prev_profile",
                          "switch_blocked_by", "cooldown_remaining", "progress_status", "progress_digest"):
                assert a[field] == b[field], (model, field)
            assert not a.get("progress_policy") and b["progress_policy"] == dict(simulated, mode="shadow")
        pairs += len(before)
    return dict(cases=len(batches), requests=len(active), accepted_per_arm=accepted, identical_pairs=pairs,
                mock_calls=pairs * 2 + len(active), wire_efforts=dict(Counter(v for _, v in active)),
                conflicts=config.progress_conflicts,
                decision_with_progress=timing([r["decision_ms"] + r["progress_ms"] for r in records]),
                pre_send=timing([r["pre_send_ms"] for r in records]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--group", default="native")
    parser.add_argument("--conflicts", action=argparse.BooleanOptionalAction, default=None)
    args = parser.parse_args()
    manifest = read(args.root / "manifest.json")
    if manifest.get("mode") != "effort" or args.group not in manifest["groups"]:
        parser.error("Use a versioned native effort trace")
    batches, _ = build_inputs(args.root, manifest, args.group)
    print(json.dumps(asyncio.run(audit_shadow(batches, manifest, conflicts=args.conflicts))))
