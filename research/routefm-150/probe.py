"""Independent matched probes. Key from hidden console input, no redirects."""
import argparse, concurrent.futures, getpass, hashlib, json, random, time
import urllib.request as http
from urllib.error import HTTPError
from pathlib import Path

URL = "https://weis-macbook-air-1.tail33ac7a.ts.net/v1/chat/completions"
ARMS = ("low", "medium", "high")
MODEL = "gpt-6-luna"


class Direct(http.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def request(key, payload):
    req = http.Request(URL, json.dumps(payload).encode(),
                       {"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    with http.build_opener(Direct).open(req, timeout=150) as stream:
        return json.load(stream)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("issues", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--tools", action="store_true")
    parser.add_argument("--followup", action="store_true")
    args = parser.parse_args()
    issues = json.loads(args.issues.read_bytes())
    ids = sorted(x["issue"] for x in json.loads((Path(__file__).resolve().parents[1] /
                 "fixed-effort-9/cases.json").read_bytes()))[:5]
    key = getpass.getpass("Key: ")
    def run(pair):
        task, effort = pair
        prompt = ("Analyze this software issue carefully. Identify the likely root cause, "
                  "a minimal robust fix and concrete regression tests. Answer in under 180 words.\n"
                  + issues[task])
        data = dict(model=MODEL, reasoning_effort=effort, max_completion_tokens=4096,
                    messages=[dict(role="user", content=prompt)])
        if args.tools or args.followup:
            data["messages"][0]["content"] += "\nFirst inspect the repo using bash."
            data["tools"] = [dict(type="function", function=dict(name="bash", description="Run command",
                parameters=dict(type="object", properties=dict(command=dict(type="string")), required=["command"])))]
        if args.followup:
            data["messages"].extend([
                dict(role="assistant", content=None, tool_calls=[dict(
                    id="call_001", type="function", function=dict(
                        name="bash", arguments=json.dumps(dict(command="ls"))))]),
                dict(role="tool", tool_call_id="call_001", content="README.rst  src  tests"),
                dict(role="user", content="The checkout is incomplete. Do not call any more tools. "
                     "Now give the best fix and test plan from the issue alone. Include edge cases.")])
        start = time.monotonic()
        row = dict(task=task, effort=effort, prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest())
        try:
            result = request(key, data)
            choice = result["choices"][0]
            msg = choice["message"]
            row.update(model=result.get("model"), usage=result.get("usage"), finish=choice["finish_reason"],
                       reported=result.get("reasoning_effort"), fields=list(msg),
                       tools=len(msg.get("tool_calls") or []), visible_chars=len(msg.get("content") or ""),
                       reasoning_chars=len(msg.get("reasoning_content") or ""),
                       response_sha256=hashlib.sha256(json.dumps(msg).encode()).hexdigest())
        except HTTPError as e:
            row.update(error=e.code)
        except Exception as e:
            row.update(error=type(e).__name__)
        row["seconds"] = round(time.monotonic() - start, 3)
        return row
    jobs = [(i, a) for i in ids for a in ARMS]
    random.Random(150).shuffle(jobs)
    with args.out.open("x") as f, concurrent.futures.ThreadPoolExecutor(3) as pool:
        for future in concurrent.futures.as_completed([pool.submit(run, j) for j in jobs]):
            row = future.result()
            print(json.dumps(row), file=f, flush=True)
            print(row["task"], row["effort"], row.get("error", row.get("usage")), row["seconds"], flush=True)


if __name__ == "__main__":
    main()
