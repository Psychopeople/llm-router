"""Attach decision hooks to the previous worker without changing mini, the template or the verifier."""
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import time

here = Path(__file__).resolve().parent
home = here.parent
os.chdir(home)
sys.path.insert(0, str(home))
from decision import Decisions

assert sha256(Path("worker_compare.py").read_bytes()).hexdigest()=="97a732cf784afd9308a16ec03d0315348967d1f9ccab12988b07cb3b6588bdb0"
assert sha256(Path("mini.yaml").read_bytes()).hexdigest()=="7275afa9920a6fb1b9ec66ab74cee44121db9b0276bb9fa90f5ec0597e523a45"
os.environ.update(LUNA_ARM="low", LUNA_PORT="28698")
import worker_compare as base

mode, arm = sys.argv[1:3]
assert arm in ("ladder", "session")


def append(path, row):
    with path.open("a") as f:
        print(json.dumps(row), file=f)


class DynamicModel(base.RoutedModel):
    def query(self, messages, **kwargs):
        self.original = messages
        self.prior = self.current
        self.dispatched = False
        return super().query(messages, **kwargs)

    def _query(self, messages, **kwargs):
        if self.dispatched:
            raise RuntimeError("implicit duplicate request")
        self.dispatched = True
        choice = router.decide(self.original, self.prior)
        level = choice["effort"]
        self.profile = base.worker_profile(base.plan, level)
        self.config.model_name = level
        self.current.update(policy=arm, effort=level)
        append(self.directory / "choices.jsonl", {**self.current, **choice})
        return super()._query(messages, **kwargs)


def build(task, directory, config):
    session = sha256(f"{here.name}/{arm}/{task}".encode()).hexdigest()[:32]
    kw = config["model"]["model_kwargs"]
    assert "reasoning_effort" not in kw and "reasoning" not in kw and kw["num_retries"]==0
    assert kw["api_base"]=="http://127.0.0.1:28698/v1"
    return DynamicModel(profile=base.profile, output_dir=directory, protocol="native",session=session,
                        model_name="low",**config["model"])


base.model = build


def verify(i, task, image, directory):
    row = base.measure(task, directory)
    if row["image"] != image or not image.endswith("@"+json.loads(Path("pins.json").read_bytes())[task]):
        raise ValueError("image digest")
    # The host can grant each arm its own verifier slot. The container,
    # resource limits, patch and official script are identical in either case.
    # Pair 47 saturates a 7.35 GiB host with two simultaneous 4 GiB containers.
    parallel = (here/"parallel-verify").exists() and i != 47
    slot = f"verify-{arm}.lock" if parallel else "verify.lock"
    with (here/slot).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        begin = time.monotonic()
        reward = base.verify(task, image, directory)
        row.update(index=i, arm=arm, resolved=reward, verify_s=round(time.monotonic()-begin, 2))
        tmp = directory/"done.tmp"
        tmp.write_text(json.dumps(row))
        tmp.replace(directory/"done.json")


if mode == "smoke":
    import litellm
    import tempfile
    levels=[]
    def fake(*args,**kw):
        assert "reasoning_effort" not in kw
        levels.append(kw["model"])
        n=len(levels)
        return litellm.ModelResponse(model="gpt-6-luna", choices=[dict(index=0, finish_reason="tool_calls",
            message=dict(role="assistant",content="",tool_calls=[dict(id=str(n),type="function",
            function=dict(name="bash",arguments='{"command":"pytest"}'))]))],
            usage=dict(prompt_tokens=100,completion_tokens=10,total_tokens=110,
                       prompt_tokens_details={"cached_tokens":0,"cache_write_tokens":0},completion_tokens_details={"reasoning_tokens":1}))
    litellm.completion=fake
    router=Decisions(arm,here)
    with tempfile.TemporaryDirectory() as scratch:
        m=build("check",Path(scratch),base.setup())
        messages=[dict(role="user",content="offline")]
        for j in range(4):
            result=m.query(messages)
            ok=j==2
            messages.extend([result,dict(role="tool",tool_call_id=str(j+1),
                content=json.dumps(dict(returncode=0 if ok else 1,output="1 passed in 0.1s" if ok else "1 failed in 0.1s")),
                extra={"returncode":0 if ok else 1})])
        assert levels==["low","medium","high","medium"],levels
        print("SMOKE OK",arm,levels)
    router.close()
else:
    assert mode in ("run","verify-only")
    i=int(sys.argv[3])
    image=sys.argv[4]
    task=base.cases[i]["id"]
    directory=here/"runs"/arm/task
    directory.mkdir(exist_ok=True,parents=True)
    with (directory/"worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX|fcntl.LOCK_NB)
        if (directory/"done.json").exists():
            sys.exit(0)
        if not (directory/"generated.json").exists():
            if mode=="verify-only":
                raise RuntimeError("verification requires an existing generated patch")
            if (directory/"choices.jsonl").exists() or (directory/"attempts.jsonl").exists():
                raise RuntimeError("review incomplete generation before retry")
            router=Decisions(arm,here)
            try:
                base.run(task,image,directory)
            finally:
                router.close()
        verify(i,task,image,directory)
