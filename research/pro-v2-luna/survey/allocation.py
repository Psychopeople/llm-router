"""Two ordered, one-way handoffs of unopened cases under disk and RAM pressure.

Change only queue.json at a stopped scheduler. No changes to the deployed
solver, original plan, API gateway or workflow history. Indices are zero-based.
"""
from hashlib import sha256
import json
from pathlib import Path
import sys

if __package__:
    from .plan import ARMS, CASES_SHA, QUEUES, RUN
else:
    from plan import ARMS, CASES_SHA, QUEUES, RUN

SOURCE = 4
RECEIVERS = {0: [39], 2: [32, 34]}
MOVED = [i for group in RECEIVERS.values() for i in group]
FINAL = {n: [i for i in q if i not in MOVED] + RECEIVERS.get(n, []) for n, q in QUEUES.items()}
SCHEDULER = "a4bba3a66200b11936207a93199da686dffee0ac7a4fafb930de4d1a821b14b0"
MARK = "queue-move.json"
TAIL_MARK = "queue-tail.json"
TAIL = [30, 20]
TAIL_KERNEL = "5.15.0-204-generic"
AFTER = {**FINAL, 1: FINAL[1][:-len(TAIL)], 2: FINAL[2] + TAIL}
assert FINAL[1][-len(TAIL):] == TAIL and sorted(sum(AFTER.values(), [])) == list(range(50))
assert QUEUES[SOURCE][-len(MOVED):] == MOVED
assert sorted(sum(FINAL.values(), [])) == list(range(50))


def require(value, message):
    if not value:
        raise ValueError("queue handoff: " + message)


def digest(record):
    return sha256(json.dumps(record, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def record(node, prefix, release, tail=False):
    before, after = (FINAL, AFTER) if tail else (QUEUES, FINAL)
    doc = dict(run=RUN, node=node, old=before[node], new=after[node], release=release,
               bytes=len(prefix), sha256=sha256(prefix).hexdigest())
    if tail:
        doc["kernel"] = TAIL_KERNEL
    return doc


def verified(root, node, release, tail=False):
    """Confirm that the original scheduling log is still an exact prefix."""
    doc = json.loads((root / (TAIL_MARK if tail else MARK)).read_bytes())
    with (root / "run.log").open("rb") as f:
        prefix = f.read(doc["bytes"])
    require(prefix and doc == record(node, prefix, release, tail), "scheduler log or handoff receipt")
    require(json.loads((root / "queue.json").read_bytes()) == (AFTER if tail else FINAL)[node], "destination queue")
    return doc


def placement(snapshots, final):
    """The donor must release first. A pending handoff may never produce a final report."""
    moves = {n: s["handoff"] for n, s in enumerate(snapshots) if "handoff" in s}
    if moves:
        targets = {SOURCE, *RECEIVERS}
        require(SOURCE in moves and moves.keys() <= targets and
                (not final or moves.keys() == targets), "missing donor, receiver or unexpected host")
        for n, doc in moves.items():
            require(doc == dict(run=RUN, node=n, old=QUEUES[n], new=FINAL[n], bytes=doc["bytes"],
                    sha256=doc["sha256"], release=None if n == SOURCE else digest(moves[SOURCE]))
                    and type(doc["bytes"]) is int and doc["bytes"] > 0
                    and len(doc["sha256"]) == 64 and all(c in "0123456789abcdef" for c in doc["sha256"]),
                    "invalid handoff record")
    queues = {n: FINAL[n] if n in moves else q for n, q in QUEUES.items()}
    tail = {n: s["tail_handoff"] for n, s in enumerate(snapshots) if "tail_handoff" in s}
    if tail:
        require(queues == FINAL and 1 in tail and tail.keys() <= {1,2} and
                (not final or 2 in tail), "missing disk handoff or predecessor")
        for n, doc in tail.items():
            require(doc == dict(run=RUN, node=n, old=FINAL[n], new=AFTER[n], kernel=TAIL_KERNEL,
                                bytes=doc["bytes"], sha256=doc["sha256"],
                                release=None if n==1 else digest(tail[1]))
                    and type(doc["bytes"]) is int and doc["bytes"] > moves.get(n,{}).get("bytes",0)
                    and len(doc["sha256"]) == 64 and all(c in "0123456789abcdef" for c in doc["sha256"]),
                    "invalid disk handoff receipt")
            queues[n] = AFTER[n]
    require(len(snapshots) == len(queues) and all(s["queue"] == queues[n]
            for n, s in enumerate(snapshots)), "unrecorded queue change")
    return queues


def unopened(root, tasks, indices=MOVED):
    for i in indices:
        key = tasks[i]["id"]
        require(not any((root / f"{i}.{s}").exists() for s in ("lease", "lease.tmp", "sent"))
                and not any(root.glob(f"{i}-*.log")) and not any(root.glob(f"runs/*/{key}"))
                and not any(root.glob(f"interruptions/*/*/{key}")), f"case {i} has already started")


def change(root, node, tasks, release, log, tail=False):
    source, receivers = (1, {2}) if tail else (SOURCE, RECEIVERS)
    before, mark = (FINAL, TAIL_MARK) if tail else (QUEUES, MARK)
    require(node == source or node in receivers, "host")
    require((not release and node == source) or (node in receivers and len(release or "") == 64), "release")
    require(log and json.loads((root / "queue.json").read_bytes()) == before[node], "old queue")
    require(not (root / mark).exists(), "already moved")
    unopened(root, tasks, TAIL if tail else MOVED)
    if tail and node == 1:
        # The stock scheduler can finish the verdict while leaving the callback
        # for startup. It will handle that lease before it takes another task.
        case = tasks[27]["id"]
        require((root/"stop").is_file() and (root/"27.lease").is_file() and b" RUN 27" in log
                and not any(f" RUN {i}\n".encode() in log for i in TAIL)
                and all((root/"runs"/arm/case/"generated.json").is_file() for arm in ARMS)
                and (root/"runs"/"adaptive"/case/"done.json").is_file()
                and all((p.parent/"done.json").is_file() for p in root.glob(f"runs/*/{case}/verification.log")),
                "not drained at 27")
    if tail and node == 2:
        previous = json.loads((root/MARK).read_bytes())
        verified(root, node, previous["release"])
    if node in receivers:
        require(log.rstrip().endswith(f" COMPLETE {node}".encode()) and all(
            (root / f"{i}.sent").is_file() and all(
                (root / "runs" / a / tasks[i]["id"] / "done.json").is_file() for a in ARMS)
            for i in before[node]), "receiver is not finished")
    doc = record(node, log, release, tail)
    with (root / mark).open("x") as f:
        json.dump(doc, f, sort_keys=True)
    tmp = root / "queue-move.tmp"
    with tmp.open("x") as f:
        json.dump(doc["new"], f)
    tmp.replace(root / "queue.json")
    return verified(root, node, release, tail)


def remote_action(node, action, release):
    import fcntl
    root = Path.cwd()
    require(root.name == RUN and int((root / "node-id").read_text()) == node
            and sha256((root / "run05.py").read_bytes()).hexdigest() == SCHEDULER, "identity")
    tail = action.startswith("tail-")
    if tail:
        import platform
        require(platform.release()==TAIL_KERNEL and node in (1,2), "kernel or host")
        action = action.removeprefix("tail-")
    if action == "read":
        require(node == (1 if tail else SOURCE), "only the donor issues a release")
        if tail:
            require((root/"27.sent").is_file(), "prior workflow feedback not acknowledged")
        return verified(root, node, None, tail)
    require(action == "move", "action")
    with (root / "run.lock").open("r") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        raw = (root.parent / "cases.json").read_bytes()
        require(sha256(raw).hexdigest() == CASES_SHA, "case manifest")
        return change(root, node, json.loads(raw), release, (root / "run.log").read_bytes(), tail)


def move(node, tail=False):
    from .fleet import remote
    source = 1 if tail else SOURCE
    require(node in ((1,2) if tail else (SOURCE, *RECEIVERS)), "host")
    def execute(n, action, value="-"):
        if tail:
            action = "tail-" + action
        payload = remote(n, f"cd {RUN}; python3 -B - {n} {action} {value}", Path(__file__).read_bytes())
        return json.loads(payload)
    key = digest(execute(source, "read")) if node != source else "-"
    return execute(node, "move", key)


if __name__ == "__main__":
    if __package__:
        if len(sys.argv) != 3 or sys.argv[1] not in ("--move", "--tail"):
            raise SystemExit("python -m survey.allocation --move|--tail NODE (stopped survey05n scheduler only)")
        print(json.dumps(move(int(sys.argv[2]), sys.argv[1]=="--tail")))
    else:
        print(json.dumps(remote_action(int(sys.argv[1]), sys.argv[2], None if sys.argv[3] == "-" else sys.argv[3])))
