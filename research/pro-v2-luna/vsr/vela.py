"""Score actual first user messages. Never read grader outcomes or tool contents."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time

from collect import LOCAL

REV = "a778eb2ae2304cfa72fca7e53a19136dea5be012"
DSL = "e69398838dada8502232d5041be07a1f5421089a9d98ebccf55f917392ad6386"
MANIFEST = "b43e98958d06dbfbca19f622a79d1d3723102aeb7308a76f8b0ef053d4355e8d"


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def verify(path, expected):
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError(f"Unexpected file digest: {path}")


def questions(dsl):
    # The pinned DSL puts one YAML flow object on each question line.
    import yaml
    verify(dsl, DSL)
    data = dsl.read_text(encoding="utf8").split("RECIPE balance (", 1)[1]
    data = data.split("PROJECTION score", 1)[0]
    pairs = re.findall(r"SIGNAL systemone (\w+) \{\n.*?\n    question: (.*)", data)
    result = {}
    for name, raw in pairs:
        q = yaml.safe_load(raw)
        c = q.get("levels") or {v["key"]: v["description"] for v in
                                 (q.get("choices") or q["labels"])}
        result["systemone:" + name] = dict(type=q["type"], instructions=q["instructions"], criteria=c)
    if len(result) != 6:
        raise ValueError("Wrong question set")
    return result


def engine():
    folder = LOCAL / REV
    manifest = folder / "SHA256SUMS"
    verify(manifest, MANIFEST)
    for line in manifest.read_text(encoding="utf8").splitlines():
        sha, name = line.split()
        if name.endswith((".json", ".py", ".safetensors")) and name != "vela2_serve.py":
            verify(folder / name, sha)
    os.environ.update(HF_HUB_OFFLINE="1", TOKENIZERS_PARALLELISM="false")
    sys.path.insert(0, str(folder))
    import torch
    from vela2_inference import Vela2
    torch.set_num_threads(6)
    torch.set_num_interop_threads(1)
    return Vela2.from_pretrained(str(folder), device="cpu")


def run():
    items = json.loads((LOCAL / "boundaries.json").read_bytes())
    prompts = {digest(r["opening"]): r["opening"] for r in items}
    # Score the full High reference first, then every variation seen on another host.
    primary = {digest(r["opening"]) for r in items if r["arm"] == "high"}
    qs = questions(LOCAL / "recipe.dsl")
    folder = LOCAL / "inference"
    folder.mkdir(exist_ok=True)
    model = engine()
    for j, key in enumerate(sorted(prompts, key=lambda k: (k not in primary, k)), 1):
        out = folder / (key + ".json")
        if out.exists():
            continue
        start = time.monotonic()
        answer = model.system_one(prompts[key], qs)
        elapsed = round(time.monotonic() - start, 4)
        a = {k.removeprefix("systemone:"): v for k, v in answer["answers"].items()}
        record = dict(sha256=key, model=REV, dsl=DSL, seconds=elapsed, task=a["task"]["choice"],
                      difficulty=a["difficulty"]["score"],
                      **{k: a[k]["noul"] for k in ("needs.tools", "needs.deliberation", "needs.verification",
                                                    "precise_facts", "correction", "tool_use")})
        tmp = out.with_suffix(".tmp")
        tmp.write_text(json.dumps(record, allow_nan=False), encoding="utf8")
        tmp.replace(out)
        print(j, len(prompts), elapsed, record["task"], round(record["needs.tools"], 4),
              round(record["tool_use"], 4), flush=True)


if __name__ == "__main__":
    run()
