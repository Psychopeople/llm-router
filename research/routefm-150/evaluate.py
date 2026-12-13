"""Separate frozen support, prediction and evaluation phases for paired RouteFM replay."""
import argparse, csv, hashlib, json, runpy
from pathlib import Path
import numpy as np

root = Path(__file__).resolve().parent
arms = ["low","medium","high"]
cases = json.loads((root/"cases.json").read_bytes())
ids = lambda name: [c["issue"] for c in cases if c["split"]==name]
support, test = ids("profile"), ids("test")
assert len(set(support))==100 and len(set(test))==50 and set(test).isdisjoint(support)
sizes = (8,16,30,64,100)
out = root/"results"


def labels(name):
    tasks = ids(name)
    rows = {}
    for t in tasks:
        for a in arms:
            path = root/"local"/"records"/t/(a+".json")
            row = json.loads(path.read_bytes())
            assert row["task"]==t and row["arm"]==a and type(row["resolved"]) is bool
            assert row["estimated_nano"]>0
            rows[t,a] = [int(row["resolved"]),row["estimated_nano"]]
    matrix=np.array([[rows[t,a] for a in arms] for t in tasks])
    return matrix[:,:,0],matrix[:,:,1]


def freeze(issues):
    from routefm import RouteFMRouter
    import torch
    torch.set_num_threads(4)
    net=RouteFMRouter.from_pretrained("bge",device="cpu")
    text=json.loads(issues.read_bytes())
    if set(text[t] for t in support) & set(text[t] for t in test):
        raise ValueError("Repeated task text")
    y,c=labels("profile")
    def encode(tasks):
        return np.concatenate([net._encode([text[t] for t in tasks[i:i+4]]) for i in range(0,len(tasks),4)])
    x=encode(support)
    q=encode(test)
    out.mkdir(exist_ok=True)
    np.savez(out/"profiles.npz",ids=support,arms=arms,embeddings=x,solved=y,cost_nano=c)
    plan={}
    for size in sizes:
        choices=[]
        for seed in range(20 if size!=100 else 1):
            take=np.random.default_rng(150+seed).permutation(100)[:size]
            result=net.predict_arrays(np.repeat(x[None,take],3,axis=0),y[take].T.astype("float32"),
                                      (c[take].T/1e9).astype("float32"),q,model_names=arms)
            scores=np.asarray(result["predicted_score"])
            assert scores.shape==(50,3) and np.isfinite(scores).all()
            choices.append({"support":take.tolist(),"scores":scores.tolist(),
                            "choice":scores.argmax(1).tolist()})
        plan[str(size)]=choices
    plan["mean"]=[int(y.mean(0).argmax())]*50
    plan["knn5"]=y[np.argsort(-(q @ x.T),axis=1)[:,:5]].mean(1).argmax(1).tolist()
    path=out/"frozen.json"
    path.write_text(json.dumps({"tasks":test,"choices":plan},separators=(",",":")))
    print("prediction digest",hashlib.sha256(path.read_bytes()).hexdigest())


def results():
    data=json.loads((out/"frozen.json").read_bytes())
    assert data["tasks"]==test
    y,c=labels("test")
    rows=[]
    def add(name,idx):
        idx=np.asarray(idx)
        assert idx.shape==(50,) and np.all((idx>=0)&(idx<3))
        v=y[np.arange(50),idx]
        basic=y[:,1]
        rows.append([name,*np.bincount(idx,minlength=3),v.sum(),v.mean(),
                     c[np.arange(50),idx].sum()/1e9,int((v>basic).sum()),int((v<basic).sum())])
    for a,arm in enumerate(arms):add(arm,[a]*50)
    plan=data["choices"]
    for key in ("mean","knn5"):add(key,plan[key])
    for size in sizes:
        for j,record in enumerate(plan[str(size)]):add(f"RouteFM-{size}-{j}",record["choice"])
    with (out/"metrics.csv").open("w",newline="") as f:
        csv.writer(f).writerows([["method","low","medium","high","solved","rate","usd_est","wins_vs_medium","losses_vs_medium"],*rows])
    print(rows[:5],rows[-1],"union",y.max(1).sum())
    for size in sizes:
        r=np.array([v[4:7] for v in rows if v[0].startswith(f"RouteFM-{size}-")])
        print(size,r.mean(0),r[:,0].min(),r[:,0].max())


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=["freeze","results"])
    p.add_argument("--issues",type=Path)
    a=p.parse_args()
    pairs,_=runpy.run_path(str(root/"audit.py"))["audit"]()
    if pairs["profile"]!=100 or (a.mode=="results" and pairs["test"]!=50):
        raise SystemExit("Incomplete paired data. Do not publish aggregate results.")
    if a.mode=="freeze":freeze(a.issues)
    else:results()
