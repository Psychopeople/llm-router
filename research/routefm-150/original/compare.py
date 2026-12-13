"""Freeze task-only predictions before the holdout, then evaluate from paid paired runs."""
from pathlib import Path
import hashlib, json, sys, importlib.util
from assemble import collect, root, cases
import numpy as np

spec=importlib.util.spec_from_file_location("study",root.parent/"evaluate.py")
study=importlib.util.module_from_spec(spec)
spec.loader.exec_module(study)
study.root=root
study.cases=list(cases.values())
study.support=study.ids("profile")
assert len(set(study.support))==100 and set(study.support).isdisjoint(study.test)
assert len(study.support)==100 and set(study.test)=={t for t,c in cases.items() if c["split"]=="test"}
study.out=root/"results"
def fingerprint(paths):
    return hashlib.sha256(b"".join(p.read_bytes() for p in paths)).hexdigest()

counts,table=collect()
assert counts["profile"]==100
directory=study.out
phase=sys.argv[1]
hashfile=directory/"freeze.sha256"
artifacts=[directory/"profiles.npz",directory/"frozen.json",root/"cases.json"]
if phase=="freeze":
    assert not counts["test"] and not hashfile.exists()
    study.freeze(Path(sys.argv[2]))
    hashfile.write_text(fingerprint(artifacts))
else:
    assert phase=="results" and counts["test"]==50
    assert hashfile.read_text()==fingerprint(artifacts)
    profile=np.load(artifacts[0])
    y,nano=study.labels("profile")
    assert np.array_equal(profile["solved"],y) and np.array_equal(profile["cost_nano"],nano)
    study.results()
