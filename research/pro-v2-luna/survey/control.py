"""Serialize the online workflow. Previously completed official verdicts are the only feedback."""
import json
from pathlib import Path
from hashlib import sha256
from threading import Lock
import time
if __package__:
    from . import gh_native as gh_routes
else:
    import gh_native as gh_routes
HERE=Path(__file__).resolve().parent

class Sequence:
    def __init__(self,path):
        self.path=path
        self.lock=Lock()
    def event(self,action,item):
        i=item["index"]
        if type(i)!=int or not 0<=i<50: raise ValueError("index")
        with self.lock:
            seq=json.loads(self.path.read_bytes()) if self.path.is_file() else []
            found=next((e for e in seq if e["index"]==i),None)
            if action=="start":
                if found: return found
                if seq and "feedback" not in seq[-1]:
                    return dict(wait=True)
                previous=[e["feedback"] for e in seq]
                choice=gh_routes.adaptive(previous)
                header=sha256(json.dumps(previous,sort_keys=True).encode()).hexdigest()
                found=dict(index=i,sequence=len(seq),prior_hash=header,decision=choice,started=time.time())
                seq.append(found)
            elif action=="finish":
                if not found: raise ValueError("missing start")
                v=item["feedback"]
                if not (set(v)=={"solved","usd","effort"} and v["solved"] in (0,1)
                    and v["effort"]==found["decision"]["effort"] and 0<=v["usd"]<1000): raise ValueError("feedback")
                if "feedback" in found:
                    if found["feedback"]!=v or found["patch"]!=item["patch"]: raise ValueError("feedback conflict")
                    return found
                found.update(feedback=v,finished=time.time(),patch=item["patch"])
            else: raise ValueError(action)
            tmp=self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(seq,allow_nan=False))
            tmp.replace(self.path)
            return found

def serve():
    from gateway04 import service,uvicorn
    from fastapi import HTTPException
    app=service(False)
    ledger=Sequence(HERE/"adaptive.json")
    @app.post("/workflow/{action}")
    def control(action: str,item: dict):
        try: return ledger.event(action,item)
        except (KeyError, ValueError, TypeError) as e: raise HTTPException(409,detail=str(e)) from e
    uvicorn.run(app,host="127.0.0.1",port=28706,access_log=False,log_level="warning")

if __name__=="__main__": serve()
