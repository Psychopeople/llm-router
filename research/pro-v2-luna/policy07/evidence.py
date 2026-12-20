"""Extra, conservative *release* evidence for E's native tool batches.

Only visible, completed results are inputs. Never execute or reconstruct a command.
The E labels (and hence the existing upgrade signal) remain intact.
"""
from hashlib import sha256
import json
import re
import shlex

from dynamic.evidence import _commands, _object
from policy06.refine import refined


def digest(text):
    return sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def inspection(argv):
    """Recognize a restricted subset of common read operations, not arbitrary shell."""
    cmd, *args = argv
    if cmd in {"cat", "head", "tail", "wc", "nl", "ls", "grep", "egrep", "fgrep", "rg"}:
        if cmd == "rg" and any(x.startswith(("--pre", "--hostname-bin", "--open-files-in-pager", "-P="))
                               for x in args):
            return ""
        return "read"
    if cmd == "sed" and len(args) >= 3 and args[0] == "-n":
        # Allow only a single print expression; no -i, -e, w or e.
        if re.fullmatch(r"\d+(?:,(?:\d+|\$))?p", args[1]) and all(not a.startswith("-") for a in args[2:]):
            return "read"
    if cmd == "git" and args:
        if args == ["diff", "--check"]:
            return "diff_check"
        if args[0] in ("diff", "status", "grep"):
            flags = {"--", "--stat", "--name-only", "--name-status", "--cached", "--staged",
                     "--short", "--porcelain", "--no-color", "--no-ext-diff", "-s", "-n", "-p"}
            if all(not arg.startswith("-") or arg in flags for arg in args[1:]):
                return "read"
    return ""


_STAT = re.compile(r"(?m)^\s*[1-9]\d* files? changed(?:, [0-9]+ (?:insertion|deletion)s?\([+-]\))*\s*$")
_HUNK = re.compile(r"(?m)^diff --git a/.+ b/.+\n(?:[^\n]*\n){0,8}^@@ -\d+")
_DIAGNOSTIC = re.compile(r"(?im)^(?:fatal:|error:|[^:\n]+: .*?(?:not found|permission denied|"
                         r"no such file|invalid option))")


def review(text, output):
    """Attribute only an independent final git review, never a test, to mixed reads.

    A checked patch needs an unpiped --check and a nonempty unpiped --stat in
    the same && chain. A final display pipe may only shorten a separate diff.
    A semicolon makes the prefix's exit unknown: only credit the final display
    as one weak observation, and only if the prefix is entirely read-only.
    """
    if "git diff" not in text or _DIAGNOSTIC.search(output) or "||" in text:
        return ""
    # Restrict to a simple, literal grammar. Quotes must not hide separators.
    if any(ch in text for ch in "'\""):
        return ""
    groups = text.split(";")
    parts = []
    for group in groups:
        parts.append([])
        for segment in group.split("&&"):
            if "&" in segment:
                return ""
            pipe = segment.strip().split("|")
            if len(pipe) > 2 or (len(pipe) == 2 and not re.fullmatch(
                    r"head(?:\s+-(?:n\s*)?\d+)?", pipe[-1].strip())):
                return ""
            args = pipe[0].split()
            if not args:
                return ""
            if len(parts) == 1 and not parts[0] and args[0] == "cd" and len(args) == 2 and len(pipe) == 1:
                parts[0].append(("cd", False))
                continue
            if not inspection(args):
                return ""
            op = "read"
            if args[:2] == ["git", "diff"]:
                if args[2:] == ["--check"]:
                    if len(pipe) != 1:
                        return ""
                    op = "check"
                elif args[2:] == ["--stat"]:
                    op = "stat"
                elif not args[2:] or args[2] == "--":
                    op = "diff"
            parts[-1].append((op, len(pipe) > 1))
    last = parts[-1]
    if len(groups) == 1 and ("check", False) in last and ("stat", False) in last:
        if all(op in {"cd", "check", "stat", "diff"} and (not piped or op == "diff")
               for op, piped in last) and _STAT.search(output):
            return "checked_patch"
    if len(groups) > 1 and (last[-1] == ("diff", False) and _HUNK.search(output)
                           or last[-1] == ("stat", False) and _STAT.search(output)):
        return "patch_read"
    return ""


def classify(command, runner, output):
    """Return a role and normalized identity. Ambiguous shell is a barrier."""
    text = command.strip()
    if runner:
        text = re.sub(r"\s+2>&1\s*$", "", text)
    if not text or re.search(r"[\n\r<>\x60$()\\#]", text):
        return "ambiguous", ""
    if not runner and (role := review(text, output)):
        return role, digest(" ".join(text.split()))
    if ";" in text or "|" in text:
        return "ambiguous", ""
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars="&")
        lexer.whitespace_split = True
        parts = [[]]
        for token in lexer:
            if token == "&&":
                parts.append([])
            elif not token or "&" in token:
                return "ambiguous", ""
            else:
                parts[-1].append(token)
    except ValueError:
        return "ambiguous", ""
    if not all(parts):
        return "ambiguous", ""
    key = digest(json.dumps(parts, separators=(",", ":")))
    if parts[0][0] == "cd" and len(parts[0]) == 2 and len(parts) > 1:
        parts = parts[1:]
    if runner and len(parts) == 1:
        return "test", key
    roles = [inspection(part) for part in parts]
    if not all(roles):
        return "other", key
    return ("diff_check" if roles == ["diff_check"] else "read"), key


def evidence(messages):
    info = refined(messages)
    if not info["calls"]:
        return info
    start = len(messages) - len(info["calls"])
    assistant = messages[start-1] if start and messages[start-1].get("role") == "assistant" else {}
    commands = _commands(assistant)
    tools = messages[start:]
    ids = [m.get("tool_call_id") for m in tools]
    complete = (bool(commands) and len(ids) == len(commands) and all(isinstance(cid, str) for cid in ids)
                and set(ids) == set(commands) and all(commands.values()))
    for message, call in zip(tools, info["calls"]):
        cid = message.get("tool_call_id")
        cmd = commands.get(cid, "") if isinstance(cid, str) else ""
        if not cmd or digest(cmd) != call["command_hash"]:
            cmd = ""
        role, key = classify(cmd, call["test_runner"], call["output"])
        visible = _object(message.get("content"))
        text = call["output"].strip()
        if not complete:
            barrier = "incomplete_batch"
        elif "output" not in visible or visible.get("elided_chars") or visible.get("output_tail") is not None:
            barrier = "truncated"
        elif call["issue"] != "normal" or call["returncode"] != 0:
            barrier = "not_clean"
        elif role not in {"test", "read", "diff_check", "patch_read", "checked_patch"}:
            barrier = role
        elif not text and role != "diff_check":
            barrier = "empty"
        else:
            barrier = ""
        call.update(activity=role, release_key=key, result_key=digest(text), barrier=barrier)
    return info
