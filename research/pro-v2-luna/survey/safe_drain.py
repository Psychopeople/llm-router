"""Build opt-in scheduler/relay variants for new runs. Never touch a live checkout."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def replace_once(src, before, after):
    if src.count(before)!=1:
        raise ValueError("unexpected deployment source")
    return src.replace(before, after)


def original():
    """Load the exact paired sources deployed by survey.fleet."""
    plan = json.loads((HERE/"versions.json").read_bytes())["files"]
    relay = (HERE.parent/"dynamic/channel.py").read_text(encoding="utf8")
    for i in (6,7,8):
        relay = relay.replace(f"2869{i}", f"2870{i}")
    src = {"run05.py":(HERE/"run05.py").read_text(encoding="utf8"), "channel.py":relay}
    if any(sha256(s.encode()).hexdigest()!=plan[name] for name,s in src.items()):
        raise ValueError("frozen scheduler or relay changed")
    return src


def adapt(src):
    schedule = replace_once(src["run05.py"], "            if stop.exists(): return False",
        """            # Stop admission first. Consume completed work, including its feedback.
            if stop.exists() and not (generating or verifying or backlog):
                return finished==set(arms)""")
    schedule = replace_once(schedule, "len(generating)>=gen_cap or pause.exists():",
                            "len(generating)>=gen_cap or pause.exists() or stop.exists():")
    schedule = replace_once(schedule, "                checked=time.monotonic()+25",
        """                checked=time.monotonic()+25
                if stop.exists() or pause.exists():continue""")
    # A lease already granted by /workflow/start must still be consumed. The
    # auxiliary scheduler also imports run05 and owns defer.lock while active.
    schedule = replace_once(schedule, "        proxy.terminate()\n        proxy.wait()",
        """        with open("defer.lock","a") as gate:
            fcntl.flock(gate,fcntl.LOCK_EX)
            proxy.terminate()
            proxy.wait()""")
    schedule = replace_once(schedule, '"channel.py",str(node)]', '"channel.py",str(node),str(os.getpid())]')
    relay = replace_once(src["channel.py"], '    while not Path("stop").exists():',
        """    # Only the scheduler ends its relay after all admitted work returns.
    import os
    owner=int(sys.argv[2])
    while os.getppid()==owner:""")
    result = {"run05.py":schedule, "channel.py":relay}
    for name, text in result.items():
        compile(text, name, "exec")
    return result


def export(destination):
    """Write the pair and version labels together into a new directory only."""
    src = original()
    prepared = adapt(src)
    pins = {name:dict(original=sha256(src[name].encode()).hexdigest(),
                      guarded=sha256(text.encode()).hexdigest()) for name,text in prepared.items()}
    destination.mkdir(exist_ok=False)
    for name,text in prepared.items():
        with (destination/name).open("xb") as f:
            f.write(text.encode())
    with (destination/"drain-provenance.json").open("x", encoding="utf8") as f:
        json.dump(pins,f,indent=2)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("new_directory", type=Path)
    export(parser.parse_args().new_directory)
