"""E only reclassifies explainable observation errors. Do not execute shell input."""
from hashlib import sha256
import re
import shlex

from dynamic.evidence import _commands, batch

SEARCH = {"rg", "grep", "egrep", "fgrep"}
READ = SEARCH | {"cd", "ls", "cat", "head", "tail", "wc", "pwd", "nl", "cut", "tr", "uniq", "sort"}
LOOKUP = re.compile(r"(?im)^.*(?:No such file or directory|Not a directory|cannot access |"
                    r"No files were searched|Permission denied|unrecognized option|invalid option|"
                    r"unknown option|invalid regular expression|error: regex parse error)")
SYNTAX = re.compile(r"(?im)^(?:/[\w/-]+/)?(?:ba|da)?sh:.*(?:syntax error|unexpected EOF)")


def probe(command):
    """Return the final read operation for a small grammar of inspection commands."""
    if re.search(r"[\x60\n\r]|\$[({]|\b(?:eval|exec)\b", command.strip()):
        return None
    try:
        body = re.sub(r"(?<!\S)2>\s*/dev/null(?=\s|$|[;&|])", " ", command.strip())
        parser = shlex.shlex(body, posix=True, punctuation_chars=";&|<>()")
        parser.whitespace_split = True
        parser.commenters = ""
        tokens = list(parser)
    except ValueError:
        return None
    parts = [[]]
    for token in tokens:
        if token in (";", "|", "&&", "||"):
            parts.append([])
        elif token and set(token) <= set(";&|<>()"):
            return None
        else:
            parts[-1].append(token)
    if not parts[-1]:
        parts.pop()
    last = None
    for args in parts:
        if not args:
            return None
        name = args[0]
        if name == "git" and args[1:2] == ["grep"]:
            name = "grep"
        elif name == "sed" and args[1:2] == ["-n"] and len(args) >= 3 and re.fullmatch(r"\d+(?:,\d+)?p", args[2]):
            pass
        elif name not in READ:
            return None
        if any((name == "sort" and a.startswith("-o")) or
               a in ("--output", "--pre", "--open-files-in-pager", "--exec", "-i.bak")
               or a.startswith(("--pre=", "--output=")) for a in args[1:]):
            return None
        last = name
    return last


def classify(command, code, output):
    if code in (1, 2) and SYNTAX.search(output) and re.fullmatch(r"\s*cd\s+[\w./~-]+\s*&&\s*", command):
        return "shell_syntax"
    op = probe(command)
    if code in (1, 2) and op:
        if LOOKUP.search(output):
            return "lookup_error"
        if code == 1 and op in SEARCH:
            return "search_miss"
        if code == 2 and op in SEARCH:
            return "search_error"
    return "error"


def refined(messages):
    info = batch(messages)
    if not info["calls"]:
        return info
    parent = len(messages) - len(info["calls"]) - 1
    commands = _commands(messages[parent]) if parent >= 0 else {}
    for msg, call in zip(messages[parent+1:], info["calls"]):
        call["original_issue"] = call["issue"]
        if call["issue"] != "error" or call["test_runner"]:
            continue
        command = commands.get(msg["tool_call_id"], "")
        if command and sha256(command.encode("utf8", "surrogatepass")).hexdigest() == call["command_hash"]:
            call["issue"] = classify(command, call["returncode"], call["output"])
    return info
