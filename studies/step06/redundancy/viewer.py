"""Export a local, dependency-free evidence viewer. No commands or tool outputs are included."""
from pathlib import Path
import json
import sys

from .reader import HERE
from .verify import read_steps, verify


def render(target: Path):
    verify(HERE/"evidence")
    names = ("round issue arm ordinal step attempt resolved nano bucket prior changed pure_miss wrong_path "
             "clean_pass kind reasoning first_gate changed_later equal_patch submit after_gate first_edit_pass "
             "first_file terminal overlap").split()
    data = [[x[k] for k in names] for x in read_steps(HERE/"evidence")]
    source = (HERE/"viewer.html").read_text(encoding="utf8")
    content = json.dumps([names,data],separators=(",",":")).replace("<","\\u003c")
    target.parent.mkdir(exist_ok=True,parents=True)
    target.write_text(source.replace("__STEPS__",content),encoding="utf8")


if __name__=="__main__":
    render(Path(sys.argv[1]))
