"""Admit a pytest self-test diagnostic only with concrete evidence of completed outer assertions."""
from __future__ import annotations

import re

from training.effort_pilot.prepare import check, sha


def assertion_shown(node, message, outer):
    if message:
        return "AssertionError" in message or message.startswith("assert ")
    # Pytest drops the entire suffix for long node IDs. Bind the original outer traceback,
    # stopping before captured stdout so nested self-test assertions cannot satisfy this check.
    path, _, test = node.partition("::")
    test = test.split("::")[-1]
    if not path.startswith("testing/") or not test:
        return False
    lines = outer.split("Captured stdout",1)[0]
    header = re.search(r"^_+ "+re.escape(test)+r" _+$",lines,re.M)
    if not header:
        return False
    block = re.split(r"^_+ .+ _+$",lines[header.end():],maxsplit=1,flags=re.M)[0]
    return bool(re.search(r"^E\s+AssertionError:",block,re.M)
                and re.search(r"^(?:/testbed/)?"+re.escape(path)+r":\d+: AssertionError$",block,re.M))


def nested_pytest(directory, summary, report, iid):
    """Keep the actual official negative label. Never resolve missing outcomes or other warnings."""
    check(iid.startswith("pytest-dev__pytest-") and summary["failure_reasons"] == {iid:"no_tests_collected"}
          and not report["resolved"] and not report["infra_failure"], "Not a pytest self-test warning")
    test = (directory/"test_output.txt").read_bytes()
    run = (directory/"run_instance.log").read_bytes()
    text = test.decode(errors="replace").replace("\r\n","\n")
    warning = re.compile(r"no tests ran|collected 0 items")
    sessions = list(re.finditer(r"^=+ test session starts =+", text, re.M))
    summaries = list(re.finditer(r"^=+ short test summary info =+", text, re.M))
    check(len(sessions)>1 and summaries and not warning.search(run.decode(errors="replace")), "Missing outer run")
    outer = text[sessions[0].start():sessions[1].start()]
    total = re.search(r"^collected ([1-9]\d*) items?\s*$",outer,re.M)
    check(total and re.search(r"^rootdir: /testbed(?:,|$)",outer,re.M)
          and "Captured stdout" in outer, "No verified outer collection")
    alerts = list(warning.finditer(text))
    check(alerts, "No collection warning in captured output")
    for alert in alerts:
        nested = [s for s in sessions[1:] if s.start() < alert.start()]
        check(nested and alert.start() < summaries[-1].start() and re.search(
            r"^rootdir: /tmp/pytest-[^,\n]+",text[nested[-1].start():alert.start()],re.M),
            "Warning outside a captured pytest child")
    final = text[summaries[-1].end():]
    failed = re.findall(r"^FAILED (\S+)(?: - (.*))?$",final,re.M)
    counts = re.search(r"^=+ ([0-9a-z, ]+) in [0-9.]+s(?: \([0-9:]+\))? =+",final,re.M)
    check(counts and re.fullmatch(r"\d+ failed, \d+ passed(?:, \d+ (?:xfailed|skipped|xpassed))*",counts[1])
          and sum(map(int,re.findall(r"\d+",counts[1]))) == int(total[1]), "Incomplete outer pytest summary")
    stats = report["tests_status"]
    official = set(stats["FAIL_TO_PASS"]["failure"]+stats["PASS_TO_PASS"]["failure"])
    check(official and {n for n,_ in failed} == official and len(failed) == int(counts[1].split()[0])
          and all(assertion_shown(n,message,outer) for n,message in failed)
          and all(re.search(r"^PASSED "+re.escape(n)+r"(?:\s|$)",final,re.M)
                  for name in ("FAIL_TO_PASS","PASS_TO_PASS") for n in stats[name]["success"]),
          "Missing individual official test evidence")
    return dict(kind="nested_pytest_collection", reason="no_tests_collected", child_warnings=len(alerts),
                outer_collected=int(total[1]), outer_failed=len(failed), output_sha256=sha(test), log_sha256=sha(run))
