"""使用合成日志验证路由报表和命令行导出。"""

import json

from scripts.analyze_logs import analyze, main


def write_rows(path, rows):
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows), encoding="utf-8")


def test_counts_and_latency_percentile(tmp_path):
    path = tmp_path / "routing.jsonl"
    rows = [
        {"decision_ms": i, "stream": i <= 3, "status_code": 502 if i == 2 else 200,
         "stream_outcome": "completed" if i == 1 else "incomplete",
         "profile": "high" if i == 1 else "low"}
        for i in range(1, 21)
    ]
    rows[0].update(prompt_tokens=10, cached_tokens=8, completion_tokens=4, reasoning_tokens=2,
                   estimated_cost_usd=0.125, ttft_ms=10, switch_triggered=True)
    rows[1].update(http_status_code=200, ttft_ms=None, prompt_tokens=90, cached_tokens=2,
                   completion_tokens=3, reasoning_tokens=1, estimated_cost_usd=0.25, handoff_triggered=True)
    rows[2].update(http_status_code=503, ttft_ms=6, masking_triggered=True)
    write_rows(path, rows)
    report, blank, broken = analyze(path)
    assert (blank, broken) == (0, 0)
    for label, value in {
        "请求总数": "20", "HTTP 200 成功率": "95.0%", "流完成率": "33.3%",
        "决策耗时均值（毫秒）": "10.50", "决策耗时 P95（毫秒）": "19.00", "首字延迟均值（毫秒）": "8.00",
        "high 调用次数（占比）": "1（5.0%）", "low 调用次数（占比）": "19（95.0%）",
        "输入词元数": "100", "缓存词元数": "10", "缓存命中率": "10.0%", "输出词元数": "7", "推理词元数": "3",
        "档位切换次数": "1", "防锚定交接次数": "1", "观察遮蔽次数": "1", "累计估算费用（美元）": "0.375000",
    }.items():
        assert f"| {label} | {value} |" in report


def test_missing_fields_and_empty_file(tmp_path):
    path = tmp_path / "routing.jsonl"
    path.write_text("", encoding="utf-8")
    report, _, _ = analyze(path)
    assert "| 请求总数 | 0 |" in report and "| HTTP 200 成功率 | 0.0% |" in report
    write_rows(path, [{}, {"decision_ms": None, "ttft_ms": "错误", "profile": None, "prompt_tokens": False}])
    report, _, broken = analyze(path)
    assert broken == 0
    assert "| 缓存命中率 | 0.0% |" in report and "| 流完成率 | 0.0% |" in report
    assert "| 决策耗时 P95（毫秒） | — |" in report and "| 首字延迟均值（毫秒） | — |" in report
    assert "| 未记录档位 调用次数（占比） | 2（100.0%） |" in report


def test_session_prefix_comparison_and_markdown_export(tmp_path, capsys):
    path = tmp_path / "routing.jsonl"
    stems = ["动态策略-无交接-001", "动态策略-无交接-" + "a" * 32, "静态组-01234567-89ab-cdef-0123-456789abcdef"]
    write_rows(path, [{"session_id": name, "profile": "medium", "decision_ms": i, "stream": False}
                      for i, name in enumerate(stems)])
    with path.open("ab") as stream:
        stream.write(b"\n\n{invalid}\n[1]\n\xff\n")
    output = tmp_path / "成果" / "对比.md"
    assert main(["--input", str(path), "--group-by", "prefix", "--output", str(output)]) == 0
    printed = capsys.readouterr()
    assert printed.out == output.read_text(encoding="utf-8")
    assert "警告：已跳过 1 个空行、3 个损坏或非对象记录" in printed.err
    assert "| 指标 | 整体 | 前缀 动态策略-无交接 | 前缀 静态组 |" in printed.out
    assert "| 请求总数 | 3 | 2 | 1 |" in printed.out
    sessions, _, _ = analyze(path, "session")
    assert all(f"会话 {name} |" in sessions for name in stems)


def test_short_hex_run_ids_merge_only_the_final_segment(tmp_path):
    path = tmp_path / "routing.jsonl"
    uuid = "01234567-89ab-cdef-0123-456789abcdef"
    sessions = ["auto-full-868b6d79", "auto-full:DEADBEEF", "auto-full_0123456789ab",
                "no-handoff-868b6d79", "no-handoff_002", f"no-handoff:{uuid}",
                "team:trial_mode-aabbccdd", "team:trial_mode", "auto-full", uuid]
    write_rows(path, [{"session_id": name} for name in sessions])
    report, _, _ = analyze(path, "prefix")
    assert f"| 指标 | 整体 | 前缀 {uuid} | 前缀 auto-full | 前缀 no-handoff | 前缀 team:trial_mode |" in report
    assert "| 请求总数 | 10 | 1 | 4 | 3 | 2 |" in report
    by_session, _, _ = analyze(path, "session")
    assert all(f"会话 {name} |" in by_session for name in sessions)
