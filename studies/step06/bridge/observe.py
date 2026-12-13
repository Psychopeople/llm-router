"""Read-only, conservative recognition of raw, pre-truncation tool returns."""
from hashlib import sha256
import re

ANSI = re.compile(r"\x1b\[[0-9;]*m")
RUNNER = re.compile(
    r"(?:^|&&|\|\||[;|\n(])\s*(?:\w+=\S+\s+)*(?:(?:\S*/)?python[\d.]*\s+(?:-m\s+)?)?"
    r"(?:(?P<pytest>(?:\S*/)?pytest)|(?P<sympy>(?:\./)?bin/test)|(?P<unittest>unittest)"
    r"|(?P<django>(?:\S*/)?runtests\.py|manage\.py\s+test))(?=\s|$|[;&|)<>])"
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
    # Recognize only a single runner, optionally after a literal change to the project root.
    body = re.sub(r"^\s*cd\s+/testbed/?\s*&&\s*", "", command.strip(), count=1)
    direct = bool(RUNNER.match(body) and not re.search(r"[|;&\n<>()\x60$]|\becho\b|\bprintf\b", body))
    result = dict(runner=name, status="unknown", exit_code=code, passed=None, failed=None, direct=direct)
    if error == "timeout":
        return dict(result, status="timeout")
    if error in ("dependency_missing", "tool_missing", "observer_error", "tool_error", "permission"):
        return dict(result, status="unavailable")
    if re.search(r"ERROR collecting|errors? during collection|Failed to import test module", output, re.I):
        return dict(result, status="collection_error")
    if re.search(r"\bno tests (?:ran|collected)\b|collected 0 items|^Ran 0 tests?\b", output, re.I | re.M):
        return dict(result, status="no_tests")
    if name in ("unittest", "django"):
        matches = list(re.finditer(r"(?m)^Ran (\d+) tests? in [\d.]+s\s*\n\s*(OK|FAILED)(?: \(([^)]*)\))?", output))
        if len(matches) != 1:
            return dict(result, summaries=len(matches), suspected_failure=any(m[2] == "FAILED" for m in matches))
        m = matches[0]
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
            return dict(result, summaries=len(matches), suspected_failure=any(
                re.search(r"\b[1-9]\d* (failed|errors?|exceptions?)\b", m["counts"]) for m in matches))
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
    return dict(result, status=status, passed=passed, failed=failures)


def analyze(command, raw, code, exception=None):
    text = ANSI.sub("", raw.replace("\r", ""))
    error, tool = classify(command, text + ("\n" + str(exception) if exception else ""), code, bool(exception))
    test = summary(command, text, code, error)
    if test:
        # Exit status belongs to the shell. Attribution needs the batch and workspace boundaries.
        if test["status"] == "failed" or test.get("suspected_failure"):
            error = "suspected_test_failure"
        elif test["status"] in ("collection_error", "no_tests"):
            error = test["status"]
        test.update(source="runner_summary" if test["status"] in ("passed", "failed")
                    or test.get("summaries") else "runner_output", verified=False, confidence="candidate")
        # Ignore runner timing noise without conflating different failing assertions or node IDs.
        stable = re.sub(r"\bin [\d.]+(?:s| seconds?)\b(?: \([\d:]+\))?", "in <time>", text)
        test["result_digest"] = sha256(f"{code}\n{stable.strip()}".encode()).hexdigest()
    return dict(error=error, tool=tool, test=test)


class History:
    def __init__(self):
        self.errors, self.tests, self.recent = [], [], []
        self.missing = {}
        self.latest = {}

    def add(self, step, calls, progress, *, requested=None):
        """Attach per-call evidence before writing the batch. Never infer a missing intermediate version."""
        self.recent = calls
        observed, new_missing = [], set()
        version = progress.get("version")
        start = progress.get("previous_version")
        interrupted = progress.get("kind") in ("environment_error", "tool_error")
        if not version or start != version or interrupted:
            self.latest.clear()
        requested = len(calls) if requested is None else requested
        before = start
        for index, call in enumerate(calls):
            after = version if index == len(calls)-1 else call.get("boundary_version")
            if not before or before != after:
                self.latest.clear()
            boundary = dict(step=step, index=index, tool_call_id=call.get("tool_call_id"),
                            request_id=progress.get("calibration_id"), command_sha256=call.get("command_sha256"),
                            version_before=before, version_after=after, version=after if before == after else None,
                            batch_version_before=start, batch_version_after=version,
                            requested=requested, executed=len(calls))
            before = after
            error, tool, test = (call.get(k) for k in ("error", "tool", "test"))
            source = "submission" if call.get("submitted") else "tool_output"
            confidence = "observed"
            if test:
                limitations = []
                if requested != 1 or len(calls) != 1:
                    limitations.append("multi_tool")
                if not test.get("direct"):
                    limitations.append("compound_command")
                if not boundary["version_before"] or not after:
                    limitations.append("unknown_version")
                elif not boundary["version"]:
                    limitations.append("workspace_changed")
                if interrupted or call.get("exception") or call.get("submitted"):
                    limitations.append("interrupted")
                status = test["status"]
                if status not in ("passed", "failed"):
                    limitations.append("inconclusive")
                elif test["exit_code"] != (0 if status == "passed" else 1):
                    limitations.append("exit_status_conflict")
                verified = not limitations
                confidence = "verified" if verified else "candidate"
                test.update(verified=verified, confidence=confidence, limitations=limitations,
                            evidence="runner_summary" if verified else "unverified")
                if status == "failed" or test.get("suspected_failure"):
                    error = call["error"] = "test_failure" if verified else "suspected_test_failure"
                if status not in ("unavailable", "timeout"):
                    source = test["source"]
                item = dict(test, **boundary)
                self.tests.append(item)
                observed.append(item)
                if boundary["version"]:
                    # Even an inconclusive repeat supersedes the former conclusion for this command.
                    self.latest[boundary["command_sha256"]] = item
            call["evidence"] = dict(boundary, source=source,
                                    confidence="observed" if source == "tool_output" else confidence)
            if error:
                repeated = self.missing.get(tool, 0) if tool else 0
                self.errors.append(dict(call["evidence"], error=error, tool=tool, prior_failed_turns=repeated,
                                        exit_code=call.get("returncode"), limitations=test["limitations"] if test else []))
                if tool and error in ("dependency_missing", "tool_missing"):
                    new_missing.add(tool)
        for tool in new_missing:
            self.missing[tool] = self.missing.get(tool, 0) + 1
        return observed

    def results(self, version):
        return [dict(t, current=bool(t["verified"] and version and t["version"] == version
                                     and self.latest.get(t["command_sha256"]) is t)) for t in self.tests]
