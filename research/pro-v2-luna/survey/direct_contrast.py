"""Offline libsy input contrast with the frozen Open-Jev, never the paid solver.

Raw states travel through the experiment's existing SSH peers, in memory only.
No content is sent to the HTTP service or stored in the report. The original
decision questions, prefix boundaries, option order and 4096-token cap apply.
"""
import base64
from collections import Counter
from contextlib import redirect_stdout
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

LIMIT = 4096
LEVELS = ("low", "medium", "high")
EPOCH = "structured-prefix-v1"


def require(value, message):
    if not value:
        raise ValueError("DirectClassifier: " + message)


def hash_json(obj):
    return sha256(json.dumps(obj, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def worker(inspect_prefix, payload, phase):
    """Extract exactly the native states or close the Rust channel with their measured labels."""
    work = []
    controls = set()
    def inspect(row, state, questions, clipped):
        key = row["request_id"]
        if phase == "extract":
            # One original summary per node is also scored as a positive control.
            first = not controls and row["kind"] == "opening"
            if first:
                controls.add(key)
            work.append(dict(row=row.copy(), state=state, questions=questions,
                             control=clipped if first else None))
        else:
            supplied = payload.get(key)
            if supplied is not None:
                require(row == supplied["row"], "prefix changed between passes")
                if supplied["native"] is not None:
                    return supplied["native"]
    measured = inspect_prefix(inspect)
    if phase == "extract":
        return work
    return {r["request_id"]: r["selected"] for r in measured if r["request_id"] in payload
            and payload[r["request_id"]]["native"] is not None}


def lengths(tokenizer, records, prompts, arm="classifier"):
    expected = {"classifier":{"route":set(LEVELS)},
                "complexity":{"tier":{"SIMPLE","MEDIUM","COMPLEX","REASONING"}},
                "dual":{"tier":{"fast","strong"}, "thinking":{"off","high","max"}}}[arm]
    require(len(records)==len(expected) and {r["id"]:set(r["answer_keys"]) for r in records}==expected,
            "wrong classifier options")
    rendered = [tokenizer.apply_chat_template([{"role": "user", "content": x}],
                tokenize=False, add_generation_prompt=True, enable_thinking=False)
                for record in records for x in prompts(record)]
    encoded = tokenizer(rendered, padding=False, truncation=False)["input_ids"]
    sizes = list(map(len, encoded))
    require(len(sizes)==sum(map(len,expected.values())) and min(sizes)>0, "candidate lengths")
    return sizes


def local_assets(root,cfg):
    """Read the actual local backbone, tokenizer, quantized matrices and dependency versions."""
    from importlib.metadata import version
    hf=root/"data/hf/hub"/("models--"+cfg["model_id"].replace("/","--"))/"snapshots"/cfg["revision"]
    quantized=root/"qbench/cache/int8"
    results={}
    for kind,folder in (("base",hf),("quantized",quantized)):
        names=sorted(f for f in folder.rglob("*") if f.is_file() and f.name not in ("README.md","LICENSE"))
        weights=[f for f in names if f.suffix==".safetensors"]
        require(weights and (kind!="quantized" or len(weights)==150),kind+" model weights")
        manifest=[]
        for p in names:
            h=sha256()
            with p.open("rb") as source:
                while block:=source.read(2**20):
                    h.update(block)
            manifest.append([p.relative_to(folder).as_posix(),p.stat().st_size,h.hexdigest()])
        results[kind]=dict(files=len(names),weights=len(weights),bytes=sum(row[1] for row in manifest),
                           sha256=hash_json(manifest))
    results.update(model=cfg["model_id"],revision=cfg["revision"],limit=cfg["max_length"],
                   packages={name:version(name) for name in ("torch","transformers","tokenizers","safetensors")})
    return results


def asset_manifest():
    import judge
    cfg=json.loads((judge.ROOT/"data/jev/package/checkpoint/model.json").read_bytes())
    return local_assets(judge.ROOT,cfg)


def acquire_lock(file,wait=90):
    import fcntl,time
    deadline=time.monotonic()+wait
    while True:
        try:
            fcntl.flock(file,fcntl.LOCK_EX|fcntl.LOCK_NB)
            return
        except BlockingIOError as error:
            if time.monotonic()>=deadline:
                raise RuntimeError("previous offline scorer still active, leave it running") from error
            time.sleep(1)


def infer_cached(cache, infer, key, text, questions, tag, arm, stamp):
    """Reuse exact native forwards only. Every load must pass freshly evaluated controls."""
    require(len(key)==32 and set(key)<=set("0123456789abcdef") and tag in ("native","summary")
            and stamp and len(stamp)==64,"forward identity")
    path=cache/(key+"-"+tag+".json")
    expected=dict(id=key,arm=arm,experiment=stamp,state_hash=hash_json(text),question_hash=hash_json(questions))
    cached=tag=="native" and path.exists()
    if cached:
        record=json.loads(path.read_bytes())
        require(record.get("binding")==expected and record.get("digest")==hash_json(record["response"]),
                "cached response identity")
        response=record["response"]
    else:
        response=infer(arm,text,questions)
    require(all(response[k]==expected[k] for k in ("state_hash","question_hash")),"forward identity")
    if tag=="native" and not cached:
        tmp=path.with_suffix(".tmp")
        tmp.write_text(json.dumps(dict(binding=expected,digest=hash_json(response),response=response),
                                  allow_nan=False))
        tmp.replace(path)
    return response


WARMUP_SHA = "ed65cd069666f7ffd54f1284c4852fb689f4c9cab89f731bc226bfafccf6ce13"


def warmup(infer):
    """Reproduce the online service startup, including the pre-flight forward."""
    warm={"probe":{"type":"choice","instructions":"Which option fits?",
                   "criteria":{"test":"a check","edit":"an edit"}}}
    result=infer("classifier","Run the focused tests.",warm)
    stable={k:v for k,v in result.items() if k!="compute_ms"}
    stamp=sha256(json.dumps(stable,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()
    require(stamp==WARMUP_SHA,"frozen judge startup result differs "+stamp)


def same_control(key,probe,old):
    fields=("logits","scores","answers","processed","logical","state_hash","question_hash")
    diff=[k for k in fields if probe[k]!=old[k]]
    if diff:
        require(False,"summary did not reproduce "+key+" "+",".join(diff)+" "+
                json.dumps([old["logits"],probe["logits"]],separators=(",",":")))


def judge_side(payload, execute, user_inputs=False):
    import judge
    pins = payload["pins"]
    root = judge.ROOT
    home = Path.cwd()
    require(json.loads(Path("judge-pins.json").read_bytes()) == pins and
            sha256(Path("judge.py").read_bytes()).hexdigest() == payload["judge_sha"], "judge deployment")
    for rel, sha in pins["hashes"].items():
        require(sha256((root / rel).read_bytes()).hexdigest() == sha, "source " + rel)
    cfg = json.loads((root / "data/jev/package/checkpoint/model.json").read_bytes())
    require(cfg["max_length"] == LIMIT, "model context limit")
    os.environ.update(HF_HOME=str(root / "data/hf"), HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                      HF_HUB_DISABLE_TELEMETRY="1", TOKENIZERS_PARALLELISM="false",
                      OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")
    sys.path.insert(0, str(root / "open-jev"))
    cache = home / ("user-inputs-v1" if user_inputs else EPOCH)
    if execute:
        # Never start a second full model while formal decisions are being made.
        pid = Path("judge.pid").read_text().strip()
        require(not Path("/proc", pid).exists(), "online judge is still running")
        replay_lock=(home/"offline-model.lock").open("a")
        acquire_lock(replay_lock)
        require(not Path("/proc",Path("judge.pid").read_text().strip()).exists(),"online judge restarted")
        assets=local_assets(root,cfg)
        require(assets==payload["assets"],"changed model, tokenizer or library version")
        stamp=sha256(json.dumps([assets,pins,payload["judge_sha"],WARMUP_SHA,"native-v3"],sort_keys=True).encode()).hexdigest()
        cache.mkdir(exist_ok=True)
        with TemporaryDirectory() as tmp:
            judge.HERE = Path(tmp)
            infer = judge.load()
            require(json.loads((judge.HERE / "judge-pins.json").read_bytes()) == pins, "fresh model changed")
            warmup(infer)
    from jev.api import compile_request, candidate_prompts
    from transformers import AutoTokenizer
    tokenizer = AutoTokenizer.from_pretrained(cfg["model_id"], revision=cfg["revision"], local_files_only=True)
    tokenizer.padding_side = "right"
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token = tokenizer.eos_token
    out = {}
    for item in sorted(payload["items"], key=lambda r:r["control"] is None):
        row, state, questions = item["row"], item["state"], item["questions"]
        key = row["request_id"]
        require(len(key) == 32 and all(ch in "0123456789abcdef" for ch in key) and key not in out, "request ID")
        old = json.loads((home / "scores" / (key + ".json")).read_bytes())
        arm=row["arm"] if user_inputs else "classifier"
        require(not user_inputs or arm in ("dual","complexity"), "unexpected user input")
        require(old["id"] == key and old["arm"] == arm and old["state_hash"] == row["summary_hash"]
                and hash_json(state) == row["native_hash"] and hash_json(questions) ==
                row["question_hash"] == old["question_hash"], "unaligned state")
        sizes = lengths(tokenizer, compile_request(state, questions), candidate_prompts, arm)
        result = dict(row=row, sizes=sizes, native=None, control=False)
        if execute:
            if item["control"] is not None:
                require(hash_json(item["control"]) == row["summary_hash"], "summary changed")
                probe = infer_cached(cache, infer, key, item["control"], questions, "summary", arm,stamp)
                same_control(key,probe,old)
                result["control"] = True
            if max(sizes) <= LIMIT:
                result["native"] = infer_cached(cache, infer, key, state, questions, "native", arm,stamp)
                require(result["native"]["logical"] == sum(sizes), "candidate token mismatch")
        out[key] = result
    return out


def dispatch(phase, payload):
    if phase=="assets":
        return asset_manifest()
    if phase in ("measure", "infer", "turn-measure", "turn-infer"):
        return judge_side(payload, phase in ("infer","turn-infer"), phase.startswith("turn-"))
    if phase in ("turn-extract","turn-return"):
        env=dict(__name__="native_turns",__package__=None)
        exec(compile(payload["module"],"<survey.native_turns>","exec"),env)
        return env["worker"](payload,phase)
    env = dict(__name__="direct_input", __package__=None)
    exec(compile(payload["module"], "<survey.direct_input>", "exec"), env)
    return worker(env["measure"], payload["responses"], phase)


def request(node, phase, data):
    from .fleet import remote, RUN, PY
    encoded = base64.b64encode(gzip.compress(Path(__file__).read_bytes())).decode()
    program = f'import base64,gzip;exec(compile(gzip.decompress(base64.b64decode("{encoded}")),"<direct_contrast>","exec"))'
    py = "/root/workspace/open-jev-bf16/env/bin/python" if node == 3 else PY[node]
    seconds = 21600 if phase in ("infer","turn-infer") else 900
    prologue="env MALLOC_ARENA_MAX=2 " if phase in ("infer","turn-infer") else ""
    raw = remote(node, f"cd {RUN};nice -n 16 timeout --kill-after=30s {seconds}s {prologue}{py} -B -c '{program}' {phase}",
                 gzip.compress(json.dumps(data, separators=(",", ":"), allow_nan=False).encode()))
    return json.loads(gzip.decompress(raw))


def closed_ledger():
    """Check every generation and judge receipt. No grade is needed to score original inputs."""
    from . import audit, decision_check
    data=audit.load()
    events=audit.generation_events(data)
    proof=json.loads((audit.CACHE/"decision-check.json").read_bytes())
    decision_check.validate(proof,events,True)
    queues={n:s["queue"] for n,s in enumerate(data)}
    traces={v["submission"]["session"]:v["trace_sha256"] for s in data for g in s["exported"].values()
            for v in g.values()}
    require(len(traces)==len(audit.ARMS)*50 and all(audit.SHA.fullmatch(t) for t in traces.values()),
            "missing trajectory hashes")
    return events,queues,traces


def check_work(items,by_node,ledger,turns=False,*,windows=None):
    """Reject dropped workers, replaced inputs, grade contamination and duplicate rows before inference."""
    events,queues,traces=ledger
    arms=("dual","complexity") if turns else ("classifier",)
    def needed(e):
        return (e["arm"] in arms and "judge" in e["choice"]
                and (not turns or e["choice"]["evidence"]["kind"]=="opening"))
    expected={e["key"]:e for e in events if needed(e)}
    owners={k:n for n,keys in by_node.items() for k in keys}
    require(len(expected)==len(items)==sum(map(len,by_node.values()))==len(owners) and
            owners.keys()==expected.keys()=={item["row"]["request_id"] for item in items},
            "incomplete input ledger")
    bound={r["request_id"]:r for r in windows or ()}
    if not turns:
        require(len(windows or ())==len(bound) and bound.keys()==expected.keys(),
                "missing independent windows")
    controls=Counter()
    for item in items:
        row=item["row"]
        key=row["request_id"]
        e=expected[key]
        arm=e["arm"]
        owner=owners[key]
        c=e["choice"]
        j=c["judge"]
        require(e["index"]==row["index"] and row["index"] in queues[owner] and
                row.get("arm","classifier")==arm and row["summary_hash"]==j["state_hash"] and
                row["question_hash"]==j["question_hash"]==hash_json(item["questions"]) and
                row["native_hash"]==hash_json(item["state"]), "different inputs "+key)
        if turns:
            require(row["trace"]==traces[c["session"]] and row["opening"]==c["opening_sha256"],
                    "trajectory drift "+key)
        else:
            proof=bound[key]
            require(proof["trace_sha256"]==traces[c["session"]] and proof["session"]==c["session"]
                    and proof["node"]==owner and proof["opening_sha256"]==c["opening_sha256"]
                    and all(proof.get(k)==v for k,v in row.items()),"native window drift "+key)
            require((row["step"],row["attempt"],row["kind"])==(e["step"],e["attempt"],c["evidence"]["kind"]),
                    "attempt drift "+key)
        if item["control"] is not None:
            controls[owner,arm]+=1
            require(c["evidence"]["kind"]=="opening" and hash_json(item["control"])==j["state_hash"],
                    "different positive control")
    require(controls==Counter({(n,arm):1 for n,indices in queues.items() if indices for arm in arms}),
            "positive control coverage")


def run(execute, nodes):
    from . import direct_input, audit
    from .submissions import remote_source
    ledger=closed_ledger() if execute else None
    src = remote_source(direct_input.__file__)
    items = []
    by_node = {}
    for n in nodes:
        data = request(n, "extract", dict(module=src, responses={}))
        by_node[n] = [d["row"]["request_id"] for d in data]
        items.extend(data)
        print(n, len(data), "native prefixes", flush=True)
    if execute:
        from . import direct_windows
        windows=direct_windows.witnesses(ledger)
        check_work(items,by_node,ledger,windows=windows)
    response = request(3, "infer" if execute else "measure",
        dict(pins=audit.PINS["jev"], judge_sha=audit.PINS["files"]["judge.py"],items=items,
             assets=json.loads((audit.HERE/"jev_assets.json").read_bytes()) if execute else None))
    require(len(response) == len(items), "missing judge results")
    if execute:
        for n, keys in by_node.items():
            subset = {k: response[k] for k in keys}
            selected = request(n, "return", dict(module=src, responses=subset))
            require(set(selected) == {k for k, r in subset.items() if r["native"] is not None}, "Rust coverage")
            for k, target in selected.items():
                response[k]["selected"] = target
    for kind in ("opening", "tools"):
        results = [d for d in response.values() if d["row"]["kind"] == kind]
        print(kind, len(results), "within 4096", sum(max(d["sizes"]) <= LIMIT for d in results),
              "scored", sum(d["native"] is not None for d in results), flush=True)
    if execute:
        compare(response,[v["row"] for v in items],ledger[0],ledger[1],True)
        direct_windows.save(windows)
        name = audit.CACHE / "direct-contrast.json"
        partial = name.with_suffix(".partial")
        partial.write_text(json.dumps(response, allow_nan=False))
        partial.replace(name)


def compare(measured, inputs, events, queues, final):
    from . import audit
    known = {v["request_id"]: v for v in inputs}
    choices = {e["key"]: e for e in events if e["arm"] == "classifier" and e["choice"].get("judge")}
    require(len(known) == len(inputs) and (not final or (known and choices.keys() == known.keys() == measured.keys())),
            "paired comparison coverage")
    controls = []
    output = []
    for key, record in measured.items():
        info = record["row"]
        require(key in choices and info == known.get(key), "measured prefix changed")
        sizes = record["sizes"]
        require(len(sizes) == 3 and all(type(n) is int and n > 0 for n in sizes), "length evidence")
        active = max(sizes) <= LIMIT
        if record["control"]:
            require(info["kind"] == "opening", "control must be opening")
            controls.append(next(n for n, ids in queues.items() if info["index"] in ids))
        require(active == (record["native"] is not None) == ("selected" in record), "silent truncation or lost response")
        cost = tokens = changed = None
        delta = None
        probabilities = {}
        old = choices[key]["effort"]
        if active:
            native, target = record["native"], record["selected"]
            require(target in LEVELS and native["state_hash"] == info["native_hash"] and
                    native["question_hash"] == info["question_hash"] and native["logical"] == sum(sizes),
                    "structured query or tokens")
            judged = dict(native, id=key, arm="classifier", queue_ms=0)
            audit.judge_check("classifier", dict(judge=judged, calibration_id=key, effort=target,
                              target=target), {key: judged}, key + " native")
            probabilities = native["scores"]["route"]
            require(set(probabilities) == set(LEVELS), "wrong candidates")
            tokens, cost = native["processed"], native["compute_ms"]
            changed = int(target != old)
            delta = LEVELS.index(target) - LEVELS.index(old)
        output.append(dict(index=info["index"], request_id=key, kind=info["kind"], step=info["step"],
            summary=old, native=record.get("selected"), different=changed, delta=delta,
            eligible=int(active), native_longest=max(sizes), native_logical=sum(sizes),
            native_processed=tokens, native_compute_ms=cost, http_fits=info["native_fits"],
            low_p=probabilities.get("low"), medium_p=probabilities.get("medium"), high_p=probabilities.get("high"),
            replicated_summary=int(record["control"]), question=info["question_hash"],
            native_hash=info["native_hash"], summary_hash=info["summary_hash"]))
    require(not final or sorted(controls) == sorted(audit.WORKERS), "summary controls")
    return sorted(output, key=lambda v: (v["index"], v["step"]))


def stats(rows):
    results = {}
    for kind in ("all", "opening", "tools"):
        subset = [r for r in rows if kind == "all" or r["kind"] == kind]
        valid = [r for r in subset if r["eligible"]]
        results[kind] = dict(n=len(subset), scored=len(valid), over=len(subset) - len(valid),
            changed=sum(r["different"] for r in valid), higher=sum(r["delta"] > 0 for r in valid),
            lower=sum(r["delta"] < 0 for r in valid), over_http=sum(not r["http_fits"] for r in valid),
            over_model_only=sum(not r["eligible"] and r["http_fits"] for r in subset),
            summary=dict(Counter(r["summary"] for r in valid)), native=dict(Counter(r["native"] for r in valid)),
            controls=sum(r["replicated_summary"] for r in subset))
    return results


if __name__ == "__main__":
    if __package__:
        import argparse
        from .plan import WORKERS
        parser = argparse.ArgumentParser()
        parser.add_argument("--score", action="store_true", help="Only after the online judge has stopped")
        parser.add_argument("nodes", type=int, nargs="*")
        args = parser.parse_args()
        if set(args.nodes)-set(WORKERS) or len(set(args.nodes)) != len(args.nodes):
            parser.error("expected distinct execution nodes")
        if args.score and args.nodes:
            parser.error("complete measurement needs all workers")
        run(args.score, args.nodes or WORKERS)
    else:
        with redirect_stdout(sys.stderr):
            output = dispatch(sys.argv[1], json.loads(gzip.decompress(sys.stdin.buffer.read())))
        sys.stdout.buffer.write(gzip.compress(json.dumps(output, allow_nan=False).encode()))
