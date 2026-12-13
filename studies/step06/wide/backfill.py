"""Help one single-threaded official grader with a long queue of finished Astropy patches.

Run once from the same deployment. Test in a separate directory. Leave the primary
grader in charge of the head of its queue. Never replace any result or verdict.
"""
import os
from pathlib import Path
import sys
import time

HOME = Path.cwd()
sys.path[:0] = [str(HOME / "code"), str(HOME)]
from holdout.worker import identity, verify
from live.experiment import read, save
from live.grade import grade


def main(host):
    from swebench.harness.run_evaluation import _docker_client
    from swebench.harness.utils import load_swebench_dataset

    verify()
    cases = [c for c in read(HOME / "wide/cases.json")
             if c["host"] == host and c["issue"].startswith("astropy__")]
    dataset = load_swebench_dataset("SWE-bench/SWE-bench_Verified", "test", [c["issue"] for c in cases])
    examples = {d["instance_id"]: d for d in dataset}
    temp = HOME / "extra-evaluation"
    temp.mkdir()
    os.chdir(temp)

    def waiting():
        for case in cases:
            iid = case["issue"]
            for arm in case["order"]:
                score = HOME / "scores" / arm / (iid + ".json")
                src = HOME / "runs" / arm / iid / "result.json"
                if not score.exists() and src.exists() and time.time() - src.stat().st_mtime > 5:
                    yield case, arm, score

    client = _docker_client()
    try:
        while len(todo := list(waiting())) >= 4:
            case, arm, score = job = todo[-1]
            iid = case["issue"]
            verdict = grade(HOME, client, read(identity(case)), arm, examples[iid])
            # If the primary grader could have selected this job, leave its report untouched.
            if job not in list(waiting())[1:] or f"TEST {arm} {iid} " in (HOME / "logs/score.log").read_text():
                print("DEFER", arm, iid, flush=True)
                break
            if gid := verdict["grade_id"]:
                path = Path("logs/run_evaluation") / gid
                (temp / path).rename(HOME / "evaluation" / path)
            score.parent.mkdir(parents=True, exist_ok=True)
            save(score, verdict)
            print("SCORED", iid, arm, verdict["outcome"], flush=True)
    finally:
        client.close()


if __name__ == "__main__":
    os.umask(0o077)
    main(sys.argv[1])
