"""Prepare a temporary, offline gh-aw-firewall controller with its pinned dependencies.

Only --fetch downloads the npm tarballs. All runs check the original package-lock
integrity and independent file hashes, with no package manager lifecycle scripts.
"""
import argparse
import base64
from contextlib import contextmanager
from hashlib import new, sha256
import io
import json
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
import urllib.request

from . import gh_native as gh

ARCHIVE = "ad98df51721be41357aadf1a4d3f6515daf3a5c12c280c431ad9450f71766f0a"
NPM = {
    "ajv":"b2f0b3a893bbb8cc5efb6814f08b1499e19e31d5dd73683f5893382f48f6e7b3",
    "fast-deep-equal":"b019a0980f27638dc3f85836b0e478f188e00d7a6e5852c0819fa86f56e47b8f",
    "fast-uri":"86be033b406a7737c0521edc8fe3e15c7ac0cb6b5e509478cc9539a2efaa086c",
    "json-schema-traverse":"023222622df29fc274bde5d3590e47aa1d4a8e3c1d6e2aba029948ed79799b21",
    "require-from-string":"cb694a4965908f7775a0c757f00cf4e624d193cd71d77988fbcca0f597b88d82",
}
PACKAGES=Path(__file__).resolve().parents[1]/"local/survey05n/awf-packages"


def require(ok,reason):
    if not ok:
        raise ValueError("gh-aw pipeline: "+reason)


def unpack(blob,folder,prefix):
    seen=set()
    with tarfile.open(fileobj=io.BytesIO(blob),mode="r:gz") as source:
        for entry in source:
            if not entry.isfile() or not entry.name.startswith(prefix):
                continue
            name=entry.name[len(prefix):]
            dest=(folder/name).resolve()
            require(dest.is_relative_to(folder.resolve()) and not dest.is_symlink(),"archive path")
            if (dest.suffix not in {".js",".cjs",".json",".mjs"} and
                    not dest.name.startswith(("LICENSE","NOTICE"))):
                continue
            if dest.name.endswith(".test.js"):
                continue
            require(0<=entry.size<=20_000_000 and dest not in seen,"duplicate or oversized member")
            seen.add(dest)
            dest.parent.mkdir(parents=True,exist_ok=True)
            with dest.open("xb") as out:
                out.write(source.extractfile(entry).read())
    require(seen,"empty extraction")


def packages(lock,root,cache,fetch=False):
    for name,pin in NPM.items():
        rec=lock["node_modules/"+name]
        algo,enc=rec["integrity"].split("-",1)
        require(algo in ("sha1","sha512"),"unexpected integrity format")
        expected=base64.b64decode(enc,validate=True)
        tail=f'{name}/-/{name}-{rec["version"]}.tgz'
        require(rec["resolved"]=="https://packagefeedproxy.microsoft.io/npm/"+tail,"lockfile URL")
        path=cache/(expected.hex()+".tgz")
        if not path.is_file() and fetch:
            with urllib.request.urlopen("https://registry.npmjs.org/"+tail,timeout=60) as response:
                data=response.read(20_000_001)
        else:
            if not path.is_file():
                raise FileNotFoundError(f"Missing {name}. Run python -B -m survey.gh_pipeline_build --fetch")
            data=path.read_bytes()
        require(sha256(data).hexdigest()==pin and new(algo,data).digest()==expected,"wrong npm archive "+name)
        if not path.exists():
            cache.mkdir(parents=True,exist_ok=True)
            with path.open("xb") as out:
                out.write(data)
        unpack(data,root/"node_modules"/name,"package/")


@contextmanager
def workspace(fetch=False):
    source=gh.root()
    gh.verify(source,gh.JS)
    data=(source/"awf.tar.gz").read_bytes()
    require(sha256(data).hexdigest()==ARCHIVE,"wrong upstream archive")
    with TemporaryDirectory(prefix="survey-awf-") as temp:
        root=Path(temp)
        unpack(data,root,f"gh-aw-firewall-{gh.AWF}/containers/api-proxy/")
        require(gh.digest(root/"adaptive-select.js")==gh.JS["adaptive-select.js"],"different selector")
        lock=json.loads((root/"package-lock.json").read_bytes())
        packages(lock["packages"],root,PACKAGES,fetch)
        yield root


if __name__=="__main__":
    ap=argparse.ArgumentParser()
    ap.add_argument("--fetch",action="store_true")
    with workspace(ap.parse_args().fetch) as build:
        print("Controller",gh.digest(build/"routing-controller-pipeline.js"),"npm packages",len(NPM))
