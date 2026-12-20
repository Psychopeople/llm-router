"""Optional upstream, tokenizer-only length check before sending a native window.

Use direct_input.direct(messages, bind(service.decide, tokenizer)). This checks
the exact Jev candidate prompts, then sends the unmodified input once, or lets
the upstream error propagate. No fallback, trimming, score or solver call.
"""
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

PINS = {"api": "f22aa50c00d64aa91c2d415c1973f59bdaad11d1de51308ae5454326b8cbf350",
        "fast_backend": "da9bcecbf87bcfb714dd23be63bb09863bd92308004343f77f86122f835a7cae"}
OVER = "input exceeds fast backend max_length; no silent truncation"


def upstream():
    from jev import api, fast_backend
    for name, module in (("api",api),("fast_backend",fast_backend)):
        if sha256(Path(module.__file__).read_bytes()).hexdigest()!=PINS[name]:
            raise ValueError("unverified Jev encoder: "+name)
    return api.compile_request, fast_backend._encode


def bind(send, tokenizer, limit=4096):
    if not callable(send) or tokenizer is None or type(limit) is not int or limit<=0:
        raise ValueError("expected a callback, tokenizer and positive model limit")
    compile_request, encode = upstream()
    model = SimpleNamespace(tokenizer=tokenizer, max_length=limit)
    def choose(state, questions):
        encode(model,compile_request(state,questions))
        return send(state,questions)
    return choose


def inspect_all(batch):
    """Executed in a private network namespace. Load the tokenizer, never the model."""
    import json, os, sys
    import judge
    from importlib.metadata import version
    root = judge.ROOT
    file = root/"data/jev/package/checkpoint/model.json"
    if (sha256(file.read_bytes()).hexdigest()!=batch["config"] or
            any(version(k)!=v for k,v in batch["versions"].items())):
        raise ValueError("tokenizer environment changed")
    cfg = json.loads(file.read_bytes())
    if cfg["max_length"]!=4096:
        raise ValueError("changed context")
    os.environ.update(HF_HOME=str(root/"data/hf"),HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",
                      HF_HUB_DISABLE_TELEMETRY="1",TOKENIZERS_PARALLELISM="false")
    sys.path.insert(0,str(root/"open-jev"))
    from transformers import AutoTokenizer
    tok = AutoTokenizer.from_pretrained(cfg["model_id"],revision=cfg["revision"],local_files_only=True)
    tok.padding_side = "right"
    if tok.pad_token_id is None:
        tok.pad_token = tok.eos_token
    def mark(state,questions):
        return sha256(json.dumps([state,questions],separators=(",",":"),allow_nan=False).encode()).hexdigest()
    check = bind(mark,tok,cfg["max_length"])
    results = {}
    for item in batch["inputs"]:
        key,state,questions = item
        if key in results:
            raise ValueError("duplicate prefix")
        try:
            results[key] = check(state,questions)
        except ValueError as exc:
            if str(exc)!=OVER:
                raise
            results[key] = None
    return results


def run():
    import base64,gzip,json
    from concurrent.futures import ThreadPoolExecutor
    from . import audit,direct_contrast as dc,direct_input
    from .fleet import RUN, remote
    from .submissions import remote_source
    ledger = dc.closed_ledger()
    source = remote_source(direct_input.__file__)
    def extract(n):
        return n,dc.request(n,"extract",dict(module=source,responses={}))
    with ThreadPoolExecutor(max_workers=4) as pool:
        raw = dict(pool.map(extract,audit.WORKERS))
    by_node = {n:[r["row"]["request_id"] for r in rows] for n,rows in raw.items()}
    items = [r for rows in raw.values() for r in rows]
    windows = json.loads((audit.CACHE/"direct-windows.json").read_bytes())
    dc.check_work(items,by_node,ledger,windows=windows)
    scores = json.loads((audit.CACHE/"direct-contrast.json").read_bytes())
    measured = dc.compare(scores,[v["row"] for v in items],ledger[0],ledger[1],True)
    encoded = [[r["row"]["request_id"],r["state"],r["questions"]] for r in items]
    versions = json.loads((audit.HERE/"jev_assets.json").read_bytes())["packages"]
    payload = dict(config=audit.PINS["jev"]["hashes"]["data/jev/package/checkpoint/model.json"],
                   versions=versions,inputs=encoded)
    program = base64.b64encode(gzip.compress(Path(__file__).read_bytes())).decode()
    py = "/root/workspace/open-jev-bf16/env/bin/python"
    cmd = (f"cd {RUN} && unshare --net nice -n 19 timeout 900s {py} -B -c "
           f"'import base64,gzip;exec(gzip.decompress(base64.b64decode(\"{program}\")))' --worker")
    got = json.loads(remote(3,cmd,gzip.compress(json.dumps(payload,allow_nan=False).encode())))
    allowed = {r["request_id"] for r in measured if r["eligible"]}
    expected = {key:dc.hash_json([s,q]) if key in allowed else None for key,s,q in encoded}
    dc.require(got==expected,"upstream guard disagrees with measured candidates or changed content")
    print(len(allowed),"unchanged inputs forwarded to digest callback,",len(items)-len(allowed),
          "over length and never forwarded")


if __name__=="__main__":
    import sys
    if sys.argv[1:]==["--worker"]:
        from contextlib import redirect_stdout
        import json,gzip
        with redirect_stdout(sys.stderr):
            data=inspect_all(json.loads(gzip.decompress(sys.stdin.buffer.read())))
        print(json.dumps(data))
    elif sys.argv[1:]:
        raise SystemExit("use python -m survey.jev_window")
    else:
        run()
