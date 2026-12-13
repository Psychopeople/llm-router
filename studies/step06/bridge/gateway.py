"""Use the frozen Step06 gateway. Observe the actual upstream request outside the prompt."""
from collections import OrderedDict
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import asdict
import json
from pathlib import Path

from .api import digest


def wire_details(data):
    items = data.get("input", [])
    base = data.get("reasoning", {}).get("effort")
    changes = [{"index": i, "effort": item["reasoning"]["effort"]}
               for i, item in enumerate(items) if isinstance(item, dict)
               and item.get("type") == "configuration_update"]
    return dict(wire_effort=changes[-1]["effort"] if changes else base, baseline_effort=base,
                updates=changes, prompt_cache_key=data.get("prompt_cache_key"),
                wire_model=data.get("model"))


def instrument(config, directory, experiment_hash, *, transport=None):
    from app.main import create_app
    from fastapi import HTTPException
    app = create_app(config, directory / "routing.jsonl", transport)
    receipts = OrderedDict()
    wire = ContextVar("wire", default=None)
    original_lifespan = app.router.lifespan_context

    async def sent(request):
        wire.set(wire_details(json.loads(request.content)))

    @asynccontextmanager
    async def lifespan(server):
        async with original_lifespan(server):
            server.state.upstream.event_hooks["request"].append(sent)
            logger = server.state.audit
            original = logger.record

            async def record(audit, status_code):
                info = wire.get()
                wire.set(None)
                await original(audit, status_code)
                if not audit.calibration_id or not audit.session_id:
                    return
                committed = server.state.sessions.peek(audit.session_id)
                delivered = status_code == 200 and committed.last_attempt_id == audit.calibration_id
                status = ("incomplete" if committed.pending_progress_step is not None else "completed"
                          ) if delivered else "unconfirmed" if status_code == 200 else "failed"
                row = dict(asdict(audit), **(info or {}), status_code=status_code, status=status,
                           committed_effort=committed.prev_profile_id,
                           committed_updates=committed.effort_transitions,
                           committed_cooldown=committed.cooldown_remaining)
                row.pop("started")
                receipts[audit.session_id, audit.calibration_id] = row
                if len(receipts) > 8192:
                    receipts.popitem(last=False)
                with (directory / "receipts.jsonl").open("a", encoding="utf8") as out:
                    out.write(json.dumps(row, ensure_ascii=True) + "\n")

            logger.record = record
            yield

    app.router.lifespan_context = lifespan

    @app.get("/step06/identity")
    def identity():
        return {"experiment_hash": experiment_hash}

    @app.get("/step06/receipt/{session}/{request_id}")
    async def receipt(session: str, request_id: str):
        if (session, request_id) not in receipts:
            raise HTTPException(404, "Receipt not available")
        return receipts[session, request_id]
    return app


def serve(spec, port):
    import uvicorn
    import yaml
    from native.gateway import prepare
    home = Path.cwd()
    prepare(home)  # before importing any app module
    from scripts.run_calibration import plan_for
    from live.design import CONFIG, GROUP
    plan, cfg = plan_for(home.name, mode="effort", strategies=[GROUP], progress_version="v2",
                         cases={c["issue"]: "unused.py" for c in spec["cases"]})
    if plan["config_sha256"] != CONFIG or plan["public_targets"] or plan["model"] != "gpt-6-luna":
        raise ValueError("Expected the pinned native baseline")
    for profile in cfg["profiles"]:
        profile["use_configuration_update"] = spec["groups"][0].get("configuration_update", True)
    plan["bridge"] = {"spec": digest(spec), "gateway": digest(cfg)}
    path = home / "manifest.json"
    if path.exists() and json.loads(path.read_text()) != plan:
        raise ValueError("Refusing to reuse a changed manifest")
    path.write_text(json.dumps(plan), encoding="utf8")
    logs = home / "fleet"
    logs.mkdir(exist_ok=True)
    config = logs / "profiles.yaml"
    config.write_text(yaml.safe_dump(cfg), encoding="utf8")
    uvicorn.run(instrument(config, logs, digest(plan)), host="127.0.0.1", port=port, access_log=False)
