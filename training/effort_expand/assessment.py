"""Read-only model assessment and replay. No ML library, gateway access, or paid inference."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from pathlib import Path

from training.effort_pilot.contrast_runtime import ContrastRouter
from training.effort_pilot.prepare import EFFORTS, check, fingerprint, read, sha, write
from training.effort_pilot.runtime import Router, decide

from .dataset import check_rows, groups, legacy, load_split, weights
from .design import CALL_LIMIT, COST_LIMIT, plan_at
from .extension import extension_at
from .metrics import evaluate, repeatability
from .selection import explain_group


PILOT = Path(__file__).resolve().parents[1]/"effort_pilot/checkpoint"
POLICIES = ("pilot_direct","pilot_paired","expanded_direct","expanded_paired")


def pair(base):
    path = base/"router.json"
    return dict(direct=Router(path), paired=ContrastRouter(path, base/"deltas.json"))


def score_method(models, rows):
    return {name:{pid:model.recommend(g["medium"]["features"]) for pid,g in groups(rows).items()}
            for name, model in models.items()}


def check_folds(rows, folder, by, report):
    cv = read(folder/(by+".json"))
    gs = groups(rows)
    check(len(cv["folds"]) == len({r[by] for r in rows})
          and set(cv["predictions"]) == {"direct","paired"}, "Missing folds or model")
    covered = set()
    for f in cv["folds"]:
        test = {pid for pid, g in gs.items() if g["medium"][by] == f["group"]}
        train = {r["task"] for r in rows if r[by] != f["group"]}
        held = {r["task"] for r in rows if r[by] == f["group"]}
        check(test and not covered.intersection(test) and not train.intersection(held) and sorted(train) == f["train"]
              and sorted(held) == f["test"] and sorted(test) == f["test_points"], "Leaky CV fold")
        covered.update(test)
    check(covered == gs.keys(), "Incomplete CV")
    for method, predictions in cv["predictions"].items():
        k = "p_solved" if method == "direct" else "delta_vs_medium"
        for pred in predictions.values():
            values = [pred["estimates"][e] for e in EFFORTS]
            idx = decide([v[k] for v in values], [v["remaining_usd"] for v in values])
            check(pred["suggestion"] == EFFORTS[idx], "Wrong policy decision")
    check(cv["metrics"] == report[by] == evaluate(rows,cv["predictions"]), "CV metric drift")


def frozen_models(root, folder):
    """Verify frozen training lineage *before* looking up validation data."""
    report = read(folder/"training.json")
    primary = "extension" not in report["plan"]
    new, train_gen = load_split(root,"train",primary_only=primary)
    plan = dict(design=fingerprint(plan_at(root)),jobs=fingerprint(train_gen))
    if not primary:
        plan["extension"] = fingerprint(extension_at(root))
    rows = legacy(root)+new
    check(report["training"] == check_rows(rows) and report["samples_digest"] == fingerprint(rows)
          and report["tasks"] == sorted({r["task"] for r in rows})
          and report["plan"] == plan
          and report["repeatability"] == repeatability(rows), "Training input or fitting population differs")
    for name in ("router.json","deltas.json","task.json","repository.json","refit_checks.json"):
        check(report["artifacts"][name] == sha((folder/name).read_bytes()), "Frozen weights or logs changed")
    for name in ("router.json","deltas.json"):
        check(read(folder/name)["samples_digest"] == report["samples_digest"], "Foreign checkpoint")
    for by in ("task","repository"):
        check_folds(rows,folder,by,report)
    new_pair = pair(folder)
    checks = read(folder/"refit_checks.json")
    predictions = score_method(new_pair, rows)
    for n, by_point in predictions.items():
        check(by_point.keys() == checks[n].keys(), "Missing CatBoost reference")
        for pid, result in by_point.items():
            ref = checks[n][pid]
            check(result["suggestion"] == ref["suggestion"]
                  and all(abs(v-ref["estimates"][e][k]) <= 1e-10
                          for e in EFFORTS for k,v in result["estimates"][e].items()), "Unfaithful export")
    models = {"pilot_"+k:v for k,v in pair(PILOT).items()}
    models.update({"expanded_"+k:v for k,v in new_pair.items()})
    return rows, train_gen, report, models


def accounting(ledger, extra=None):
    unique = {g["case"]["serial"] for g in ledger.values()}
    events = [event for g in ledger.values() for event in g.get("interruptions",[])]
    check(len({e["case"]["job"] for e in events}) == len(events)
          and all(e["case"]["job"] not in ledger for e in events), "Duplicate interrupted task")
    all_records = [*ledger.values(),*events]
    expected = set(range(32))
    if extra is not None:
        n = extra["active_per_repository"]
        expected.update(base+k for base in (32,40) for k in range(n))
        main = [g for g in all_records if g["case"]["serial"] < 32]
        withheld = sum(g.get("withheld_usd",0.) for g in main)
        check(main and withheld == extra["prior"].get("withheld_usd",0.)
              and all(abs(sum(r["total"][k] for r in main)-extra["prior"][k]) < 1e-9
                           for k in ("calls","usd")), "Unexpected extension baseline")
    check(unique == expected and len(ledger) == len(expected), "Missing or duplicated campaign slot")
    records = sorted(all_records, key=lambda g:g["cumulative"]["calls"])
    running = dict(calls=0, usd=0.)
    for g in records:
        for k in running:
            running[k] += g["total"][k]
            check(abs(running[k]-g["cumulative"][k]) < 1e-9, "Nonconsecutive generation ledger")
    reserved = sum(g["withheld_usd"] for g in events)
    check(running["calls"] <= CALL_LIMIT and running["usd"]+reserved <= COST_LIMIT, "Exceeded budget")
    interruptions = [dict(job=e["case"]["job"],replacement=job,slot=e["case"]["slot"],total=e["total"],
                          reason=e["kind"],unpaired=e["finished_unpaired"])
                     for job,g in ledger.items() for e in g.get("interruptions",[])]
    return dict(total=running, anchor={k:sum(g["anchor"][k] for g in records) for k in running},
                incomplete=[g["case"]["job"] for g in records if g.get("branches",9) != 9],
                interruptions=interruptions,unmetered=len(events),withheld_usd=reserved)


def describe(rows):
    return dict(**check_rows(rows), status=dict(Counter(r["status"] for r in rows)),
                repositories=dict(Counter({repo:len({r["task"] for r in rows if r["repository"] == repo})
                                            for repo in sorted({r["repository"] for r in rows})})),
                stage=dict(Counter(g["medium"]["stage"] for g in groups(rows).values())),
                effort_echoes=sum(a["reported_effort"] is not None for r in rows for a in r["receipts"]),
                continuation_usd=sum(r["cost"] for r in rows), repeatability=repeatability(rows))


def table(path, records):
    with path.open("x",encoding="utf-8-sig",newline="") as f:
        writer = csv.DictWriter(f, list(records[0]),lineterminator="\n")
        writer.writeheader()
        writer.writerows(records)


def flat(rows):
    for r,w in zip(rows,weights(rows)):
        out = {k:r[k] for k in ("split","task","repository","point","first_step","first_input","snapshot","stage","stratum",
                                "repeat","effort","order","resolved","cost","calls","retries","status","patch_sha256")}
        out.update(grade_kind=r["grade"]["kind"], weight=w, **r["features"], **r["tokens"])
        yield out


def decisions(rows, predictions):
    for pid, g in groups(rows).items():
        ref = g["medium"]
        row = dict(task=ref["task"], point=pid, stage=ref["stage"], repeat=ref["repeat"], first_step=ref["first_step"])
        for e in EFFORTS:
            row[e+"_solved"] = g[e]["resolved"]
            row[e+"_usd"] = g[e]["cost"]
        for name in POLICIES:
            e = row[name] = predictions[name][pid]["suggestion"]
            row[name+"_solved"] = g[e]["resolved"]
            row[name+"_usd"] = g[e]["cost"]
        yield row


def assess(root, folder, verify=False):
    train, train_gen, report, models = frozen_models(root,folder)
    extra = extension_at(root) if "extension" in report["plan"] else None
    val, val_gen = load_split(root,"validation",primary_only=extra is None)
    check(set(report["tasks"]).isdisjoint(r["task"] for r in val), "Train/validation issue leakage")
    check_rows(train+val)
    predictions = score_method(models, val)
    metrics = evaluate(val,predictions,intervals=True)
    added = [r for r in train if r["episode"] != "pilot"]+val
    outcome = dict(added=describe(added), train=describe(train), validation=describe(val), all=describe(train+val),
                   ledger=accounting({**train_gen, **val_gen},extra), validation_digest=fingerprint(val),
                   training_digest=report["samples_digest"], metrics=metrics,
                   legacy_checkpoints={n:sha((PILOT/n).read_bytes()) for n in ("router.json","deltas.json")},
                   new_checkpoints={n:report["artifacts"][n] for n in ("router.json","deltas.json")},
                   latency=report["latency"], primary="expanded_direct", development_only=True,
                   paired_bootstrap_unit="task", paired_bootstrap_draws=5000)
    if extra is not None:
        outcome["cohorts"] = {}
        for name, later in (("original", False),("additional",True)):
            side = [r for r in val if (r["serial"]>=32) == later]
            ids = {r["point"] for r in side}
            sub = {m:{i:v[i] for i in ids} for m,v in predictions.items()}
            outcome["cohorts"][name] = dict(data=describe(side),metrics=evaluate(side,sub,intervals=True) if side else {})
    outcome["selection"] = {}
    explanations = []
    for scope in ("task","repository","validation"):
        data, scores = (val,predictions) if scope == "validation" else (train,read(folder/(scope+".json"))["predictions"])
        stats, detail = explain_group(data,scores,scope)
        outcome["selection"][scope] = stats
        explanations.extend(detail)
    files = {"choice_reasons.csv":explanations,
             "decisions.csv":list(decisions(val,predictions)), "train.csv":list(flat(train)),
             "validation.csv":list(flat(val))}
    if verify:
        check(read(folder/"final_info.json") == outcome and read(folder/"validation_predictions.json") == predictions,
              "Different reported results")
        for name, records in files.items():
            with (folder/name).open(encoding="utf-8-sig",newline="") as f:
                check(list(csv.DictReader(f)) == [{k:str(v) if v is not None else "" for k,v in rec.items()}
                                                    for rec in records], "Exported CSV mismatch")
    else:
        for name, records in files.items():
            table(folder/name, records)
        write(folder/"validation_predictions.json", predictions)
        write(folder/"final_info.json",outcome)
    print("VERIFIED" if verify else "SCORED",len(train),"train",len(val),"validation",outcome["ledger"],flush=True)
    for k,v in metrics.items():
        print(k,v["solved_count"],round(v["macro"]["solved"],5),round(v["macro"]["cost"],8),v["decisions"])
    return outcome


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", required=True, type=Path)
    ap.add_argument("--out_dir", required=True, type=Path)
    ap.add_argument("--verify", action="store_true")
    args = ap.parse_args()
    assess(args.root,args.out_dir,args.verify)
