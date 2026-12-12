"""Rebuild the published development checkpoints directly from the tracked training CSV."""
from __future__ import annotations

import argparse
import csv
import io
import json
from pathlib import Path

from training.effort_pilot.prepare import check, read, sha
from training.effort_pilot.runtime import FEATURES
from .dataset import groups, weights


HERE = Path(__file__).resolve().parent
TABLE = HERE/"data/train.csv"
TABLE_SHA = "a53f1bf1650fec64b8bcccee8eabb922ed832e5f255316a2557b2636fa743a4e"


def load_matrix(path=TABLE):
    """This checks the exact released data. Raw receipt verification is available in assessment.py."""
    data = path.read_bytes()
    check(sha(data) == TABLE_SHA, "Different training table")
    records = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
    rows = []
    for r in records:
        check(r["split"] == "train", "Unexpected nontraining row")
        item = {k:r[k] for k in ("split","task","repository","point","first_input","snapshot",
                                 "stage","stratum","effort")}
        item.update({k:int(r[k]) for k in ("first_step","repeat","order","resolved")})
        item["features"] = {k:json.loads(r[k]) for k in FEATURES}
        item["cost"] = float(r["cost"])
        rows.append(item)
    groups(rows)
    check(weights(rows) == [float(r["weight"]) for r in records], "Different task or state weights")
    return rows


def reproduce(folder):
    from .experiment import compare, fit, predict, save
    rows = load_matrix()
    expected = HERE/"checkpoint"
    digest = read(expected/"router.json")["samples_digest"]
    folder.mkdir(exist_ok=False,parents=True)
    model = fit(rows)
    routers = save(model,folder,digest)
    diff = compare(predict(model,rows),routers,rows)
    for name in ("router.json","deltas.json"):
        check((folder/name).read_bytes() == (expected/name).read_bytes(),
              "Checkpoint differs. Check the pinned training environment.")
    print("VERIFIED",len(rows),"training branches, identical portable checkpoints, max export error",diff)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out_dir",type=Path,required=True)
    reproduce(p.parse_args().out_dir.resolve())
