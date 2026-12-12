"""Optional offline check for the two reviewed native calibration traces.

Execute only the pinned actions in the pinned, disposable --network=none images.
Reuse the original model prefixes and store the new evidence in a *different* run.
Requires the separate SWE venv. Does not construct a model or open any evaluator file.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.progress_recorder import append
from scripts.progress_tracker import observation_facts
from scripts.replay_progress import lines, read, replay
from scripts.run_swebench_suite import write_json


# sha256(canonical command sequence), sha256(original container image)
PINNED = {
    "astropy__astropy-12907": ("f11be1d7ebaddd60eb3f5afa1542dd79126f05d30a0734cf763b33ff070594da",
                              "e082963099ed7d5a5f75a0be46e338be36faae33b2cba5289a9ddbd505997f1f"),
    "astropy__astropy-13033": ("a2b81f0be5dff8d47eec667cdc34cd6e231e64f7d553d454270f5b5d599da85c",
                              "22f4f193fbf69d61c59e285494be18041934f8b528190dfe8c6c0d8051d8d6de"),
}


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def reviewed(source, iid):
    directory = source / "native" / iid
    messages = read(directory / f"{iid}.traj.json")["messages"]
    commands = [m["extra"]["actions"][0]["command"] for m in messages if m["role"] == "assistant"]
    pinned, image = PINNED[iid]
    if digest(json.dumps(commands, separators=(",", ":"))) != pinned:
        raise ValueError(f"Unreviewed command sequence for {iid}")
    env = read(directory / "environment.json")
    if env["image"] != "sha256:" + image:
        raise ValueError("Historical image changed")
    return directory, env, commands, messages


def recheck(iid, fixture, dest, plan):
    from scripts.calibration_agent import Submitted, observe_workspace, workspace
    directory, env, commands, messages = fixture
    attempts = lines(directory / "attempts.jsonl")
    original = lines(directory / "actions.jsonl")
    out = dest / "native" / iid
    out.mkdir(parents=True)
    model = SimpleNamespace(directory=out, session=attempts[0]["session"])
    instance = {"instance_id": iid, "base_commit": env["base_commit"]}
    transcript = [{k: m[k] for k in ("role", "content", "tool_calls", "tool_call_id") if k in m}
                  for m in messages]
    with workspace(instance, env) as (shell, actual):
        recorder = observe_workspace(shell, actual, model, plan)
        for step, (cmd, a, old) in enumerate(zip(commands, attempts, original, strict=True), 1):
            key = a["calibration_id"]
            if (a["step"] != step or a["attempt"] != 1 or a["outcome"] != "action"
                    or old["calibration_id"] != key or old["command_sha256"] != digest(cmd)
                    or messages[step * 2]["extra"]["calibration_id"] != key):
                raise ValueError("Unmatched native historical action")
            attempt = {k: a[k] for k in ("calibration_id", "session", "step", "attempt", "outcome", "estimate")}
            shell.config.env.update(ROUTER_STEP=str(step), ROUTER_ATTEMPT_ID=key, ROUTER_ATTEMPT="1")
            result = dict(calibration_id=key, command_sha256=digest(cmd))
            transcript[step * 2]["extra"] = dict(calibration_id=key, actions=[{"command": cmd}])
            try:
                returned = shell.execute({"command": cmd})
                obs = dict(returncode=returned["returncode"], raw_output=returned["output"],
                           exception_info=returned.get("exception_info"))
                result.update(exit_code=obs["returncode"], submitted=False, **observation_facts(cmd, obs))
                # Keep original prompt content. Only the executor facts are new.
                transcript[step * 2 + 1]["extra"] = obs
            except Submitted as exc:
                result.update(exit_code=0, submitted=True, patch_sha256=digest(exc.messages[-1]["extra"]["submission"]))
            if any(result.get(k) != old.get(k) for k in ("exit_code", "submitted", "patch_sha256")):
                raise ValueError(f"Historical action or patch changed at {iid} / {step}")
            recorder.record(attempt, result)
            append(out / "attempts.jsonl", attempt)
            append(out / "actions.jsonl", result)
            print(iid, step, recorder.last["kind"], recorder.last.get("evidence", {}).keys(), flush=True)
        previous = read(directory / "agent_tests.json")
        for before, after in zip(previous, recorder.tests, strict=True):
            if any(before[k] != after[k] for k in ("step", "exit_code", "selected", "outcomes", "executed")):
                raise ValueError(f"Different visible tests in {iid}")
        write_json(out / "environment.json", env)
        write_json(out / "agent_tests.json", recorder.tests)
        write_json(out / "result.json", {"session": model.session})
        write_json(out / f"{iid}.traj.json", {"messages": transcript})
    rebuilt = replay(out, plan)
    if len(rebuilt) != len(original) or not all(r["version"] for r in rebuilt):
        raise ValueError("Incomplete reconstruction")
    return {a["calibration_id"] for a in attempts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if args.out.exists() or args.out.resolve().is_relative_to(args.source.resolve()):
        parser.error("Use a fresh directory outside the source run")
    fixtures = {iid: reviewed(args.source, iid) for iid in PINNED}
    original = read(args.source / "manifest.json")
    plan = dict(mode="effort", run_id=original["run_id"] + "-actions", groups=["native"],
                arms={"native": {"model": "medium"}}, instance_ids=list(PINNED),
                evidence_source="isolated_reexecution", limits=original["limits"],
                progress_policy=dict(active=False, shadow=True, conflicts=True))
    args.out.mkdir(parents=True)
    keys = set()
    for iid, fixture in fixtures.items():
        keys.update(recheck(iid, fixture, args.out, plan))
    for row in lines(args.source / "routing.jsonl"):
        if row["calibration_id"] in keys:
            append(args.out / "routing.jsonl", {k: row[k] for k in (
                "session_id", "step_index", "experiment_tag", "calibration_id", "profile", "status_code")})
            keys.remove(row["calibration_id"])
    if keys:
        raise ValueError("Historical requests missing")
    write_json(args.out / "manifest.json", plan)
    print("Verified 19 actions, visible test outcomes and both patch digests. No model calls.")


if __name__ == "__main__":
    main()
