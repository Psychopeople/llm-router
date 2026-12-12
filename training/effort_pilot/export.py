"""Join verified intervention triples to generation receipts and official labels."""
import argparse
from pathlib import Path

from .prepare import read, rows, check, write, sha, EFFORTS, fingerprint
from .restore import cohort_at, COHORT_SHA
from .collect import session, expected_effort

TOKENS = ("prompt_tokens", "cached_tokens", "cache_write_tokens", "cache_write_12h_tokens",
          "uncached_tokens", "completion_tokens", "reasoning_tokens")


def recost(r):
    normal, cached, write_count, extended = [r[k] for k in
        ("uncached_tokens", "cached_tokens", "cache_write_tokens", "cache_write_12h_tokens")]
    if write_count == 0 and extended is None:
        extended = 0
    check(all(type(k) is int and k >= 0 for k in (normal, cached, write_count, extended, r["completion_tokens"]))
          and extended <= write_count and r["prompt_tokens"] == normal + cached + write_count, "Malformed usage")
    return (.1 * normal + .01 * cached + .125 * (write_count - extended) + .25 * extended
            + .5 * r["completion_tokens"]) / 1e6


def assemble(root, ids, need_labels=True):
    return assemble_points(root, cohort_at(root), ids, need_labels)


def assemble_points(root, cohort, ids, need_labels=True):
    """Audit a bound cohort. The pilot CLI always uses the pinned six-task cohort."""
    batch_logs, unique, output = {}, set(), []
    for pid in sorted(ids):
        p = cohort[pid]
        target = root / "results" / pid
        proof, match = read(target / "evidence.json"), read(target / "matched.json")
        check(p["order"] == match["order"] and proof["anchor"]["version"] == p["version"] and
              proof["input_digest"] == p["input_digest"] and match["snapshot"] == proof["image"]
              and len(proof["steps"]) == p["request"]-1, "Snapshot binding failed")
        for e in EFFORTS:
            d = target / e
            attempts = rows(d / "attempts.jsonl")
            result = read(d / "result.json")
            sess = session(root, pid, e)
            iid = p["instance_id"]
            batch = root / "batches" / result["batch"]
            if batch not in batch_logs:
                records = rows(batch / "routing.jsonl")
                batch_logs[batch] = {r["calibration_id"]: r for r in records}
                check(len(records) == len(batch_logs[batch]), "Duplicate calibration ID")
            check(result["snapshot"] == proof["image"] and result["session"] == sess and result["pid"] == pid
                  and result["instance_id"] == iid and result["effort"] == e and result["input_digest"] == p["input_digest"]
                  and len(attempts) == len(result["wire"]) == result["calls"] <= p["remaining"]["requests"]
                  and result["wire"][0]["body_digest"] == match["digest"], "Misbound branch")
            counted = {k: 0 for k in TOKENS}
            spent, step, attempt, metering = 0., p["request"], 1, []
            for a, proof_row in zip(attempts, result["wire"]):
                key = a["calibration_id"]
                check(key not in unique, "Non-unique request")
                unique.add(key)
                req = read(batch / "wire" / (key + ".request.json"))
                resp = read(batch / "wire" / (key + ".response.json"))
                log = batch_logs[batch][key]
                level = expected_effort(p, e, step)
                check(a["step"] == log["step_index"] == step and a["attempt"] == attempt
                      and a["session"] == req["session"] == log["session_id"] == sess
                      and req["target"] == log["target_effort"] == log["profile"] == level
                      and not log["masked_until_index"] and not log["handoff_triggered"]
                      and log["status_code"] == resp["status"] == 200 and resp["reported_effort"] in (None, level)
                      and proof_row == dict(key=key, **req, **resp), "Unmatched wire or response")
                estimate = recost(log)
                check(abs(estimate - log["estimated_cost_usd"]) < 1e-10 and abs(estimate-a["estimate"]) < 1e-10,
                      "Usage could not be reconciled")
                spent += estimate
                check(a["outcome"] in ("action", "format_error"), "Lost generation")
                for k in counted:
                    counted[k] += log[k] or 0
                metering.append(dict(step=step, attempt=attempt, target=level, request=key, **resp,
                                     estimate=estimate, **{k: log[k] for k in TOKENS}))
                if a["outcome"] == "action":
                    step, attempt = step + 1, 1
                else:
                    attempt += 1
            check(abs(spent - result["cost"]) < 1e-10, "Branch cost discrepancy")
            digest = result["patch_sha256"]
            check(sha(read(d / "prediction.json")["model_patch"].encode()) == digest, "Patch changed")
            item = dict(point=pid, task=iid, repository=iid.rsplit("-", 1)[0], features=p["features"],
                        effort=e, order=p["order"].index(e)+1, v2=p["v2"], stratum=p["stratum"],
                        snapshot=match["snapshot"], first_input=match["digest"], first_step=p["request"],
                        status=result["status"], calls=len(attempts), retries=result["retries"], cost=spent,
                        patch_sha256=digest, tokens=counted, receipts=metering)
            if need_labels:
                grade = read(root / "scores" / (iid + "_" + digest) / "label.json")
                check(grade["instance_id"] == iid and grade["patch_sha256"] == digest and grade["resolved"] in (0, 1)
                      and (grade["kind"] == "official" or
                           (grade["kind"] == "empty_submission" and not grade["resolved"]
                            and not read(d / "prediction.json")["model_patch"].strip())), "Bad grade")
                item.update(resolved=grade["resolved"], grade=grade)
            output.append(item)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--points", nargs="+")
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    cohort = cohort_at(args.root)
    ids = args.points or list(cohort)
    check(len(ids) == len(set(ids)) and ids, "Empty or duplicate selection")
    samples = assemble(args.root, ids, not args.check_only)
    if not args.check_only:
        check(args.out is not None, "Specify a new output file")
        write(args.out, dict(cohort=COHORT_SHA, samples=samples, digest=fingerprint(samples)))
    metering = [a for r in samples for a in r["receipts"]]
    print("EXPORTED", len(samples), "branches", len(metering), "requests",
          sum(a["reported_effort"] is not None for a in metering), "server effort echoes",
          len(set((x["task"], x["patch_sha256"]) for x in samples)), "patches",
          round(sum(r["cost"] for r in samples), 9), "estimated USD")


if __name__ == "__main__":
    main()
