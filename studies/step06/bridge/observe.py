"""Read-only, conservative recognition of raw, pre-truncation tool returns."""
from hashlib import sha256
import re

ANSI = re.compile(r"\x1b\[[0-9;]*m")
RUNNER = re.compile(
    r"(?:^|&&|\|\||[;\n(])\s*(?:\w+=\S+\s+)*(?:(?:\S*/)?python[\d.]*\s+(?:-m\s+)?)?"
    r"(?:(?P<pytest>(?:\S*/)?pytest)|(?P<sympy>(?:\./)?bin/test)|(?P<unittest>unittest)"
    r"|(?P<django>(?:\S*/)?runtests\.py|manage\.py\s+test))(?=\s|$)"
)
MISSING = re.compile(r"(?:^|: )([\w./+-]+): command not found\s*$", re.M)
SUMMARY = re.compile(r"(?im)^[= \t]*(?P<counts>\d+ (?:passed|failed|skipped|errors?|xfailed|xpassed|"
                     r"deselected|warnings?)(?:, \d+ [\w-]+)*) in [\d.]+s(?: \([\d:]+\))?[= \t]*$")


def classify(command, output, code, exception=False):
    """A shell pipeline can succeed even if the producer was missing."""
    if exception or code is None or code < 0:
        return "timeout" if "timed out" in output.lower() else "tool_error", None
    if code == 124 and re.search(r"\btimeout\s", command):
        return "timeout", None
    if "Error importing plugin" in output and '"probe"' in output:
        return "observer_error", "probe"
    missing = MISSING.search(output)
    if missing and re.search(r"(?:^|[\s;&|])" + re.escape(missing[1]) + r"(?:\s|$)", command):
        return "tool_missing", missing[1]
    if re.search(r"(?m)(?:^|: )No module named ['\"]?pytest['\"]?\s*$", output) and "pytest" in command:
        return "dependency_missing", "pytest"
    if not code:
        return None, None
    if code == 1 and not output.strip() and re.fullmatch(
            r"\s*(?:cd /testbed &&\s*)?(?:rg|grep)\s+[^;&|<>\n]+", command):
        return "empty_search", None
    if "Permission denied" in output:
        return "permission", None
    if "No such file or directory" in output:
        return "path_error", None
    if "syntax error" in output.lower():
        return "syntax_error", None
    if "ModuleNotFoundError:" in output or "ImportError:" in output:
        return "import_error", None
    return "command_error", None


def summary(command, output, code, error=None):
    runner = RUNNER.search(command)
    if not runner:
        return None
    name = runner.lastgroup
    result = dict(runner=name, status="unknown", exit_code=code, passed=None, failed=None)
    if error == "timeout":
        return dict(result, status="timeout")
    if error in ("dependency_missing", "tool_missing", "observer_error", "tool_error"):
        return dict(result, status="unavailable")
    if re.search(r"ERROR collecting|errors? during collection|Failed to import test module", output, re.I):
        return dict(result, status="collection_error")
    if re.search(r"\bno tests (?:ran|collected)\b|collected 0 items|^Ran 0 tests?\b", output, re.I | re.M):
        return dict(result, status="no_tests")
    if name in ("unittest", "django"):
        m = re.search(r"(?m)^Ran (\d+) tests? in [\d.]+s\s*\n\s*(OK|FAILED)(?: \(([^)]*)\))?", output)
        if not m:
            return result
        counts = dict(re.findall(r"([\w ]+)=(\d+)", m[3] or ""))
        failures = sum(int(v) for k, v in counts.items() if k.strip() in ("failures", "errors", "unexpected successes"))
        passed = max(0, int(m[1]) - sum(map(int, counts.values())))
        if m[2] == "FAILED" and not failures:
            return dict(result, status="partial")
    else:
        pattern = SUMMARY if name == "pytest" else re.compile(
            r"(?im)^=+\s*tests finished:\s*(?P<counts>.*?), in [\d.]+ seconds?\s*=+\s*$")
        matches = list(pattern.finditer(output))
        if len(matches) != 1:
            return result
        counts = matches[0]["counts"]
        def count(pattern):
            return sum(int(v) for v in re.findall(r"(\d+) (?:" + pattern + r")\b", counts))
        failures = count("failed|errors?|exceptions?")
        passed = count("passed")
    status = "partial"
    if failures:
        status = "failed"
    elif passed > 0 and code == 0:
        status = "passed"
    elif not passed and not failures:
        status = "no_tests"
    # Never promote a printed or replayed summary in a compound command to proof.
    prefix = command[:runner.start()].strip()
    direct = (prefix in ("", "cd /testbed", "cd /testbed/") and
              (not prefix or command[runner.start():].startswith("&&")) and
              not re.search(r"[|;&\n<>\x60$]|\becho\b|\bprintf\b", command[runner.end():]))
    return dict(result, status=status, passed=passed, failed=failures, direct=direct)


def analyze(command, raw, code, exception=None):
    text = ANSI.sub("", raw.replace("\r", ""))
    error, tool = classify(command, text + ("\n" + str(exception) if exception else ""), code, bool(exception))
    test = summary(command, text, code, error)
    if test and test["status"] in ("failed", "collection_error", "no_tests"):
        error = "test_failure" if test["status"] == "failed" else test["status"]
    if test:
        # Ignore runner timing noise without conflating different failing assertions or node IDs.
        stable = re.sub(r"\bin [\d.]+(?:s| seconds?)\b(?: \([\d:]+\))?", "in <time>", text)
        test["result_digest"] = sha256(f"{code}\n{stable.strip()}".encode()).hexdigest()
    return dict(error=error, tool=tool, test=test)


class History:
    def __init__(self):
        self.errors, self.tests, self.recent = [], [], []
        self.missing = {}
        self.latest = {}

    def add(self, step, calls, progress):
        self.recent = calls
        observed = []
        version = progress.get("version")
        same = bool(version and version == progress.get("previous_version"))
        interrupted = progress.get("kind") in ("environment_error", "tool_error")
        if not same or interrupted:
            self.latest.clear()
        new_missing = set()
        for index, call in enumerate(calls):
            error, tool, test = (call.get(k) for k in ("error", "tool", "test"))
            if error:
                repeated = self.missing.get(tool, 0) if tool else 0
                self.errors.append(dict(step=step, index=index, error=error, tool=tool,
                                        prior_failed_turns=repeated, exit_code=call.get("returncode")))
                if tool and error in ("dependency_missing", "tool_missing"):
                    new_missing.add(tool)
            if test:
                key = call.get("command_sha256")
                verified = bool(same and not interrupted and len(calls) == 1 and test.get("direct")
                                and test["status"] in ("passed", "failed"))
                item = dict(test, step=step, index=index, request_id=progress.get("calibration_id"),
                            command_sha256=key, version=version if same else None, verified=verified,
                            evidence="runner_summary" if verified else "unverified")
                self.tests.append(item)
                observed.append(item)
                if same:
                    # Even an inconclusive repeat supersedes the former conclusion for this command.
                    self.latest[key] = item
        for tool in new_missing:
            self.missing[tool] = self.missing.get(tool, 0) + 1
        return observed

    def results(self, version):
        return [dict(t, current=bool(version and t["version"] == version
                                     and self.latest.get(t["command_sha256"]) is t)) for t in self.tests]
