"""One capability check in the task shell. No model probe or on-the-fly command rewrite."""
from __future__ import annotations

import subprocess
import time


PROBE = r"""for bin in rg grep find; do
    if type -P "$bin" >/dev/null 2>&1; then printf '%s=1\n' "$bin"; else printf '%s=0\n' "$bin"; fi
done"""


def detect(execute):
    before = time.monotonic()
    result = {"available": None}
    try:
        reply = execute({"command": PROBE}, timeout=8)
        if reply.get("returncode") == 0 and not reply.get("exception_info"):
            lines = reply["output"].splitlines()
            programs = ("rg", "grep", "find")
            if len(lines) == 3 and all(s in (k+"=0", k+"=1") for k, s in zip(programs, lines)):
                result["available"] = [s[:-2] for s in lines if s.endswith("=1")]
    except (OSError, KeyError, AttributeError, subprocess.SubprocessError):
        result["available"] = None
    return dict(result, elapsed_ms=round(1000*(time.monotonic()-before), 3))


def instructions(template, capabilities):
    tools = capabilities["available"]
    if tools is None or "rg" in tools:
        return template
    alternatives = [item for item in ("grep", "find") if item in tools] + ["Python"]
    hint = "Search with " + " or ".join(alternatives) + ". This container has no rg (ripgrep)."
    marker = "You can use temporary scripts outside the repository."
    if template.count(marker) != 1:
        raise ValueError("Unexpected task instructions")
    return template.replace(marker, marker + "\n" + hint)
