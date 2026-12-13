"""Separate the receipts of incomplete connection failures from completed episodes."""
from ..live.audit import GROUP, digest, lines, nano, price, read, require


def reconcile(root, cases, ledger, order):
    rows = []
    assigned = {(c["host"], c["issue"], a) for c in cases for a in c["order"]}
    seen = set()
    for path in sorted(root.glob("*/interrupted/*/*/*/attempts.jsonl")):
        host, _, generation, arm, iid, _ = path.relative_to(root).parts
        folder = path.parent
        require((host, iid, arm) in assigned and not (folder / "result.json").exists()
                and not (folder / "prediction.json").exists(), "Cannot exclude completed predictions")
        attempts = lines(path)
        opts = read(folder / "options.json")
        final = attempts[-1]
        require(final["outcome"] == "error" and final["error_class"] == "InternalServerError"
                and not final.get("usage") and final.get("estimate") is None, "Unexpected interruption")
        previous = None
        for attempt, fact in zip(attempts, lines(folder / "progress.jsonl"), strict=True):
            key = attempt["calibration_id"]
            require(key not in seen and key == fact["calibration_id"]
                    and opts["session"] == attempt["session"] == fact["session"], "Bad partial attempt")
            seen.add(key)
            lost = attempt is final
            r = ledger.pop(key, None)
            require(r or lost, "Missing receipt before connection loss")
            if r:
                require(r["session_id"] == opts["session"] and r["status_code"] == 200
                        and r["experiment_tag"] == GROUP and r["upstream_model"] == "gpt-6-luna"
                        and r["progress_from"] == previous
                        and r["progress_status"] == ("accepted" if previous else "initial")
                        and r["step_index"] == attempt["step"] and r["attempt_index"] == attempt["attempt"],
                        "Wrong partial receipt")
                bill = price(r)
                if not lost:
                    require(attempt["outcome"] in ("action", "format_error")
                            and nano(attempt["estimate"]) == bill["nano"], "Partial cost mismatch")
            rows.append(dict(issue=iid, arm=arm, run=generation, request=digest(key),
                             sequence=order.get(key, ""), step=attempt["step"], attempt=attempt["attempt"],
                             outcome=attempt["outcome"], receipt=int(bool(r)),
                             progress=r["progress_status"] if r else "", nano=bill["nano"] if r else ""))
            previous = key
    return rows
