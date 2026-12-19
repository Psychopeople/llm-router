"""Offline behavioral checks for the deployed Switchyard example and survey05n.

All prefixes are synthetic. The optional adapter comparison stops at /decide
and returns an in-memory choice. No main model, Jev inference or grader.
"""
import argparse
from copy import deepcopy
from hashlib import sha256
import json
from math import isclose
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch


BINARY_SHA = "0e0b61fbf61620e5974d69f7f884f8c0d5c47ffe338ffde91b5fee8872bfd549"
LEVELS = ("low", "medium", "high")
QUESTIONS = {"route": {
    "type": "choice", "instructions": "Select the option that should serve this request.",
    "criteria": {k: f"Serve this request with the {k} models." for k in LEVELS},
}}
ISSUE = "TASK_HEAD" + "x" * 550 + "TASK_MIDDLE" + "y" * 550 + "TASK_TAIL"
TASK = f"TEMPLATE_HEAD\n<pr_description>\n{ISSUE}\n</pr_description>\nTEMPLATE_TAIL"
OPEN = [dict(role="system", content="PRIVATE_SYSTEM"), dict(role="user", content=TASK)]
RETRY = dict(role="user", content="FORMAT_HINT", extra={"interrupt_type": "FormatError"})
READ = ("cat ./file", 0, "MemoryError")
EDIT = ("sed -i 's/x/y/' ./file", 0, "")
FAIL = ("make", 1, "AssertionError: test failed")
FATAL = ("make", 1, "Cannot allocate memory")
LONG_CMD = "python -m pytest " + "a" * 83 + "COMMAND_MIDDLE" + "b" * 72 + ".py"
LONG_OUT = "RESULT_HEAD" + "z" * 135 + "RESULT_MIDDLE" + "t" * 150 + "RESULT_TAIL"


def batch(tag, *steps):
    calls, results = [], []
    for n, (command, rc, output) in enumerate(steps):
        cid = f"call_{tag}_{n}"
        fn = dict(name="bash", arguments=json.dumps(dict(command=command)))
        calls.append(dict(id=cid, type="function", function=fn))
        if rc is None:  # requested only
            continue
        visible = output if isinstance(output, dict) else dict(output=output)
        results.append(dict(role="tool", tool_call_id=cid,
                            content=json.dumps(dict(returncode=rc, **visible)),
                            extra=dict(returncode=rc, raw_output="RAW_SECRET MemoryError")))
    return [dict(role="assistant", content=f"PLAN_{tag}", tool_calls=calls,
                 reasoning_content="PRIVATE_REASONING")] + results


def prefixes():
    edit = OPEN + batch("edit", EDIT)
    retry = edit + [RETRY, RETRY]
    rich = retry + batch("rich", ("rg unknown .", 1, ""), (LONG_CMD, 1, LONG_OUT),
                         ("make", 1, dict(output_head="HEAD_ONLY MemoryError",
                                          output_tail="TAIL_ONLY", elided_chars=123)))
    reordered = OPEN + batch("ids", READ, ("make", 0, "OK_MAKE"))
    reordered[-2:] = reversed(reordered[-2:])
    orphan = deepcopy(reordered)
    orphan[-1]["tool_call_id"] = "call_orphan"
    # Counterfactual partial batch. A real Submitted ends the episode here.
    partial = OPEN + batch("submit", READ, ("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT", None, ""),
                           ("sed -i 's/x/y/' SKIPPED_WRITE", None, ""))
    window = OPEN + batch("old", READ) + batch("pair", READ, ("make", 0, "PAIR_OUT"))
    for tag in ("later", "pair", "next", "last"):  # reuse call_pair_0 after its first result
        window += batch(tag, READ)
    unpaired = deepcopy(window)
    unpaired[6]["tool_call_id"] = "unpaired_id"
    return dict(open=OPEN, edit=edit, retry=retry, rich=rich, ids=reordered, orphan=orphan,
                partial=partial, window=window, unpaired=unpaired)


def exchange(exe, mode, rows):
    wire = b"".join(json.dumps(item).encode() + b"\n" for item in rows)
    run = subprocess.run([str(exe), mode], input=wire, timeout=30, check=True, capture_output=True)
    replies = [json.loads(line) for line in run.stdout.splitlines()]
    assert len(replies) == len(rows), (mode, len(rows), len(replies))
    return replies


def stage_check(exe, f):
    first = f["retry"] + batch("three", READ, READ, FATAL)
    second = first + batch("again", READ)
    fatal = OPEN + batch("oom", FATAL)
    held = fatal + batch("view1", READ)
    held_twice = held + batch("view2", READ)
    middle = held_twice + batch("view3", READ)
    middle_once = middle + batch("produce", EDIT)
    cases = [
        ("open", OPEN, "medium", "dimensions"),
        ("ambiguous_low", OPEN + batch("mixed", EDIT, FAIL), "low", "fall_open"),
        ("ambiguous_high", OPEN + batch("failure", FAIL), "medium", "fall_open"),
        ("clear_low", f["edit"], "low", "dimensions"),
        ("retry", f["retry"], "low", "format_retry"),
        ("low_hold_1", first, "low", "efficient_hold"),
        ("low_hold_2", second, "low", "efficient_hold"),
        ("released", second + batch("last", READ), "high", "override"),
        ("critical", fatal, "high", "override"),
        ("high_hold_1", held, "high", "capable_hold"),
        ("high_hold_2", held_twice, "high", "capable_hold"),
        ("middle", middle, "medium", "fall_open"),
        ("pool_hold", middle_once, "medium", "pool_hold"),
        ("pool_override", middle_once + batch("oom2", FATAL), "high", "override"),
        ("clear_high", OPEN + batch("r", READ) * 3 + batch("f", FAIL), "high", "dimensions"),
        ("ids", f["ids"], "medium", "dimensions"),
        ("orphan", f["orphan"], "high", "override"),
        ("partial", f["partial"], "low", "dimensions"),
        ("truncated", OPEN + f["rich"][-4:], "high", "override"),
        ("reset", OPEN, "medium", "dimensions"),
    ]
    rows = exchange(exe, "stage", [c[1] for c in cases])
    values = {}
    for (name, history, effort, source), got in zip(cases, rows, strict=True):
        assert (got.get("effort"), got.get("reason")) == (effort, source), (name, got)
        evidence = got["upstream"]
        assert evidence["source"] == ("dimensions" if name == "retry" else source), (name, got)
        d = got["diagnostics"]
        assert d["results"] == sum(m["role"] == "tool" for m in history), (name, d)
        value = (1 + d["signed_score"]) / 2
        values[name] = value
        if source == "dimensions":
            assert isclose(evidence["score"], value) and evidence["confidence"] > evidence["threshold"] == .5
        if source == "fall_open":
            assert "confidence" not in evidence, (name, evidence)
        if name in ("ids", "partial", "middle"):
            assert d["severity"] == 0, (name, d)
        if name in ("low_hold_1", "low_hold_2", "released", "orphan", "truncated"):
            assert d["severity"] == 1, (name, d)
        if name == "partial":
            assert d["production"] > 0 and d["results"] == 1, d
    assert rows[0] == rows[-1] and values["open"] == .5
    assert 1/3 < values["ambiguous_low"] < 5/12 and 2/3 < values["ambiguous_high"] < 5/6
    print(f"STAGE PASS {len(cases)} prefixes; fall_open {values['ambiguous_low']:.6f} -> low, "
          f"{values['ambiguous_high']:.6f} -> medium; partial production={rows[-3]['diagnostics']['production']:.3f}")


def direct_check(exe, fixtures):
    rows = []
    for i, history in enumerate(fixtures.values()):
        rows.extend([history, {"target": LEVELS[i % 3]}])
    rows.extend([OPEN, {"target": "not_a_candidate"}])
    results = exchange(exe, "classifier", rows)
    assert "error" in results[-1] and "effort" not in results[-1]
    native = {}
    for i, name in enumerate(fixtures):
        req, verdict = results[2*i:2*i+2]
        assert req.get("questions") == QUESTIONS, (name, req.keys())
        assert tuple(req["questions"]["route"]["criteria"]) == LEVELS
        target = LEVELS[i % 3]
        assert verdict.get("effort") == target and verdict["upstream"] == dict(
            source="decision_classifier", verdict="direct", selected=target), (name, verdict)
        messages = native[name] = req["input"]
        assert messages[0] == dict(role="user", content=[dict(type="text", text=TASK)]), name
        assert not any(s in str(messages) for s in ("PRIVATE_SYSTEM", "RAW_SECRET", "PRIVATE_REASONING"))
    assert len(native["open"]) == 1
    assert str(native["retry"]).count("FORMAT_HINT") == 2
    rich = str(native["rich"])
    assert all(x in rich for x in ("COMMAND_MIDDLE", "RESULT_MIDDLE", "HEAD_ONLY", "TAIL_ONLY",
                                    "PLAN_edit", "PLAN_rich", "FORMAT_HINT"))
    assert "elided_chars" not in rich
    ids = native["ids"]
    assert [b["id"] for b in ids[1]["content"] if b["type"] == "tool_call"] == ["call_ids_0", "call_ids_1"]
    assert [m["content"][0]["tool_call_id"] for m in ids[2:]] == ["call_ids_1", "call_ids_0"]
    assert all(m["role"] == "user" and m["content"][0]["type"] == "tool_result" for m in ids[2:])
    assert ids[-1]["content"][0]["content"][0]["text"] == "Process exited with code 0\nOutput:\nMemoryError"
    assert native["orphan"][-1]["content"][0]["tool_call_id"] == "call_orphan"
    assert "SKIPPED_WRITE" in str(native["partial"]) and len(native["partial"]) == 3
    assert len(native["window"]) == 12 and "PLAN_old" not in str(native["window"])
    assert native["window"][1]["content"][-1]["id"] == "call_pair_1"
    assert len(native["unpaired"]) == 11 and "PLAN_old" not in str(native["unpaired"])
    assert native["unpaired"][1]["content"][0]["tool_call_id"] == "call_pair_0"
    assert native["unpaired"][2]["content"][0]["tool_call_id"] == "unpaired_id"
    print(f"DIRECT PASS {len(fixtures)} interactive prefixes + invalid target; "
          "window=task+11 paired, task+10 unmatched")
    return native


def adapter_check(folder, exe, f, native):
    if (folder / "evidence.py").exists():  # flat, deployed survey05n bundle
        sys.path.insert(0, str(folder))
        import routing as rt
    else:  # checkout: survey/routing.py imports dynamic/evidence.py
        sys.path.insert(0, str(folder.parent))
        from survey import routing as rt
    assert Path(rt.__file__).resolve() == folder / "routing.py"
    original = deepcopy(f)
    states = {k: rt.summary(history, rt.batch(history)) for k, history in f.items()}
    for k, s in states.items():
        task = s.splitlines()[0].removeprefix("Coding task: ")
        assert len(task) == (780 if k == "open" else 465) and len(s) <= 1500, k
        assert task.startswith("TASK_HEAD") and task.endswith("TASK_TAIL") and " ... " in task, k
        assert not any(x in s for x in ("TASK_MIDDLE", "TEMPLATE_HEAD", "PRIVATE_SYSTEM", "RAW_SECRET",
                                        "FORMAT_HINT", "PLAN_", "call_", "PRIVATE_REASONING")), k
        if native:
            assert rt.judge.fingerprint(s) != rt.judge.fingerprint(native[k])
    rich = states["rich"]
    assert "Completed assistant turns: 2." in rich and "Latest tool batch: search,error,error" in rich
    assert rich.count("Command: ") == 2 and "TAIL_ONLY" in rich
    assert not any(x in rich for x in ("HEAD_ONLY", "rg unknown", "COMMAND_MIDDLE", "RESULT_MIDDLE"))
    line = rich.splitlines()[-2]
    cmd, out = line.removeprefix("Command: ").split(". Exit: 1. Output: ")
    assert cmd == LONG_CMD[:50] + " ... " + LONG_CMD[-45:]
    assert out == LONG_OUT[:89] + " ... " + LONG_OUT[-84:]
    assert "Command: make. Exit: 0. Output: OK_MAKE\nCommand: cat ./file. Exit: 0. Output: MemoryError" in states["ids"]
    assert "normal,unknown" in states["orphan"] and "Command: . Exit: 0." in states["orphan"]
    assert "SKIPPED_WRITE" not in states["partial"] and "SUBMIT" not in states["partial"]
    assert states["partial"].count("Command: ") == 1 and "Command: cat ./file." in states["partial"]
    assert states["window"] == states["unpaired"] and "PAIR_OUT" not in states["window"]
    assert "RAW_SECRET" not in str(rt.upstream.visible(f["rich"]))
    # Retries never enter libsy in either arm, even if a direct probe would accept them.
    for arm in ("classifier", "stage"):
        r = rt.Survey(arm)
        r.held = "low"
        with patch.object(rt.upstream, "libsy", side_effect=AssertionError("routed a retry")), \
             patch.object(rt, "post", side_effect=AssertionError("charged a retry")):
            result = r.decide(f["retry"], {}, "0"*32)
        r.close()
        assert (result["reason"], result["effort"]) == ("format_retry", "low")
        assert result["evidence"]["calls"] == [] and "judge" not in result
    assert original == f
    print(f"SUMMARY PASS {len(f)} states + 2 retry guards; issue=780/465, "
          "commands<=2 x 100, outputs<=2 x 178, truncated=tail only")
    if not exe:
        return

    sent = []
    def offline(port, path, payload, **kwargs):
        assert (port, path, payload["arm"]) == (28709, "/decide", "classifier")
        assert payload["questions"] == QUESTIONS
        sent.append(payload["text"])
        choice = LEVELS[(len(sent)-1) % 3]
        scores = {k: float(k == choice) for k in LEVELS}
        return dict(id=payload["id"], arm="classifier", scores=dict(route=scores),
                    state_hash=rt.judge.fingerprint(payload["text"]), question_hash=rt.judge.fingerprint(QUESTIONS),
                    answers=dict(route=dict(choice=choice)))

    assert exe.name == "stage05", "The frozen survey wrapper expects this binary filename"
    router = rt.Survey("classifier")
    with patch.object(rt, "post", side_effect=offline), patch.object(rt.upstream, "BIN", exe.parent):
        for i, (name, expected) in enumerate((("open", "low"), ("edit", "medium"), ("retry", "medium"),
                                               ("rich", "high"))):
            result = router.decide(f[name], {}, f"{i:032x}")
            assert result["effort"] == expected and result["state_sha256"] == rt.judge.fingerprint(states[name])
            if name != "retry":
                assert result["upstream"]["selected"] == expected and result["target"] == expected
    router.close()
    assert sent == [states[k] for k in ("open", "edit", "rich")] and original == f
    print("ADAPTER PASS 4 requests, 3 deterministic /decide responses, 0 network calls; "
          "question identical, summary substituted, retry held")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage05", type=Path, nargs="?", help="frozen Linux binary from survey05n")
    parser.add_argument("--adapter-dir", type=Path, help="also test survey/ or deployed survey05n/ locally")
    parser.add_argument("--projection-only", action="store_true", help="adapter-only checks without Linux")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run without -O or PYTHONOPTIMIZE so assertions are active")
    if (args.stage05 is None) != args.projection_only:
        parser.error("supply either a stage05 path or --projection-only")
    exe = args.stage05.resolve() if args.stage05 else None
    f = prefixes()
    native = None
    if exe:
        digest = sha256(exe.read_bytes()).hexdigest()
        if digest != BINARY_SHA:
            parser.error(f"stage05 differs from survey05n: {digest}")
        print("stage05 sha256", digest)
        stage_check(exe, f)
        native = direct_check(exe, f)
    if args.adapter_dir or args.projection_only:
        folder = args.adapter_dir or Path(__file__).resolve().parents[1]
        adapter_check(folder.resolve(), exe, f, native)


if __name__ == "__main__":
    main()
