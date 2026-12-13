import os
from pathlib import Path
import subprocess
import sys

import pytest

from .deploy import FROZEN, install


def test_patched_private_gateway(tmp_path):
    if not (FROZEN / "source.txt").exists():
        pytest.skip("Original frozen v2 deployment is not available")
    home = tmp_path / "check"
    install(home)
    env = {**os.environ, "PYTHON_DOTENV_DISABLED": "1", "PYTHONUTF8": "1"}
    for key in ("ROUTER_CONFIG_PATH", "OPENAI_API_KEY", "PYTHONPATH"):
        env.pop(key, None)
    subprocess.run([sys.executable, "-B", "-m", "studies.step06.bridge.check_gateway"],
                   cwd=home, env=env, check=True, timeout=90)
