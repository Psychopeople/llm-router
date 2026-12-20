"""Build an isolated coding-agent adapter around the frozen 004 Go engine."""
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from unittest.mock import patch

from dynamic import build as original
from survey.plan import PRIOR_SHA

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CACHE = ROOT/"local"/"policy07"
GO = ROOT/"local"/"vsr"/"go"/"bin"/("go.exe" if os.name == "nt" else "go")


def adapt(source):
    # Only the 004 driver is extended. Do not rewrite the old session or ladder cases.
    for marker, addition in (
        ("type Call struct {\n", "\tActivity\n"),
        ("type Decision struct {\n", '\tGuard *Protection `json:"guard,omitempty"`\n'),
        ("type Engine struct {\n", "\tguard codingState\n"),
        ('\tswitch {\n\tcase e.policy == "ladder":', None),
    ):
        if source.count(marker) != 1:
            raise ValueError(f"Unrecognized 004 source at {marker!r}")
        if addition is None:
            source = source.replace(marker, '\tswitch {\n\tcase e.policy == "bidir":\n'
                                    '\t\top = e.coding(in, &d, now, valid)\n\tcase e.policy == "ladder":')
        else:
            source = source.replace(marker, marker + addition)
    return source


def build():
    CACHE.mkdir(exist_ok=True, parents=True)
    go = str(GO) if GO.exists() else shutil.which("go")
    if not go:
        raise FileNotFoundError("Go 1.23+ required")
    env = dict(os.environ, GOCACHE=str(ROOT/"local"/"vsr"/"gocache"), GOMAXPROCS="4",
               GOPROXY="off", CGO_ENABLED="0", GOARCH="amd64", GOWORK="off", GOTOOLCHAIN="local")
    with tempfile.TemporaryDirectory(dir=CACHE) as scratch:
        tmp = Path(scratch)
        with patch.object(original, "CACHE", tmp):
            # source() checks the SHA-256 of the pinned upstream files before copying.
            work = original.source()
        if sha256((tmp/"prior.json").read_bytes()).hexdigest() != PRIOR_SHA:
            raise ValueError("Unexpected 004 priors")
        driver = work/"router.go"
        driver.write_text(adapt(driver.read_text(encoding="utf8")), encoding="utf8", newline="\n")
        for file in ("release.go", "release_test.go"):
            shutil.copyfile(HERE/file, work/file)
        for file in (work/"sessionpolicy").glob("*.go"):
            if file.read_bytes() != (original.SOURCE/"sessionpolicy"/file.name).read_bytes():
                raise ValueError(file.name)
        subprocess.run([go, "test", "-count=1", "./..."], cwd=work, env=env, check=True)
        outputs = ["prior.json"]
        for target in ("linux", "windows"):
            name = "router.exe" if target == "windows" else "router"
            subprocess.run([go, "build", "-trimpath", "-o", str(tmp/name), "."],
                           cwd=work, env=dict(env, GOOS=target), check=True)
            outputs.append(name)
        for name in outputs:
            (tmp/name).replace(CACHE/name)
            print(sha256((CACHE/name).read_bytes()).hexdigest(), name)


if __name__ == "__main__":
    build()
