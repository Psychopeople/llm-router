"""One-way handoff of three unopened cases from the memory-limited host.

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
assert QUEUES[SOURCE][-len(MOVED):] == MOVED
assert sorted(sum(FINAL.values(), [])) == list(range(50))


def require(value, message):
    if not value:
        raise ValueError("queue handoff: " + message)


def digest(record):
    return sha256(json.dumps(record, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def record(node, prefix, release):
    return dict(run=RUN, node=node, old=QUEUES[node], new=FINAL[node], release=release,
                bytes=len(prefix), sha256=sha256(prefix).hexdigest())


def verified(root, node, release):
    """Confirm that the original scheduling log is still an exact prefix."""
    doc = json.loads((root / MARK).read_bytes())
    with (root / "run.log").open("rb") as f:
        prefix = f.read(doc["bytes"])
    require(prefix and doc == record(node, prefix, release), "scheduler log or handoff receipt")
    require(json.loads((root / "queue.json").read_bytes()) == FINAL[node], "destination queue")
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
    require(len(snapshots) == len(queues) and all(s["queue"] == queues[n]
            for n, s in enumerate(snapshots)), "unrecorded queue change")
    return queues


def unopened(root, tasks):
    for i in MOVED:
        key = tasks[i]["id"]
        require(not any((root / f"{i}.{s}").exists() for s in ("lease", "lease.tmp", "sent"))
                and not any(root.glob(f"{i}-*.log")) and not any(root.glob(f"runs/*/{key}"))
                and not any(root.glob(f"interruptions/*/*/{key}")), f"case {i} has already started")


def change(root, node, tasks, release, log):
    require(node == SOURCE or node in RECEIVERS, "host")
    require((not release and node == SOURCE) or (node in RECEIVERS and len(release or "") == 64), "release")
    require(log and json.loads((root / "queue.json").read_bytes()) == QUEUES[node], "old queue")
    require(not (root / MARK).exists(), "already moved")
    unopened(root, tasks)
    if node in RECEIVERS:
        require(log.rstrip().endswith(f" COMPLETE {node}".encode()) and all(
            (root / f"{i}.sent").is_file() and all(
                (root / "runs" / a / tasks[i]["id"] / "done.json").is_file() for a in ARMS)
            for i in QUEUES[node]), "receiver is not finished")
    doc = record(node, log, release)
    with (root / MARK).open("x") as f:
        json.dump(doc, f, sort_keys=True)
    tmp = root / "queue-move.tmp"
    with tmp.open("x") as f:
        json.dump(FINAL[node], f)
    tmp.replace(root / "queue.json")
    return verified(root, node, release)


def remote_action(node, action, release):
    import fcntl
    root = Path.cwd()
    require(root.name == RUN and int((root / "node-id").read_text()) == node
            and sha256((root / "run05.py").read_bytes()).hexdigest() == SCHEDULER, "identity")
    if action == "read":
        require(node == SOURCE, "only the donor issues a release")
        return verified(root, node, None)
    require(action == "move", "action")
    with (root / "run.lock").open("r") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        raw = (root.parent / "cases.json").read_bytes()
        require(sha256(raw).hexdigest() == CASES_SHA, "case manifest")
        return change(root, node, json.loads(raw), release, (root / "run.log").read_bytes())


def move(node):
    from .fleet import remote
    require(node == SOURCE or node in RECEIVERS, "host")
    def execute(n, action, value="-"):
        payload = remote(n, f"cd {RUN}; python3 -B - {n} {action} {value}", Path(__file__).read_bytes())
        return json.loads(payload)
    key = digest(execute(SOURCE, "read")) if node != SOURCE else "-"
    return execute(node, "move", key)


if __name__ == "__main__":
    if __package__:
        if len(sys.argv) != 3 or sys.argv[1] != "--move":
            raise SystemExit("python -m survey.allocation --move NODE (stopped survey05n scheduler only)")
        print(json.dumps(move(int(sys.argv[2]))))
    else:
        print(json.dumps(remote_action(int(sys.argv[1]), sys.argv[2], None if sys.argv[3] == "-" else sys.argv[3])))
