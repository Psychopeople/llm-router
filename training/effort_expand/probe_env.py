"""Supplement only the pytest-less SymPy generation images, inside disposable containers."""
from __future__ import annotations

from contextlib import contextmanager
import re
import subprocess

from training.effort_pilot.prepare import check, fingerprint, sha
from training.effort_pilot.restore import isolated

# Pure Python wheels. The same versions are used for every branch, with no pip or network inside a testbed.
WHEELS = {
    "pytest-7.4.4": "b090cdf5ed60bf4c45261be03239c2c1c22df034fbffe691abe93cd80cea01d8",
    "exceptiongroup-1.2.2": "3111b9d131c238bec2f8f516e123e14ba243563fb135d3fe885990585aa7795b",
    "iniconfig-2.0.0": "b6a85871a79d2e3b22d2d1b94ac2824226a63c6b741c88f7ae975f18b6778374",
    "packaging-24.2": "09abb1bccd265c01f4a3aa3f7a7db064b36514d2cba19a2f694fe6150451a759",
    "pluggy-1.5.0": "44e1ad92c8ca002de6377e165f3e0f1be63266ab4d554740532335b9d75ea669",
    "tomli-2.0.1": "939de3e7a6161af0c887ef91b7d41a53e7c5a1ca976325f429cb46ea9bc30ecc",
}
PYTHON = "/opt/miniconda3/envs/testbed/bin/python"
INSTALL = """
import hashlib, io, sys, zipfile
content = sys.stdin.buffer.read()
if hashlib.sha256(content).hexdigest() != sys.argv[2]:
    raise ValueError('Wheel digest mismatch')
with zipfile.ZipFile(io.BytesIO(content)) as dist:
    dist.extractall(sys.argv[1])
"""
LAUNCHER = r"""
from pathlib import Path
import sys
path = Path(sys.executable).with_name('pytest')
with path.open("x") as file:
    file.write("#!"+sys.executable+"\nimport pytest\nraise SystemExit(pytest.console_main())\n")
path.chmod(0o755)
"""


def wheel(root, k):
    raw = (root/"wheels"/(k+"-py3-none-any.whl")).read_bytes()
    check(sha(raw) == WHEELS[k], "Wrong pytest probe dependency")
    return raw


def execute_in(env, script, *args, data=b""):
    subprocess.run(["docker","exec","-i",env.container_id,PYTHON,"-I","-c",script,*args],
                   input=data,capture_output=True,check=True,timeout=60)


def activate(root, env, base):
    isolated(env, base)
    probe = env.config.env["PYTHONPATH"]
    check(re.fullmatch(r"/tmp/router-probe-[0-9a-f]{32}",probe), "Wrong probe directory")
    for name, digest in WHEELS.items():
        execute_in(env, INSTALL, probe, digest, data=wheel(root,name))
    execute_in(env, LAUNCHER)


def after_clone(env, actual):
    if "pytest_bundle" in actual:
        check(actual["pytest_bundle"] == fingerprint(WHEELS), "Changed pytest testbed")
        # /tmp, including the observer and pinned packages, is already in the verified snapshot.
        execute_in(env, LAUNCHER)


@contextmanager
def workspace(root, instance, expected, image):
    from scripts import calibration_agent as agent
    if not instance["instance_id"].startswith("sympy__sympy-"):
        with agent.workspace(instance,expected) as result:
            yield result
        return

    # The suite creates a fresh worker per task and never starts another workspace in this process.
    original = agent.install_probe

    def install(env):
        original(env)
        activate(root,env,image)

    agent.install_probe = install
    try:
        with agent.workspace(instance,None) as (env, actual):
            agent.install_probe = original
            check(actual["image"] == image and actual["pytest"] == "7.4.4", "Unexpected overlay")
            actual["pytest_bundle"] = fingerprint(WHEELS)
            check(expected is None or expected == actual, "Changed SymPy testbed")
            yield env, actual
    finally:
        agent.install_probe = original
