"""Supply one exact additional first-message feature vector to frozen case 39."""
from hashlib import sha256
import json
from pathlib import Path
import runpy
import subprocess
import sys

HERE = Path(__file__).resolve().parent
AFTER = "1d8a2faea8d57d5819db5c9fb6f53887e8117399347a9aafbe0008ef1785271b"
ROW = "4b75cbce2e0905e17af5b3a4a51645ac776ae4dcb070cdf3f7745d558146007d"
ID = "cef2ceff447b42e890827ade06319cab"
SESSION = "0d4d865eef3c2daafb44379c2b76de53"
FILES = {
    "worker.lock": sha256(b"").hexdigest(),
    "traj.json": "1e88f0f7bd2cb17a30c49cdaa11cb19305616a6cab8c46b12245bd11352ddfcb",
    "attempts.jsonl": "958c933ed598bbc2b56d58fb2d5a3ed8355a7de79a26f909f84473bae61964c3",
}
LOG = "83f3a0215a75f21e9818a054aa9c69d5aa186efd7064e7440380f74ee315636b"
GROUPS = ("mom", "task", "table")


def require(ok, reason):
    if not ok:
        raise ValueError("Vela case 39: " + reason)


def feature(path=HERE / "vela39.json"):
    record = json.loads(path.read_bytes())
    require(sha256(json.dumps(record, sort_keys=True).encode()).hexdigest() == ROW
            and record["index"] == 39 and record["sha256"] == AFTER, "feature fingerprint")
    return {k: str(v) for k, v in record.items()}


def install(router):
    rec = feature()
    require(len(router.SIGNAL) == 63 and AFTER not in router.SIGNAL, "original feature cache")
    router.SIGNAL[AFTER] = rec


def inspect_archive(folder, log):
    files = {p.name: sha256(p.read_bytes()).hexdigest() for p in folder.iterdir()}
    require(files == FILES and sha256(log.read_bytes()).hexdigest() == LOG, "pre-dispatch files")
    attempt = json.loads((folder / "attempts.jsonl").read_bytes())
    messages = json.loads((folder / "traj.json").read_bytes())["messages"]
    require(attempt["calibration_id"] == ID and attempt["session"] == SESSION
            and attempt["error_class"] == "ValueError" and attempt["http_status"] is None
            and [m["role"] for m in messages] == ["system", "user", "exit"]
            and sha256(messages[1]["content"].encode()).hexdigest() == AFTER and
            ("Missing exact Vela input " + AFTER) in log.read_text(errors="replace"), "dispatch boundary")
    return dict(files=files, log=LOG, attempt=attempt, opening=AFTER, feature=ROW)


def prepare():
    import fcntl
    from plan import CASES_SHA
    with open("run.lock", "r") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        raw = Path("../cases.json").read_bytes()
        require(sha256(raw).hexdigest() == CASES_SHA, "task list")
        task = json.loads(raw)[39]["id"]
        source = HERE / "runs/mom" / task
        archive = HERE / "review-39"
        require(source.resolve().parent == HERE / "runs/mom" and not source.is_symlink()
                and not archive.exists(), "unsafe archive destination")
        inspect_archive(source, HERE / "39-mom.log")
        for key in ("routing", "wire", "redeliveries"):
            payload = Path(key + ".jsonl").read_bytes()
            require(ID.encode() not in payload and SESSION.encode() not in payload, "prior dispatch")
        for arm in ("classifier", "stage"):
            path = HERE / "runs" / arm / task / "choices.jsonl"
            require(json.loads(path.read_bytes().splitlines()[0])["opening_sha256"] == AFTER, "inconsistent host")
        require(not any((HERE / "runs" / arm / task).exists() for arm in ("task", "table")), "already started")
        import routing
        install(routing)
        opening = json.loads((source / "traj.json").read_bytes())["messages"][1]["content"]
        for arm in GROUPS:
            result = routing.vela(arm, opening)
            print(arm, result["effort"], result["reason"], flush=True)
        archive.mkdir(mode=0o700)
        (HERE / "39-mom.log").rename(archive / "not-sent.log")
        source.rename(archive / "not-sent")
        inspect_archive(archive / "not-sent", archive / "not-sent.log")


def command(original):
    args = list(original)
    if (args[:4] == [sys.executable, "-Bu", "worker05.py", "generate"] and len(args) == 7
            and args[4] in GROUPS and args[5] == "39"):
        args[2] = "vela_extra.py"
    return args


def resume():
    from unittest.mock import patch
    inspect_archive(HERE / "review-39/not-sent", HERE / "review-39/not-sent.log")
    # Keep the deployed scheduler, command line, interpreter, network and worker.
    # Only the three initial feature readers start with an extra validated key.
    original = subprocess.call
    def invoke(args, *extra, **kw):
        return original(command(args), *extra, **kw)
    with patch.object(subprocess, "call", invoke):
        runpy.run_path("run05.py", run_name="__main__")


if __name__ == "__main__":
    require(HERE == Path.cwd() and HERE.name == "survey05n" and
            (HERE / "node-id").read_text().strip() == "0", "host")
    if sys.argv[1:] == ["prepare"]:
        prepare()
    elif sys.argv[1:] == ["0"]:
        resume()
    else:
        require(len(sys.argv) == 5 and sys.argv[1] == "generate" and sys.argv[2] in GROUPS and
                sys.argv[3] == "39", "worker arguments")
        import routing
        install(routing)
        runpy.run_path("worker05.py", run_name="__main__")
