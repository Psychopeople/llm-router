"""Compare actual rendered P2 openings and effective execution settings across all arms.

Read new generations before grading and the six historical controls. No
trajectory text or model configuration (which may contain secrets) is exported.
"""
from collections import Counter, defaultdict
import csv
import gzip
from hashlib import sha256
import json
from pathlib import Path
from .submissions import submitted
import sys

KERNELS = (
    "Linux 5.15.0-204-generic #214-Ubuntu SMP Fri Nov 6 00:52:52 UTC 2026 x86_64",
    "Linux 6.8.0-151-generic #151-Ubuntu SMP PREEMPT_DYNAMIC Wed Nov 11 01:28:36 UTC 2026 x86_64",
)
PRIOR = ("none", "low", "medium", "high", "ladder", "session")
INCIDENTS = {17, 18, 27, 32}


def require(value, msg):
    if not value:
        raise ValueError("P2: " + msg)


def digest(text):
    return sha256(text.encode("utf8")).hexdigest()


def kernel_line(text):
    # Never strip a Linux-looking line inside the problem statement. Only one
    # full, known uname line in the original system information is admissible.
    hits=[k for k in KERNELS if text.count("\n"+k+"\n")]
    require(len(hits)==1 and text.count(hits[0])==1, "unknown or non-unique version string")
    kernel=hits[0]
    pos=text.index(kernel)
    require(pos>text.rindex("</pr_description>") or pos<text.index("<pr_description>"),
            "version string inside issue")
    return kernel.split()[1],digest(text.replace(kernel,"<uname>"))


def settings(info,arm,image):
    c=info["config"]
    agent,env,model=(c[key] for key in ("agent","environment","model"))
    kw=model["model_kwargs"]
    require(info["mini_version"]=="2.4.6" and c["agent_type"]=="minisweagent.agents.default.DefaultAgent"
            and c["environment_type"]=="minisweagent.environments.docker.DockerEnvironment"
            and env["image"]==image and env["cwd"]=="/app" and "--cpus=1" in env["run_args"]
            and "--memory=4g" in env["run_args"],arm+" executor or resources")
    require((agent["step_limit"],agent["cost_limit"],agent["wall_time_limit_seconds"],
             kw["max_completion_tokens"])==(0,3.0,2940,16384),arm+" limits")
    require(kw.get("reasoning_effort")==("high" if arm=="high" else None)
            and not kw.get("reasoning"),arm+" inherited effort")
    selected = {
        "agent":{k:agent[k] for k in ("system_template","instance_template","max_consecutive_format_errors",
                                      "step_limit","cost_limit","wall_time_limit_seconds")},
        "model":{k:model[k] for k in ("observation_template","format_error_template","set_cache_control")},
        "params":{k:kw[k] for k in ("max_completion_tokens","drop_params","num_retries","timeout")},
        "docker":{k:env[k] for k in ("cwd","timeout","executable","container_timeout","interpreter")},
    }
    return digest(json.dumps(selected,sort_keys=True,separators=(",",":")))


def extract(arm,row,raw,node):
    trace=json.loads(raw)
    m=trace["messages"]
    ctx=arm+" #"+str(row["index"])
    require([x["role"] for x in m[:3]]==["system","user","assistant"] and
            all(set(x)=={"role","content"} for x in m[:2]) and
            m[2]["extra"]["calibration_id"]==row["ids"][0],ctx+" opening request")
    kernel,normalized=kernel_line(m[1]["content"])
    return dict(arm=arm,index=row["index"],node=node,session=row["session"],first_id=row["ids"][0],
                image_sha256=row["image"].split("@sha256:")[1],trace_sha256=sha256(raw).hexdigest(),
                settings_sha256=settings(trace["info"],arm,row["image"]),system_sha256=digest(m[0]["content"]),
                opening_sha256=digest(m[1]["content"]),kernel=kernel,normalized_sha256=normalized)


def collect_remote(node):
    result=[]
    for pattern in ("runs/*","comparison/*/*","dynamic04/runs/*/*","survey05n/runs/*/*"):
        current=pattern=="survey05n/runs/*/*"
        leaf="generated.json" if current else "done.json"
        for f in sorted(Path(".").glob(pattern+"/"+leaf)):
            row=submitted(f) if current else json.loads(f.read_bytes())
            arm="high" if pattern=="runs/*" else f.parent.parent.name
            require(row.get("arm",arm)==arm and row["id"]==f.parent.name,"path "+arm)
            result.append(extract(arm,row,(f.parent/"traj.json").read_bytes(),node))
    sys.stdout.buffer.write(gzip.compress(json.dumps(result).encode()))


def collect():
    import concurrent.futures as cf
    from .fleet import CACHE,remote
    from .submissions import remote_source
    program=remote_source(__file__).encode()
    def fetch(i):
        raw=remote(i,"nice -n 19 python3 -B - "+str(i),program)
        records=json.loads(gzip.decompress(raw))
        require(all(x["node"]==i for x in records),"collector node")
        print(i,len(records),"headers",flush=True)
        return records
    with cf.ThreadPoolExecutor(5) as pool:
        data=[row for records in pool.map(fetch,range(5)) for row in records]
    path=CACHE/"opening-contract.json"
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data,sort_keys=True),encoding="utf8")
    tmp.replace(path)
    for key in ("system_sha256","settings_sha256","kernel"):
        print(key,Counter(x[key] for x in data))
    by_index=defaultdict(dict)
    for v in data:
        by_index[v["index"]][v["arm"]]=v
    for k in ("normalized_sha256","opening_sha256","image_sha256","settings_sha256"):
        print(k,[i for i,d in sorted(by_index.items()) if len({v[k] for v in d.values()})!=1])


SYSTEM = "1c5d1622923d128240923e4695f21917b90c5058c1f48796de3ec2e60685f216"
SETTINGS = "af5697ec539f6b3a45e154ba912992d0f5b767cf09281084499d5e9e6892f3a5"


def check_rows(rows, expected, pins, traces, arms):
    indexed={}
    first_ids=set()
    sessions=set()
    versions={}
    for v in rows:
        a,i=v["arm"],v["index"]
        key=a,i
        ctx=f"{a} #{i}"
        require(key in expected and key not in indexed,ctx+" extra or duplicate")
        require(v["session"] not in sessions and v["first_id"] not in first_ids,ctx+" reused session or request")
        first_ids.add(v["first_id"])
        sessions.add(v["session"])
        require(all(v[k]==val for k,val in expected[key].items()),ctx+" request origin")
        require(v["system_sha256"]==SYSTEM and v["settings_sha256"]==SETTINGS and
                v["image_sha256"]==pins[i],ctx+" P2, settings or image")
        if a not in PRIOR:
            require(traces[v["session"]]==v["trace_sha256"],ctx+" trace changed")
        require(v["kernel"] in {k.split()[1] for k in KERNELS},ctx+" kernel")
        require(versions.setdefault((i,v["kernel"]),v["opening_sha256"])==v["opening_sha256"],ctx+" same kernel")
        indexed[key]=v
    require(set(indexed)==set(expected)=={(a,i) for a in arms for i in pins},"incomplete cohort")
    require(len(versions)==len(set(versions.values())),"ambiguous user hashes")
    for i in pins:
        require(len({indexed[a,i]["normalized_sha256"] for a in arms})==1,f"#{i} non-kernel user difference")
        require(len({indexed[a,i]["opening_sha256"] for a in arms if a not in PRIOR})==1,
                f"#{i} inconsistent opening across new arms")
    return [indexed[a,i] for a in arms for i in sorted(pins)]


def checked(cache,cases,new,steps,traces):
    root=Path(__file__).resolve().parents[1]
    pos={x["id"]:i for i,x in enumerate(cases)}
    pins=json.loads((root/"pins.json").read_bytes())
    pinned={i:pins[x["image"].split(":")[1]].removeprefix("sha256:") for i,x in enumerate(cases)}
    expected={}
    for v in json.loads((root/"local/vsr/boundaries.json").read_bytes()):
        expected[v["arm"],pos[v["task"]]]=dict(first_id=v["turns"][0]["id"],opening_sha256=digest(v["opening"]))
    with (root/"dynamic/steps.csv").open(encoding="utf8",newline="") as f:
        for x in csv.DictReader(f):
            if x["step"]==x["attempt"]=="1":
                expected[x["arm"],int(x["index"])]=dict(first_id=x["request_id"])
    for x in steps:
        if x["kind"]=="opening":
            expected[x["arm"],x["index"]]=dict(first_id=x["request_id"],session=x["session"],
                                               opening_sha256=x["opening_sha256"])
    return check_rows(json.loads((cache/"opening-contract.json").read_bytes()),expected,pinned,traces,PRIOR+tuple(new))


def cohorts(rows,groups,new):
    """Choose subsets using only fingerprints and pre-recorded incidents, then sum the ledger."""
    by_task=defaultdict(dict)
    for v in rows:
        by_task[v["index"]][v["arm"]]=v["opening_sha256"]
    new=tuple(new)
    arms=PRIOR+new
    require(new and all(set(item)==set(arms) for item in by_task.values()),"matching groups")
    ungraded={i for a in new for i,v in groups[a].items() if v.get("verifier_timeout")}
    result=[]
    coverage={}
    for scope,match in (("medium",("medium",)),("session",("session",)),("primary",("medium","session")),
                        ("all",PRIOR)):
        # Within the current 11 arms the opening is required to match even
        # when the Linux kernel of a historical control was different.
        mismatch=sorted(i for i,m in by_task.items() if any(m[a]!=m[new[0]] for a in match+new))
        keep=sorted(set(by_task)-set(mismatch)-INCIDENTS-ungraded)
        require(keep,scope+" empty cohort")
        coverage[scope]={"different":mismatch,"indices":keep,"n":len(keep)}
        for a in match+new:
            cohort=groups[a]
            part=[cohort[i] for i in keep]
            require(all(not x["unpriced"] for x in part),scope+" "+a+" unpriced")
            counts={k:sum(v[k] for v in part) for k in ("solved","nano","prompt","hit","output","reasoning","calls")}
            row=dict(scope=scope,arm=a,n=len(keep),indices="|".join(map(str,keep)),**counts,
                     usd=f'{counts["nano"]/1e9:.9f}')
            for b in ("medium","session"):
                wins=losses=saved=None
                if b in match:
                    baseline=groups[b]
                    wins=sum(cohort[i]["solved"]>baseline[i]["solved"] for i in keep)
                    losses=sum(cohort[i]["solved"]<baseline[i]["solved"] for i in keep)
                    saved=round(100*(1-counts["nano"]/sum(baseline[i]["nano"] for i in keep)),4)
                row.update({b+"_wins":wins,b+"_losses":losses,b+"_saved_pct":saved})
            result.append(row)
    return coverage,result


if __name__=="__main__":
    if __package__:
        collect()
    else:
        collect_remote(int(sys.argv[1]))
