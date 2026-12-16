"""Read the latest native mini-SWE-agent batch without modifying the model messages."""
from collections import Counter
from hashlib import sha256
import json
import re
import shlex


def _object(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return {}
    return value if isinstance(value, dict) else {}


def _id(value):
    return value if isinstance(value, str) and value.strip() else ""


def _commands(message):
    # Join by ID only. Never assume that the response lists have the same order.
    commands = {}
    for key in ("actions", "tool_calls"):
        source = _object(message.get("extra")) if key == "actions" else message
        seen = set()
        for item in source.get(key) or ():
            item = _object(item)
            if key == "actions":
                cid, command = _id(item.get("tool_call_id")), item.get("command")
            else:
                cid, fn = _id(item.get("id")), _object(item.get("function"))
                command = _object(fn.get("arguments")).get("command") if fn.get("name") == "bash" else None
            if not cid:
                continue
            if cid in seen or not isinstance(command, str) or commands.get(cid, command) != command:
                command = ""
            seen.add(cid)
            commands[cid] = command
    return commands


def _argv(command):
    """Admit a single command, allowing a directory, env and timeout prefix."""
    body = re.sub(r"^cd\s+[\w./~-]+\s*&&\s*", "", command.strip(), count=1)
    body = re.sub(r"\s+2>&1\s*$", "", body)
    # A pipeline may mask the runner's exit, or a later command may print a bogus summary.
    if re.search(r"[;&|<>\n\r()$\x60]", body):
        return []
    try:
        args = shlex.split(body)
    except ValueError:
        return []
    if args[:1] == ["env"]:
        args = args[1:]
    while args and re.match(r"^\w+=", args[0]):
        args = args[1:]
    if len(args) > 2 and args[0] == "timeout" and re.fullmatch(r"\d+[smh]?", args[1]):
        args = args[2:]
    if args[:2] in (["uv", "run"], ["poetry", "run"]):
        args = args[2:]
    if args:
        args[0] = args[0].rsplit("/", 1)[-1]
    return args


def _runner(args):
    if not args:
        return False
    exe = args[0]
    if re.fullmatch(r"python(?:\d+(?:\.\d+)?)?", exe):
        return len(args) >= 3 and args[1] == "-m" and args[2] in ("pytest", "unittest")
    if exe in ("pytest", "py.test", "jest", "vitest"):
        return True
    if exe in ("go", "cargo"):
        return args[1:2] == ["test"]
    if exe in ("npm", "pnpm", "yarn", "npx"):
        sub = args[2:3] if args[1:2] in (["run"], ["exec"]) else args[1:2]
        return bool(sub) and sub[0] in ("test", "jest", "vitest")
    return False


def _issue(command, args, code, output):
    if code == 127:
        return "missing"
    missing = re.search(r"(?m)(?:^|: )([\w./+-]+): (?:command )?not found\s*$", output)
    if missing and re.search(r"(?:^|[\s;&|])" + re.escape(missing[1]) + r"(?:\s|$)", command):
        return "missing"
    if code and re.search(r"(?m): No module named ['\"]?pytest['\"]?\s*$", output) and "pytest" in command:
        return "missing"
    if code == 1 and not output.strip() and (args[:1] in (["rg"], ["grep"], ["egrep"], ["fgrep"])
                                             or args[:2] == ["git", "grep"]):
        return "search"
    return "error" if code else "normal"


def _call(message, command):
    extra = _object(message.get("extra"))
    visible = _object(message.get("content"))
    # Never read raw_output or the hidden middle of a truncated observation.
    output = visible.get("output", visible.get("output_tail"))
    code = extra.get("returncode", visible.get("returncode"))
    if type(code) is not int or type(visible.get("returncode")) is not int or code != visible["returncode"]:
        code = None
    issue, runner = "unknown", False
    if (command.strip() and isinstance(output, str) and code is not None and code >= 0
            and not extra.get("exception_info") and not visible.get("exception_info")):
        args = _argv(command)
        issue = _issue(command, args, code, output)
        runner = issue in ("normal", "error") and _runner(args)
    return dict(command_hash=sha256(command.encode("utf-8", "surrogatepass")).hexdigest() if command else "",
                returncode=code, issue=issue, test_runner=runner, output=output if isinstance(output, str) else "")


def batch(messages):
    """A retry reuses no prior observations. Only executed calls have tool results."""
    start = len(messages)
    while start and messages[start - 1].get("role") == "tool":
        start -= 1
    if start == len(messages):
        retry = messages and _object(messages[-1].get("extra")).get("interrupt_type") == "FormatError"
        return dict(kind="retry" if retry else "opening", calls=[])
    assistant = messages[start - 1] if start else {}
    commands = _commands(assistant) if assistant.get("role") == "assistant" else {}
    tools = messages[start:]
    ids = [_id(m.get("tool_call_id")) for m in tools]
    counts = Counter(ids)
    return dict(kind="tools", calls=[_call(m, commands.get(cid, "") if counts[cid] == 1 else "")
                                     for cid, m in zip(ids, tools)])
