"""Restart only unfinished native episodes after a verified worker connection loss."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys

HOME = Path.cwd()
sys.path[:0] = [str(HOME / "code"), str(HOME)]
from holdout.worker import identity, verify
from live.experiment import read, require, verify_image
from live.fleet import gateway_ready
from live.resume import fresh_connections
from native.executor import agent, episode

PORT = 23677


def main(host, round_no):
    fresh_connections(PORT)
    plan = verify()
    require(gateway_ready(PORT), "Gateway not available")
    all_cases = read(HOME / "wide/cases.json")
    require(all_cases == read(HOME / "pilot/cases.json") and
            set(plan["cases"]) == {c["issue"] for c in all_cases}, "Wrong plan")
    cases = [c for c in all_cases if c["host"] == host]
    require(cases and round_no > 0, "Wrong host or restart number")
    previous = "run" if round_no == 1 else f"resume{round_no - 1}"
    chk = HOME / "logs" / previous
    require(chk.with_suffix(".exit").read_text().strip() == "1" and
            "Connection error" in chk.with_suffix(".log").read_text(), "Not a stopped connection failure")
    instances = agent.select(plan)
    new = HOME / (HOME.name + f"-r{round_no}")
    new.mkdir()
    for arm in ("P2", "P3"):
        (new / "runs" / arm).mkdir(parents=True)
        # A fresh run name creates a fresh session. Publish each trajectory directly
        # to the usual worker location so the existing scorer can pick it up.
        (HOME / "runs" / arm).mkdir(parents=True, exist_ok=True)
    for c in cases:
        iid = c["issue"]
        pin = read(identity(c))
        verify_image(pin)
        require(all(pin[k] == v for k, v in c.items()) and instances[iid]["base_commit"] == c["base_commit"],
                "Different environment")
        for arm in c["order"]:
            dst = HOME / "runs" / arm / iid
            if dst.exists() and not (dst / "result.json").exists():
                attempts = [json.loads(s) for s in (dst / "attempts.jsonl").read_text().splitlines()]
                last = attempts[-1]
                require(last["outcome"] == "error" and last["error_class"] == "InternalServerError"
                        and not last.get("usage") and last.get("estimate") is None
                        and not (dst / "prediction.json").exists()
                        and not (HOME / "scores" / arm / (iid + ".json")).exists(), "Inspect partial run")
                archive = HOME / "interrupted" / previous / arm / iid
                archive.parent.mkdir(parents=True, exist_ok=True)
                require(not archive.exists(), "Archive already exists")
                dst.rename(archive)
                print("ARCHIVED", arm, iid, len(attempts), flush=True)

    def one(c):
        iid = c["issue"]
        pin = read(identity(c))
        for arm in c["order"]:
            dst = HOME / "runs" / arm / iid
            if (dst / "result.json").exists():
                continue
            require(not dst.exists(), "Unexpected unfinished run")
            try:
                result = episode(new, plan, instances[iid], pin, arm, PORT)
            finally:
                src = new / "runs" / arm / iid
                if src.exists() and not dst.exists():
                    src.rename(dst)
            require(result["status"] in ("Submitted", "LimitsExceeded", "TimeExceeded", "RepeatedFormatError"),
                    "Check termination")

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(one, cases))


if __name__ == "__main__":
    os.umask(0o077)
    main(sys.argv[1], int(sys.argv[2]))
