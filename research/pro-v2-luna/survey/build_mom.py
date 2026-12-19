"""Build upstream vLLM decision+DSL and projection functions from the frozen archive."""
from hashlib import sha256
from pathlib import Path
import hashlib,io,os,shutil,subprocess as sp,tarfile
import sys
HERE=Path(__file__).resolve().parent
LOCAL=HERE.parent/"local"
BUILD=LOCAL/"survey05"/"vllm"
PIN="85ec9a31b215bb3ea6e8da07e2217dede44d8ad3"
ARCHIVE="d5ab186a5980755f9a11577ad64b9f6947ba6e130cf9208937a8eaed1455aaf9"
RECIPE="e69398838dada8502232d5041be07a1f5421089a9d98ebccf55f917392ad6386"
def extract():
    with (LOCAL/"vsr"/"vsr.tgz").open("rb") as f:
        assert hashlib.file_digest(f,"sha256").hexdigest()==ARCHIVE
    with tarfile.open(LOCAL/"vsr"/"vsr.tgz") as tar:
        for m in tar:
            if not m.isfile(): continue
            base,rel=m.name.split("/",1)
            assert base=="semantic-router-"+PIN
            if rel=="config/recipes/built-in/latest/mom-v1/recipe.dsl":
                out=BUILD/"recipe.dsl"
            elif rel=="LICENSE": out=BUILD/"LICENSE"
            elif rel.startswith("src/semantic-router/") and (rel.endswith(("/go.mod","/go.sum")) or
                    ("/pkg/" in rel and "/testdata/" not in rel and not rel.endswith("_test.go") and m.size<5000000)):
                out=BUILD/rel.removeprefix("src/semantic-router/")
            else: continue
            assert out.resolve().is_relative_to(BUILD.resolve())
            out.parent.mkdir(parents=True,exist_ok=True)
            out.write_bytes(tar.extractfile(m).read())
def main():
    if "--extract" in sys.argv or not (BUILD/"go.mod").exists():extract()
    target=BUILD/"survey"
    target.mkdir(exist_ok=True)
    recipe=BUILD/"recipe.dsl"
    if not recipe.exists(): recipe=LOCAL/"vsr"/"recipe.dsl"
    assert sha256(recipe.read_bytes()).hexdigest()==RECIPE
    shutil.copyfile(recipe,target/"recipe.dsl")
    source=BUILD/"pkg"/"classification"
    for item in ("classifier_projection_inputs.go","classifier_projection_outputs.go"):
        data=(source/item).read_bytes()
        assert data.startswith(b"package classification")
        (target/item).write_bytes(data.replace(b"package classification",b"package main",1))
    keys=(source/"classifier_signal_group_resolution.go").read_text(encoding="utf8")
    start=keys.index("func signalConfidenceKey(")
    (target/"keys.go").write_text("package main\n"+keys[start:keys.index("\n}",start)+2])
    shutil.copyfile(HERE/"mom_main.go",target/"main.go")
    tool=LOCAL/"vsr"/"go"/"bin"/("go.exe" if os.name=="nt" else "go")
    for system in ["linux","windows"]:
        out=BUILD.parent/("mom-native"+(".exe" if system=="windows" else ""))
        env=dict(os.environ,CGO_ENABLED="0",GOOS=system,GOARCH="amd64",GOMAXPROCS="3",
                 GOPATH=str(BUILD)+"-deps",GOCACHE=str(LOCAL/"vsr"/"gocache"))
        sp.run([str(tool) if tool.exists() else "go","build","-trimpath","-ldflags=-s -w","-o",str(out),"./survey"],env=env,cwd=BUILD,check=True)
        print(out.name,sha256(out.read_bytes()).hexdigest(),flush=True)
if __name__=="__main__":main()
