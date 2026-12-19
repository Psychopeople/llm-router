"""One audited export for the expired classifier #18 container.

The actual patch was printed in full in two original tool replies. Require
complete, unmodified records and verify in an empty pinned Docker environment.
Never run the later formatter command: it failed before container execution.
"""
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess as sp

FILES={"traj.json":"ec1fc84de07df43d08e817f4c816dc9fd353608114148e01b342c2796f9ddc27",
       "attempts.jsonl":"4bf75301a86f7175245481bd687616592b496373ddd1f17b20649671b284893c",
       "choices.jsonl":"cfe44a03368dc16209eab392b2ba09e9adb66ac5a8cbf467afcd009bef3c72ae"}
INDEX=18
ARM="classifier"


def require(ok,msg):
    if not ok:raise ValueError(msg)


def sha(data):
    return sha256(data).hexdigest()


def visible_patch(results):
    for i,code in ((8,0),(11,-1),(12,1),(13,1)):
        x=results[i]
        require(x.get("returncode")==code and isinstance(x.get("output"),str) and
                not set(x).intersection({"elided_chars","output_head","output_tail"}),"incomplete tool reply")
    require("Error response from daemon: No such container:" in results[13]["output"],
            "last action may have executed")
    paths=re.findall(r"(?m)^ M ([^\n]+)$",results[11]["output"])
    require(len(paths)==len(set(paths))==5 and all(p.startswith("applications/mail/src/app/") and
            ".." not in p.split("/") for p in paths),"unexpected git status")
    start="diff --git a/"
    hook=results[8]["output"]
    require(hook.count(start)==1,"hook not captured in full")
    rest,marker,_=results[12]["output"].partition("Checking formatting...\n")
    require(marker and rest.startswith(start) and rest.count(start)==4,"missing second diff")
    patch=rest+hook[hook.index(start):]
    names=re.findall(r"(?m)^diff --git a/([^ \n]+) b/([^ \n]+)$",patch)
    require(names==[(f,f) for f in sorted(paths)] and patch.endswith("\n"),"status/diff mismatch")
    return patch.encode(),paths


def inputs(p,task):
    for name,h in FILES.items():
        require(sha((p/name).read_bytes())==h,"changed source "+name)
    blob=json.loads((p/"traj.json").read_bytes())
    msgs=blob["messages"]
    require(blob["info"]["exit_status"]==msgs[-1]["extra"]["exit_status"]=="TimeExceeded","wrong status")
    ai=[m for m in msgs if m["role"]=="assistant"]
    tools=[m for m in msgs if m["role"]=="tool"]
    def read(name):
        return [json.loads(line) for line in (p/name).read_bytes().splitlines()]
    attempts,choices=read("attempts.jsonl"),read("choices.jsonl")
    require(len(ai)==len(tools)==len(attempts)==len(choices)==13,"unexpected count")
    session=sha(f"survey05n/{ARM}/{task}".encode())[:32]
    commands={}
    for i,(m,tool,a,c) in enumerate(zip(ai,tools,attempts,choices,strict=True),1):
        [call]=m["tool_calls"]
        require(call["id"]==tool["tool_call_id"] and
                m["extra"]["calibration_id"]==a["calibration_id"]==c["calibration_id"] and
                a["session"]==c["session"]==session and a["outcome"]=="action","trajectory link")
        commands[i]=json.loads(call["function"]["arguments"])["command"]
    require("--write" in commands[13] and "--check" in commands[12] and
            "git diff --" in commands[12] and "git diff --" in commands[8],"command boundaries")
    results={i:json.loads(m["content"]) for i,m in enumerate(tools,1)}
    patch,paths=visible_patch(results)
    # Extract only the recorded edits, never execute test commands or the
    # non-executed request 13. All bytes above are pinned to this incident.
    edits=[]
    for k in (8,10):
        text,end,_=commands[k].partition("\nPY\n")
        require(end and text.startswith("cd /app && ") and "python3 - <<'PY'" in text,"edit boundary")
        edits.append(text+end)
    elapsed=round(tools[-1]["extra"]["timestamp"]-ai[0]["extra"]["timestamp"]+attempts[0]["elapsed_s"],2)
    require(elapsed>2940,"missing interruption")
    return patch,paths,edits,session,elapsed


def check_image(image,patch,edits):
    base=["docker","run","-i","--rm","--network=none","--pull=never","--cpus=1","--memory=4g",
          "-w","/app",image,"bash","-c"]
    # Two fresh containers. One receives only original git output. The other
    # receives only the two original writes. Compare bytes, including modes.
    # Docker's unpacked mtimes differ from the image's index stat cache.
    # Refresh metadata and reject a dirty base before applying the logged diff.
    clean="git update-index --refresh && test -z \"$(git status --porcelain)\" && "
    applied=sp.run(base+[clean+"git apply --index - && git diff --cached"],input=patch,capture_output=True,
                   timeout=180,check=True).stdout
    require(applied==patch,"canonical staged diff differs from recorded diff")
    proc=sp.run(base+["set -e\n"+"".join(edits)+"git add -A && git diff --cached"],
                capture_output=True,timeout=180,check=True)
    require(proc.stdout==patch,"independent edit replay differs")


def main():
    import images
    import fcntl
    root=Path.cwd()
    require(root.name=="survey05n" and Path("node-id").read_text().strip()=="4","worker")
    task=json.loads(Path("../cases.json").read_bytes())[INDEX]["id"]
    p=Path("runs")/ARM/task
    with (p/"worker.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        require(not any((p/f).exists() for f in ("generated.json","model.patch","verification.log","done.json")),
                "generation, patch or verdict already exists")
        image=next(r for r in images.refs(INDEX,4) if images.exists(r))
        patch,paths,edits,session,elapsed=inputs(p,task)
        check_image(image,patch,edits)
        receipt=dict(id=task,session=session,status="TimeExceeded",seconds=elapsed,image=image,
                     patch_bytes=len(patch),sha256=sha(patch),export_recovery="git_diff_8_12",
                     seconds_source="last_tool_minus_first_response_plus_first_elapsed")
        proof=dict(original=FILES,patch=receipt["sha256"],paths=paths,commands=[8,10],
                   diff_results=[8,12],status_result=11,not_executed=13)
        with (p/"export-proof.json").open("x") as f:json.dump(proof,f)
        with (p/"model.patch").open("xb") as f:f.write(patch)
        with (p/"generated.json").open("x") as f:json.dump(receipt,f)
        print("PASS byte match",len(paths),len(patch),sha(patch),elapsed)


if __name__=="__main__":main()
