"""One long-lived Go process per task; the wire protocol contains no benchmark labels."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import time

if __package__:
    from .evidence import batch
else:
    from evidence import batch


class Decisions:
    def __init__(self, arm, folder, binary="router"):
        assert arm in ("ladder", "session")
        self.proc = subprocess.Popen([str((folder / binary).resolve()), arm, str(folder / "prior.json")],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.first = True

    def close(self):
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.proc.stdout.close()

    def decide(self, messages, previous):
        start = time.perf_counter_ns()
        info = batch(messages)
        if self.first != (info["kind"] == "opening"):
            raise ValueError("Unexpected request boundary")
        self.first = False
        usage = previous.get("usage") or {}
        info.update(prompt=usage.get("prompt_tokens", 0), output=usage.get("completion_tokens", 0),
                    cached=(usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0),
                    micro=round(previous.get("estimate", 0)*1e6))
        encoded = json.dumps(info, separators=(",", ":")).encode()
        self.proc.stdin.write(encoded+b"\n")
        self.proc.stdin.flush()
        answer = json.loads(self.proc.stdout.readline())
        assert answer["effort"] in ("low","medium","high")
        for call in info["calls"]:
            call["output_hash"] = sha256(call.pop("output").encode("utf8","surrogatepass")).hexdigest()
        return dict(**answer, evidence=info, input_sha256=sha256(encoded).hexdigest(),
                    latency_us=round((time.perf_counter_ns()-start)/1000))
