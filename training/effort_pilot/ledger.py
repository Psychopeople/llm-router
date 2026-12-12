"""Complete a copy of the frozen branch plan with verified costs and outcomes."""
import argparse
import csv
import json
from pathlib import Path

from .prepare import check, read, table
from .restore import cohort_at
from .verify import verify_rows


def complete(plan, cohort, data):
    verify_rows(cohort, data)
    lookup = {(r["point"], r["effort"]): (j, r) for j, r in enumerate(data["samples"])}
    output = []
    for row in plan:
        pid, arm = row["point_id"], row["planned_effort"]
        index, r = lookup.pop((pid, arm))
        check(row["status"] == "not_run" and row["instance_id"] == r["task"]
              and int(row["order_in_point"]) == r["order"] and int(row["request_1based"]) == r["first_step"]
              and row["continuation_policy"] == "fixed_medium", "Mismatch with frozen design")
        t, first = r["tokens"], r["receipts"][0]
        source = "request_and_response" if first["reported_effort"] == arm else "request_only"
        item = dict(row)
        item.update(status="scored", snapshot_verified="true", upstream_target_effort=first["target"],
                    effort_confirmation_source=source, model_revision="unknown",
                    budget_remaining_at_fork=json.dumps(cohort[pid]["remaining"], separators=(",", ":")),
                    cache_condition="distinct_session_explicit_effort",
                    input_tokens=t["prompt_tokens"], cached_input_tokens=t["cached_tokens"],
                    output_tokens=t["completion_tokens"], reasoning_tokens=t["reasoning_tokens"],
                    requests_to_end=r["calls"], retries=r["retries"], resolved=r["resolved"],
                    remaining_cost_usd=f'{r["cost"]:.10f}', price_basis="project_4f60471_usd",
                    end_reason=r["status"], trace_ref=f"dataset/triples.json#/samples/{index}",
                    reported_model=first["reported_model"], first_reasoning_tokens=first["reasoning_tokens"],
                    first_cache_read_tokens=first["cached_tokens"], first_input_tokens=first["prompt_tokens"],
                    grade_kind=r["grade"]["kind"], patch_sha256=r["patch_sha256"],
                    v2_suggestion=r["v2"], snapshot_sha256=r["snapshot"])
        output.append(item)
    check(not lookup, "Unplanned labels")
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    args = parser.parse_args()
    dataset = args.root / "dataset"
    rows = complete(table(dataset / "branch-plan.csv"), cohort_at(args.root), read(dataset / "triples.json"))
    with (dataset / "branch-results.csv").open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print("Reconciled", len(rows), "interventions with the frozen plan")
