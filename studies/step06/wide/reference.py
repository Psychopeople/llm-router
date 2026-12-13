"""Export task fingerprints from the offline Verified datasets without reading model outputs."""
import json
from pathlib import Path
import sys

HOME = Path.cwd()
sys.path[:0] = [str(HOME / "code"), str(HOME)]
from holdout.worker import verify
from scripts import calibration_agent as agent


if __name__ == "__main__":
    selected = agent.select(verify())
    reference = {
        iid: dict(problem=agent.digest("<pr_description>\n" + row["problem_statement"] + "\n"),
                  base_commit=row["base_commit"])
        for iid, row in sorted(selected.items())
    }
    print(json.dumps(reference, sort_keys=True))
