"""Paired test with fixed short answer and a tool result."""
import concurrent.futures, getpass, json, random, time
from probe import request, MODEL, ARMS

key = getpass.getpass("Key: ")
def trial(job):
    i, effort = job
    prompt = (f"How many integers from 1 to {2500+i*97} inclusive contain exactly one digit 3, "
              f"are divisible by {7+2*i}, and have digit sum at least {11+i}? "
              "Solve without tools and give only the final integer.")
    data = dict(model=MODEL, reasoning_effort=effort, max_completion_tokens=4096,
                messages=[dict(role="user",content="Read the exercise from file."),
                  dict(role="assistant",content=None,tool_calls=[dict(id="call_read",type="function",
                       function=dict(name="bash",arguments=json.dumps(dict(command="cat exercise"))))]),
                  dict(role="tool",tool_call_id="call_read",content=prompt)],
                tools=[dict(type="function", function=dict(name="bash", description="Run command",
                    parameters=dict(type="object", properties=dict(command=dict(type="string")), required=["command"])))])
    row = dict(i=i, effort=effort)
    try:
        r = request(key, data)
        c = r["choices"][0]
        correct = sum(str(n).count("3")==1 and n%(7+2*i)==0 and sum(map(int,str(n)))>=11+i
                      for n in range(1,2501+i*97))
        row.update(model=r["model"], usage=r["usage"], finish=c["finish_reason"],
                   correct=(c["message"].get("content") or "").strip()==str(correct))
    except Exception as e:
        row.update(error=type(e).__name__)
    return row

jobs = [(i, a) for i in range(5) for a in ARMS]
random.Random(93).shuffle(jobs)
with open("research/routefm-150/control.jsonl", "x") as f, concurrent.futures.ThreadPoolExecutor(5) as pool:
    for future in concurrent.futures.as_completed([pool.submit(trial, j) for j in jobs]):
        print(json.dumps(future.result()),file=f,flush=True)
