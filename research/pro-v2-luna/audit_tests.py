"""Audit exported verifier summaries against the frozen Pro V2 test configurations."""
import argparse
import ast
import json
from pathlib import Path
import tarfile

ROOT = Path(__file__).resolve().parent


def check(ok, message):
    if not ok:
        raise ValueError(message)


def unique(pairs):
    obj = dict(pairs)
    check(len(obj) == len(pairs), "JSON 出现重复键")
    return obj


def test_names(value):
    # Match tests/test.sh for JSON lists and Python lists encoded as strings.
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            value = ast.literal_eval(value)
    check(isinstance(value, list) and all(isinstance(v, str) and v for v in value),
          "必测项目列表格式错误")
    return set(value)


def required_counts(root):
    cases = json.loads((root / "cases.json").read_bytes())
    index = {c["id"]: i for i, c in enumerate(cases)}
    check(len(index) == len(cases) == 50, "冻结题单缺失或重复")
    counts = {}
    with tarfile.open(root / "local/tasks.tgz") as tar:
        for m in tar:
            if not m.name.endswith("/tests/config.json"):
                continue
            _, task, _, _ = m.name.split("/")
            check(task in index and task not in counts and m.name == f"tasks/{task}/tests/config.json",
                  f"测试配置重复或不属于冻结题单 {m.name}")
            config = json.load(tar.extractfile(m), object_pairs_hook=unique)
            counts[task] = len(test_names(config["fail_to_pass"]) | test_names(config["pass_to_pass"]))
            check(counts[task] > 0, f"题 {index[task]} 没有必测项目")
    check(counts.keys() == index.keys(), "冻结题单的测试配置不完整")
    return index, counts


def audit(root, final=False):
    index, expected = required_counts(root)
    done = {}
    for node in range(1, 5):
        path = root / f"local/{node}.jsonl"
        summary = root / f"local/{node}-tests.json"
        if not path.exists() and not summary.exists():
            continue
        logs = json.loads(summary.read_bytes(), object_pairs_hook=unique) if summary.exists() else {}
        check(isinstance(logs, dict), f"节点 {node} 判分摘要格式错误")
        records = path.read_bytes().splitlines() if path.exists() else []
        for line in records:
            row = json.loads(line, object_pairs_hook=unique)
            task, i = row["id"], row["index"]
            ctx = f"节点 {node} 题 {i} {task}"
            check(type(i) is int and index.get(task) == i and i not in done, f"{ctx} 未知或重复题目")
            check(task in logs, f"{ctx} 缺少重判摘要")
            log = logs.pop(task)
            required, passed = log["required"], log["passed"]
            check(type(required) is int and required == expected[task],
                  f"{ctx} 必测数 {required} 与配置 {expected[task]} 不一致")
            check(type(passed) is int and 0 <= passed <= required, f"{ctx} 通过数异常 {passed}")
            success = passed == required
            check(type(row["resolved"]) is int and row["resolved"] == int(success)
                  and log["result"] == ("PASSED" if success else "FAILED"),
                  f"{ctx} 通过数 {passed}/{required} 与 RESULT 或 resolved 不一致")
            done[i] = (task, passed, required)
        check(not logs, f"节点 {node} 存在无对应判分记录的摘要 {sorted(logs)}")
    check(not final or len(done) == len(index), f"仅核验 {len(done)}/50 题")
    failed = [(i, task, p, n) for i, (task, p, n) in sorted(done.items()) if p < n]
    lines = ["### 官方必测项目核验", "",
             f"已核验 {len(done)}/50 题，其中 {len(done)-len(failed)} 题通过，"
             f"{len(failed)} 题未通过。按题合计通过 {sum(p for _, p, _ in done.values()):,} / "
             f"{sum(n for _, _, n in done.values()):,} 个必测项目。"
             "每题的必测项目取 `fail_to_pass` 和 `pass_to_pass` 的并集，全部通过才算该题通过。"]
    if failed:
        lines.extend(["", "| 题号 | 实例 | 通过项目 / 必测项目 |", "|---:|---|---:|"])
        lines.extend(f"| {i} | `{task}` | {p} / {n} |" for i, task, p, n in failed)
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--final", action="store_true", help="require all 50 verdicts")
    text = audit(ROOT, parser.parse_args().final)
    (ROOT / "local/test-summary.md").write_text(text, encoding="utf-8")
    print(text.splitlines()[2])
