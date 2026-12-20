"""Linux half of gh_upstream. Run only in a fresh, disconnected net namespace."""
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
from zipfile import ZipFile


def check(ok,reason):
    if not ok:raise ValueError("original Node tests: "+reason)


def copy(root,name,src,size,executable=False):
    dest=(root/name).resolve()
    check(dest.is_relative_to(root.resolve()) and dest!=root.resolve() and ".." not in Path(name).parts
          and not dest.name.startswith(".env") and size<48_000_000,"invalid file "+name)
    if dest.exists():
        # Three pinned npm packages use both package/./dist/x and package/dist/x.
        check(dest.is_file() and dest.stat().st_size==size and dest.read_bytes()==src.read(),
              "conflicting archive members")
        return
    dest.parent.mkdir(parents=True,exist_ok=True)
    with dest.open("xb") as out:
        shutil.copyfileobj(src,out)
    check(dest.stat().st_size==size,"file size")
    dest.chmod(0o755 if executable else 0o644)


def unpack(wheel,path):
    with tarfile.open(fileobj=io.BytesIO(wheel),mode="r:gz") as source:
        for e in source:
            if e.isdir():continue
            top,_,name=e.name.partition("/")
            check(e.isfile() and name and (top=="package" or path.parent.name=="@types" and top==path.name),
                  "invalid dependency member")
            copy(path,name,source.extractfile(e),e.size,bool(e.mode&0o111))


def validate(report,selection):
    names={Path(test["name"]).name for test in report["testResults"]}
    check(names==set(selection) and len(selection)==len(report["testResults"]) and
          report["numPassedTestSuites"]==report["numTotalTestSuites"]>=len(selection),
          "incomplete suites")
    n=0
    stats={}
    for suite in report["testResults"]:
        name=Path(suite["name"]).name
        cases=suite["assertionResults"]
        check(suite["status"]=="passed" and cases and all(c["status"]=="passed" for c in cases),name)
        stats[name]=len(cases)
        n+=len(cases)
    check(n==report["numTotalTests"]==report["numPassedTests"] and report["success"],"failed/skipped tests")
    return stats


def isolated(node,zz):
    # The launcher enters the namespace before any dependency is loaded.
    check(os.stat("/proc/self/ns/net").st_ino!=os.stat("/proc/1/ns/net").st_ino and
          [r.split(":",1)[0].strip() for r in Path("/proc/net/dev").read_text().splitlines()[2:]]==["lo"],
          "network isolation")
    subprocess.run(["/usr/sbin/ip","link","set","dev","lo","up"],check=True)
    digest="8142d37c6f2f372ef040419e7a111a6baf17df89f8078d02447d6c639ae20c1d"
    check(sha256(node.read_bytes()).hexdigest()==digest,"different Node release")
    os.umask(0o022)
    config=json.loads(zz.read("config"))
    # Production rejects a summary path under /tmp. Give the test runner a
    # normal, separate HOME to exercise its own secure fallback directory.
    with tempfile.TemporaryDirectory(prefix="survey-js-") as temp, tempfile.TemporaryDirectory(
            prefix="gh-unit-home-",dir="/var/tmp") as alt:
        root=Path(temp).resolve()
        nodepath=root/"node"
        shutil.copyfile(node,nodepath)
        nodepath.chmod(0o755)
        proj=root/config["folder"]
        check(proj.resolve().is_relative_to(root),"project directory")
        for m in zz.infolist():
            if not m.filename.startswith("repo/"):continue
            with zz.open(m) as stream:
                copy(root,m.filename[len("repo/"):],stream,m.file_size)
        for name,package in config["deps"].items():
            dest=proj/name
            check(dest.resolve().is_relative_to(proj/"node_modules"),"installation path")
            unpack(zz.read("packages/"+package),dest)
        home=root/"work"
        home.mkdir()
        os.chown(home,65534,65534)
        root.chmod(0o755)
        env=dict(PATH=str(root)+":/usr/bin:/bin",HOME=str(home),TMPDIR=str(home),LANG="C.UTF-8",
                 XDG_CACHE_HOME=str(home),NODE_ENV="test",CI="true",TZ="UTC",NO_COLOR="1")
        report=home/"result.json"
        cases=config["cases"]
        if config["folder"]=="containers/api-proxy" and len(cases)==33:
            args=["node_modules/jest/bin/jest.js","--ci","--no-cache","--runInBand","--json",
                  "--outputFile="+str(report),"--runTestsByPath",*cases]
        elif config["folder"]=="actions/setup/js" and len(cases)==3:
            # Keep the original Vitest setup, but fail on any attempt to execute
            # the unrelated Go work-queue CLI (CI supports a prebuilt binary).
            os.chown(alt,65534,65534)
            env["HOME"]=alt
            env["GH_AW_WORK_QUEUE_CLI"]="/usr/bin/false"
            for name in (".vite",".vite-temp",".vitest-cache"):
                writable=proj/"node_modules"/name
                writable.mkdir()
                os.chown(writable,65534,65534)
            args=["node_modules/vitest/vitest.mjs","run","--reporter=json","--outputFile="+str(report),
                  "--no-file-parallelism",*cases]
        else:raise ValueError("test manifest")
        done=subprocess.run([nodepath,*args],cwd=proj,env=env,user=65534,group=65534,extra_groups=[],
                            timeout=380,capture_output=True,text=True,errors="replace")
        if done.returncode or not report.is_file():
            if report.is_file():
                for suite in json.loads(report.read_bytes()).get("testResults",[]):
                    if suite.get("status")!="passed":
                        print(suite["name"],suite.get("message","")[:1200],file=sys.stderr)
                        for case in suite.get("assertionResults",[]):
                            if case.get("status")!="passed":
                                print(str(case.get("failureMessages",[]))[:1300],file=sys.stderr)
                                break
            print(done.stderr[-22000:],file=sys.stderr)
            print(done.stdout[-4000:],file=sys.stderr)
            raise ValueError("upstream tests exited "+str(done.returncode))
        stats=validate(json.loads(report.read_bytes()),cases)
        print(json.dumps({"suites":len(cases),"passed":sum(stats.values()),"counts":stats},sort_keys=True))


if __name__=="__main__":
    with ZipFile(io.BytesIO(sys.stdin.buffer.read())) as source:
        isolated(Path(sys.argv[1]).resolve(strict=True),source)
