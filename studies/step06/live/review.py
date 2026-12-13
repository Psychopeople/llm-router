"""Attach a complete, fresh patch to the export action. Never submit on behalf of the model."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time


OLD = "Inspect patch.txt in a separate action. Verify the file names and changes."
REVIEW = ("Inspect the attached patch and file names. If no complete preview appears, "
          "read patch.txt separately. After edits, export and inspect again.")
MARKER = "[Complete patch.txt and git status --short]"
LIMIT = 10_000


def instructions(template):
    start = "using three separate actions, in order:"
    if template.count(start) != 1 or template.count(OLD) != 1:
        raise ValueError("Unexpected submission protocol")
    return template.replace(start, "as follows:").replace(OLD, REVIEW)


def export_paths(command):
    match = re.fullmatch(r"(?:cd /testbed && )?git diff -- ([A-Za-z0-9_./ -]+) > patch\.txt", command)
    if not match:
        return ()
    paths = tuple(match[1].split(" "))
    return paths if all(p and not p.startswith(("-", "/")) and
                        not set(p.split("/")) & {"", ".", "..", "patch.txt", ".git"} for p in paths) else ()


# Static program runs in the episode container. No interpolation of shell arguments.
# Compatible with old testbed interpreters. Limit all captured diff/status output.
READ = r"""
import json, os, stat, subprocess, sys

def capture(args, limit):
    p = subprocess.Popen(['git', '--no-pager'] + args, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, env=dict(os.environ, GIT_OPTIONAL_LOCKS='0'))
    value = p.stdout.read(limit + 1)
    if len(value) > limit:
        p.kill()
        p.wait()
        raise ValueError('limit')
    if p.wait():
        raise ValueError('git')
    return value

os.chdir('/testbed')
fd = os.open('patch.txt', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
with os.fdopen(fd, 'rb') as f:
    before = os.fstat(fd)
    if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size < 10000:
        raise ValueError('invalid')
    data = f.read(10000)
    if not data.startswith(b'diff --git ') or data != capture(['diff', '--no-ext-diff', '--'] + sys.argv[1:], 9999):
        raise ValueError('changed')
    status = capture(['status', '--short'], 2048)
    after = os.stat('patch.txt', follow_symlinks=False)
    def signature(st):
        return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns
    if signature(before) != signature(after):
        raise ValueError('stale')
print(json.dumps([data.decode('utf-8'), status.decode('utf-8')]))
"""


def snapshot(docker, env, python, paths):
    result = docker(env, python, "-I", "-S", "-", *paths, stdin=READ)
    return json.loads(result.stdout)


def attach(model, read, log):
    """Scope the hook to one model instance. Original tool ID, raw result and progress remain intact."""
    original = model.format_observation_messages

    def format_preview(message, outputs, template_vars=None):
        ordinary = original(message, outputs, template_vars)
        actions = message.get("extra", {}).get("actions", [])
        if len(actions) != 1 or len(outputs) != 1 or len(ordinary) != 1:
            return ordinary
        paths = export_paths(actions[0]["command"])
        result = outputs[0]
        if not paths or result.get("returncode") != 0 or result.get("exception_info") or result.get("output"):
            return ordinary
        before = time.monotonic()
        event = dict(request=model.current["calibration_id"], outcome="fallback")
        try:
            patch, status = read(paths)
            if not isinstance(patch, str) or not patch.startswith("diff --git ") or not isinstance(status, str):
                return ordinary
            shown = MARKER + "\n" + patch + "\n" + status
            if len(shown) >= LIMIT or "\x00" in shown:
                return ordinary
            preview, = original(message, [dict(result, output=shown)], template_vars)
            if shown not in preview["content"]:
                return ordinary
            event.update(outcome="attached", digest=hashlib.sha256(patch.encode()).hexdigest(),
                         patch_bytes=len(patch.encode()), chars=len(shown))
            return [dict(ordinary[0], content=preview["content"])]
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
            return ordinary
        finally:
            log(dict(event, elapsed_ms=round(1000*(time.monotonic()-before), 3)))

    model.format_observation_messages = format_preview
