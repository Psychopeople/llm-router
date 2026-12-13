"""Single connection check with tiny prompts, independent of rollouts."""
import getpass,time,json
from relay import request,connections,MODEL,ARMS,work
key=getpass.getpass("Key: ")
with (work/"canary.jsonl").open("a") as log:
    for i in range(9):
        start=time.monotonic()
        row=dict(arm=ARMS[i%3],warm=not connections.empty())
        try:
            r=request(key,dict(model=MODEL,reasoning_effort=row["arm"],
                     messages=[dict(role="user",content="Reply only OK")],max_completion_tokens=128))
            row.update(usage=r["usage"],model=r["model"])
        except Exception as e:
            row.update(error=type(e).__name__,code=getattr(e,"code",None))
        row["seconds"]=round(time.monotonic()-start,2)
        print(json.dumps(row),file=log,flush=True)
        time.sleep(3)
