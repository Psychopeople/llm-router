# SPDX-License-Identifier: Apache-2.0
# Adapted from NVIDIA Switchyard 91549522, copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES.
# Python port for the mini-SWE-agent bash protocol. See stage.md for scope and notices.
"""Stage pool routing from the visible chronological prefix of one mini episode."""
from __future__ import annotations

from collections import Counter, deque
import json
from math import tanh
import re
import shlex
import struct

EFFORTS = ("low", "medium", "high")
WINDOW = 3
HOLD = 2
THRESHOLD = 0.5

# ToolSignals uses f32 severity before projecting it onto f64 score dimensions.
SOFT, HARD = struct.unpack("ff", struct.pack("ff", 0.3, 0.7))
_CRITICAL = ("out of memory", "memoryerror", "cannot allocate memory")
_HARD = (
    ("connection refused", "connectionrefusederror", "econnrefused"),
    ("traceback (most recent call last)",),
    ("modulenotfounderror:", "importerror:", "no module named "),
    ("command not found", "/usr/bin/env: "),
    ("assertionerror",), ("valueerror:",), ("syntaxerror:",),
    ("timed out", "timeouterror", "timeout expired", "deadline exceeded"),
    ("filenotfounderror:", "no such file or directory", "file does not exist"),
)
_DIAGNOSTIC = re.compile("error|exception|panic|failed|timed out|timeout|connection refused|"
                         "cannot allocate memory|out of memory|not found")
_NONZERO = re.compile(r"(?:exit (?:code|status)|exited with (?:code|status))[\s:='\"\x60]*0*[1-9]")
_COMPILE = re.compile(r"(?m)^[ \t]*(?:(?:error: )?compilation failed$|error: could not compile(?:$| )|error\[e[0-9]+\]:)")
_EXCEPTION = re.compile(r"(?m)^[ \t]*(?:type|reference|range|runtime|key|attribute)error:")
_PATCH = re.compile(r"(?m)^[ \t]*(?:(?:error: )?patch failed:|invalid context)|: patch does not apply")
_READ_TOOLS = set("read view read_file search_files glob grep find ls".split())
_READ_COMMANDS = set(("cat rg nl jq pwd tree sed grep ls find head tail wc diff which ps df du stat file "
                      "less more readlink realpath basename dirname printenv").split())
_INSPECTIONS = set(("cat grep ls nl head tail wc pwd stat file du df which type diff cmp jq uniq cut "
                    "readlink realpath tree basename dirname printenv echo printf less more test [ ps "
                    "pgrep pkg-config strings uname od true : cd pstree sha256sum sha1sum md5sum lsof "
                    "tr free id namei whoami paste ss getent").split())
_GIT_READ = set(("status log show blame ls-files ls-remote rev-parse merge-base grep describe show-ref "
                 "check-ignore rev-list ls-tree diff-tree version").split())
_WRAPPERS = {
    "sudo": "-u -g -h -p -C -T --user --group --host", "env": "-u --unset -C --chdir",
    "command": "", "nohup": "", "exec": "-a", "time": "-f --format -o --output",
    "timeout": "-s --signal -k --kill-after",
    "xargs": "-n --max-args -P --max-procs -I --replace -d --delimiter -L --max-lines -s --max-chars",
}
_SHELLS = {"sh", "bash", "dash", "zsh", "ksh"}


def _object(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return {}
    return value if isinstance(value, dict) else {}


def _segments(command, patch_mode=False):
    """Split on unquoted shell separators, keeping script strings and heredocs inert."""
    quote, escape, start, inspect = "", False, 0, True
    parts, comment = [], False
    for i, ch in enumerate(command):
        if comment:
            if ch == "\n":
                start, comment = i+1, False
        elif escape:
            escape = False
        elif ch == "\\" and quote != "'":
            escape = True
        elif quote == ch:
            quote = ""
        elif not quote and ch in "'\"":
            quote = ch
        elif patch_mode and not quote and (command.startswith("<<", i) or
             (ch == "#" and (i == 0 or command[i-1].isspace() or command[i-1] in ";|&()"))):
            if command[start:i].strip():
                parts.append(command[start:i].strip())
            if ch == "<":
                return parts, False
            comment = True
        elif not quote and ch in "\n;|&":
            if command[start:i].strip():
                parts.append(command[start:i].strip())
            start = i + 1
        elif (quote != "'" and ch in "$\x60") or (not quote and ch in "<>(){}#"):
            inspect = False
    if not comment and command[start:].strip():
        parts.append(command[start:].strip())
    return parts, inspect and bool(parts) and len(command.encode("utf8", "surrogatepass")) <= 16384


def _skip_opts(args, values):
    i = 0
    while i < len(args) and args[i].startswith("-") and args[i] != "-":
        word = args[i]
        i += 2 if word in values else 1
        if word == "--":
            break
    return args[i:]


def _git_read(args):
    args = _skip_opts(args, ("-C", "-c", "--git-dir", "--work-tree", "--namespace"))
    if not args:
        return False
    op, rest = args[0], args[1:]
    first = rest[0] if rest else ""
    if op == "diff":
        return "--check" not in rest
    if op == "remote":
        return not rest or rest in (["-v"], ["--verbose"]) or first == "get-url"
    if op == "tag":
        return first in ("", "-l", "--list")
    if op == "branch":
        return set(rest) <= {"-a", "-r", "--all", "--list", "--show-current", "-v", "-vv", "--verbose"}
    return (op in _GIT_READ or (op == "config" and first in ("--get", "--get-all", "--list", "-l"))
            or (op, first) in (("worktree", "list"), ("submodule", "status")))


def _inspection(args, depth=0):
    if depth > 20:
        return False
    while args and re.match(r"^[A-Za-z_]\w*=", args[0], re.ASCII):
        args = args[1:]
    if not args:
        return False
    cmd = re.sub(r"^/(?:usr/(?:local/)?|opt/homebrew/)?s?bin/", "", args[0])
    opts = args[1:]
    if cmd in _WRAPPERS:
        if cmd == "env" and any(x.startswith("--split-string") or re.match(r"^-[^-]*S", x) for x in opts):
            return False
        rest = _skip_opts(opts, _WRAPPERS[cmd].split())
        return (cmd == "env" and not rest) or _inspection(rest[1:] if cmd == "timeout" else rest, depth+1)
    if cmd in _SHELLS:
        if len(opts) < 2 or not re.match(r"^-[^-]*c", opts[0]):
            return False
        parts, safe = _segments(opts[1])
        return safe and all(_inspection(shlex.split(p), depth + 1) for p in parts)
    if cmd == "git":
        return _git_read(opts)
    if cmd in _INSPECTIONS or opts in (["--help"], ["--version"]):
        return True
    if cmd == "find":
        return not set(opts).intersection("-delete -exec -execdir -ok -okdir -fprint -fprint0 -fprintf".split())
    if cmd == "fd":
        return not any(x.startswith("--exec") or re.match(r"^-[^-]*[xX]", x) for x in opts)
    if cmd == "sed":
        return (len(opts) >= 2 and opts[0] == "-n" and bool(re.fullmatch(r"[0-9,$]+p", opts[1]))
                and not any(x.startswith("-") for x in opts[2:]))
    if cmd == "rg":
        return not any(x.startswith("--pre") for x in opts)
    if cmd == "sort":
        return not any(x.startswith(("--compress-program", "--output", "-o")) for x in opts)
    if cmd == "xxd":
        return not set(opts).intersection({"-r", "-revert"})
    if cmd == "go":
        return bool(opts) and opts[0] in ("list", "doc", "env", "version") and not {"-w", "-u"}.intersection(opts)
    return cmd in ("docker", "podman") and bool(opts) and opts[0] in ("ps", "version")


def _patch_invocation(command, depth=0):
    """Patch commands can sit behind launchers. Stop at heredoc bodies and shell comments."""
    if depth > 20 or "patch" not in command:
        return False
    for part in _segments(command, patch_mode=True)[0]:
        try:
            words = shlex.split(part)
        except ValueError:
            continue
        for d in range(depth, 21):
            while words and re.match(r"^[A-Za-z_]\w*=", words[0], re.ASCII):
                words = words[1:]
            if not words:
                break
            cmd, args = words[0].rsplit("/", 1)[-1], words[1:]
            if cmd in ("apply_patch", "patch"):
                return True
            if cmd in _WRAPPERS:
                rest = _skip_opts(args, _WRAPPERS[cmd].split())
                before = args[:len(args)-len(rest)]
                if ("--help" in before or "--version" in before
                        or (cmd == "command" and any(re.match("^-[^-]*[vV]", a) for a in before))
                        or (cmd == "env" and any(a.startswith("--split-string") or re.match("^-[^-]*S", a)
                                                 for a in before))):
                    break
                words = rest[1:] if cmd == "timeout" else rest
                continue
            if cmd in _SHELLS:
                it = iter(args)
                for option in it:
                    if not option.startswith("-") or option in ("-", "--") or re.match("^-[^-]*n", option):
                        break
                    if option.startswith("--") and option not in ("--login", "--noprofile", "--norc",
                                                                   "--rcfile", "--init-file"):
                        break
                    if option in ("--rcfile", "--init-file") or re.match("^-[^-]*[oO]", option):
                        v = next(it, None)
                        if v is None or ("o" in option and v == "noexec"):
                            break
                    if re.match("^-[^-]*c", option):
                        if _patch_invocation(next(it, ""), d+1):
                            return True
                        break
            break
    return False


def _bash(command):
    parts, safe = _segments(command)
    try:
        if safe and all(_inspection(shlex.split(p)) for p in parts):
            return "read", True
    except ValueError:
        pass
    text = command.lower()
    if (any(x in text for x in ("cat >", "echo >", "tee ", "printf >", "> /", "<< 'eof'", "<<eof",
                                "<<'eof'", "<< eof"))
            or ("python" in text and any(x in text for x in ("write_text(", "writelines(", ".write(")))):
        return "write", False
    edit = _patch_invocation(command) or any(x in text for x in (
        "sed -i", "sed --in-place", "awk -i inplace", "awk 'inplace=1'", "perl -i", "perl -p -i", "perl -pi"))
    read = any(x in text for x in ("cat /", "cat ./", "cat ../", "grep ", "ls ", "find ", "head ",
                                   "tail ", "wc ", "diff ", "which ", "ps ", "df ", "du ", "stat ",
                                   "file ", "less ", "more "))
    for part in parts:
        words = part.lower().split()
        if words[:1] == ["env"]:
            words = _skip_opts(words[1:], ())
        while words and "=" in words[0] and not words[0].startswith("="):
            words = words[1:]
        if not words:
            continue
        op = words[0].rsplit("/", 1)[-1]
        args = words[1:]
        sub = args[0] if args else ""
        if (op in ("cp", "mkdir", "touch", "install")
                or (op in _READ_COMMANDS | {"echo", "printf", "git"} and {">", ">>"}.intersection(args))
                or (op == "node" and re.search(r"(?:write|append)file(?:sync)?\(", text))):
            return "write", False
        edit |= bool(op in ("mv", "rm")
                     or (op == "git" and sub in ("apply", "am", "restore"))
                     or (op == "gofmt" and "-w" in args)
                     or (op == "perl" and re.match("^-[a-z0-9]*i", sub))
                     or (op == "black" and "--check" not in args)
                     or (op == "cargo" and sub == "fmt" and "--check" not in args)
                     or ("prettier" in words and "--write" in args)
                     or ("ruff" in words and (("format" in args and "--check" not in args)
                                              or ("check" in args and "--fix" in args))))
        read |= (op in _READ_COMMANDS or op == "type" or part == "env" or (op == "command" and sub == "-v")
                 or (op == "git" and _git_read(args)))
    return ("edit" if edit else "read" if read else "other"), False


def _tool(call):
    fn = _object(call.get("function"))
    name = str(fn.get("name", "")).lower()
    arg = _object(fn.get("arguments")).get("command")
    if name == "bash" and isinstance(arg, str):
        return _bash(arg)
    if name in _READ_TOOLS:
        return "read", True
    if name in ("write", "create_file", "new_file", "write_file"):
        return "write", False
    if name in ("edit", "multiedit", "notebookedit", "str_replace", "apply_patch", "patch"):
        return "edit", False
    if name in ("todowrite", "todo_write", "todo", "update_plan", "todo_list"):
        return "plan", False
    return "other", False


def _error(message, inspection):
    # Only the visible payload and return code can contribute. Never read extra.raw_output.
    content = message.get("content")
    doc = _object(content)
    output = "\n".join(doc[k] for k in ("output", "output_head", "output_tail") if isinstance(doc.get(k), str))
    if not doc and isinstance(content, str):
        output = content
    code = doc.get("returncode", doc.get("exit_code", _object(message.get("extra")).get("returncode")))
    nonzero = type(code) is int and code != 0
    explicit = message.get("is_error") is True or doc.get("success") is False or bool(doc.get("error"))
    text = output.lower()
    if inspection and (not (nonzero or explicit) or "no such file or directory" in text or "file does not exist" in text):
        return 0.0, None
    critical = any(p in text for p in _CRITICAL)
    hard = tuple(i for i, group in enumerate(_HARD) if any(p in text for p in group))
    soft = nonzero or "returned non-zero" in text or bool(_NONZERO.search(text))
    extra = (explicit, bool(_COMPILE.search(text)),
             bool(_EXCEPTION.search(text) and ("\n    at " in text or "\n  at " in text)),
             bool(re.search("(?m)^[ \t]*panic: runtime error:", text)
                  and ("\ngoroutine " in text or "[signal sig" in text)),
             bool(_PATCH.search(text)), bool(re.search(r"(?m): not found[ \t]*$", text)))
    if not (critical or hard or any(extra)):
        return SOFT if soft else 0.0, None
    lines = text.splitlines()
    diagnostic = next((l for l in lines if _DIAGNOSTIC.search(l)), None)
    if diagnostic is None:
        diagnostic = next((l for l in lines if l.strip()), "")
    normalized = " ".join("<path>" if w.startswith("/") or "/src/" in w or "/tmp/" in w
                          else re.sub("[0-9]+", "#", w) for w in diagnostic.split())[:240]
    return 1.0 if critical else HARD, (critical, hard, soft, extra, normalized)


def _pool(value):
    """Equal cells, closed ambiguity bands, efficient-first adjacent lower anchor."""
    if not 0 <= value <= 1:
        raise ValueError("stage score outside [0,1]")
    bounds, anchors = (0., 1/3, 2/3, 1.), (0., .5, 1.)
    i = int(value > bounds[1]) + int(value > bounds[2])
    a = anchors[i]
    b = bounds[i if value < a else i + 1]
    confidence = 1. if value == a else (value - b) / (a - b)
    ambiguous = any(m - THRESHOLD * (m - anchors[j]) <= value <=
                    m + THRESHOLD * (anchors[j+1] - m) for j, m in enumerate(bounds[1:3]))
    if ambiguous:
        return ("low" if value < .5 else "medium"), confidence, "fall_open"
    return EFFORTS[i], confidence, "dimensions"


def _pick(depth, operations, errors, previous, hold):
    if hold and previous != "medium":
        return dict(effort=previous, reason="endpoint_hold", hold=hold-1, confidence=1.)
    severity = max((s for s, _ in errors), default=0.)
    keys = [k for _, k in errors if k is not None]
    repeated = len(set(keys)) != len(keys)
    if severity >= 1 or repeated:
        return dict(effort="high", reason="critical_error" if severity >= 1 else "repeated_failure",
                    hold=HOLD, confidence=1., severity=severity, repeated=repeated)
    if hold:
        return dict(effort=previous, reason="pool_hold", hold=hold-1, confidence=1.)
    counts = Counter(operations)
    produced = counts["write"] + counts["edit"]
    observed = counts["read"] + counts["plan"]
    intensity = produced / max(1, produced + observed)
    stalled = depth >= 8 and not produced
    raw = .1 * (severity/.7 + int(stalled) - 1.5*intensity - (1.2 if produced and not severity else 0.))
    score = (1 + tanh(5*raw)) / 2
    target, confidence, source = _pool(score)
    remaining = HOLD if target == "high" or (previous and target != previous) else 0
    return dict(effort=target, reason=source, hold=remaining, confidence=confidence, score=score,
                severity=severity, repeated=False, depth=depth, production=intensity,
                spinning=bool(stalled and not observed), exploring=bool(stalled and observed))


def decide(messages):
    """Rebuild holds from one session prefix without global state, output text or task IDs."""
    operations, errors = deque(maxlen=WINDOW), deque(maxlen=WINDOW)
    depth, pending, chosen = 0, {}, None
    for index, msg in enumerate(messages):
        role = msg.get("role")
        if not depth and role in ("system", "developer"):
            continue
        depth += 1
        if role == "assistant":
            pending = {}
            calls = msg.get("tool_calls") or []
            if not calls:
                calls = [dict(id=a.get("tool_call_id"), function=dict(name="bash", arguments=a))
                         for a in (_object(msg.get("extra")).get("actions") or []) if isinstance(a, dict)]
            for call in calls:
                cid = call.get("id")
                if cid:
                    pending[cid] = _tool(call) if cid not in pending else ("other", False)
        elif role == "tool":
            kind, inspection = pending.pop(msg.get("tool_call_id"), ("other", False))
            operations.append(kind)
            errors.append(_error(msg, inspection))
            if index+1 < len(messages) and messages[index+1].get("role") == "tool":
                continue
            chosen = _pick(depth, operations, errors, chosen["effort"] if chosen else None,
                           chosen["hold"] if chosen else 0)
        elif role == "user" and chosen is None:
            chosen = _pick(depth, operations, errors, None, 0)
    if chosen is None:
        chosen = _pick(depth, operations, errors, None, 0)
    if messages and _object(messages[-1].get("extra")).get("interrupt_type") == "FormatError":
        chosen["reason"] = "format_retry"
    return chosen
