"""用本地合成数据验证评测合并、缺失指标和命令行导出。"""

import json
import subprocess
import sys
from pathlib import Path

from scripts.eval_merge import build_report


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def write_log(root, rows):
    (root / "routing.jsonl").write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")


def test_manifest_denominator_gap_recovery_cost_and_audit_metrics(tmp_path):
    groups = ["low", "high", "auto-router+no_handoff"]
    write_json(tmp_path / "manifest.json", {"groups": groups, "instance_ids": ["a", "b", "c", "d"]})
    for name, passed in zip(groups, [["a"], ["a", "b", "c", "outside"], ["b", "b", "c"]]):
        write_json(tmp_path / name / "arbitrary__model.run-name.json", {
            "total_instances": 300, "submitted_ids": ["a", "b", "c"], "resolved_ids": passed,
        })
    tag = groups[-1]
    write_log(tmp_path, [
        {"experiment_tag": "high", "profile": "high", "estimated_cost_usd": 2.0},
        {"experiment_tag": tag, "profile": "low", "estimated_cost_usd": 0.25,
         "switch_triggered": True, "handoff_triggered": False, "masking_triggered": True,
         "decision_ms": 0.5, "ttft_ms": 7, "prompt_tokens": 10, "cached_tokens": 8},
        {"experiment_tag": tag, "profile": "high", "estimated_cost_usd": 0.75,
         "switch_triggered": False, "handoff_triggered": False, "masking_triggered": False,
         "decision_ms": 2.5, "prompt_tokens": 90, "cached_tokens": 2},
        {"session_id": tag, "profile": "high", "estimated_cost_usd": 100},
        {"experiment_tag": "different", "session_id": tag, "profile": "low"},
    ])
    report = build_report(tmp_path)
    for line in [
        "| 指标 | low | high | auto-router+no_handoff |",
        "| 总题数 | 4 | 4 | 4 |", "| 通过数 | 1 | 3 | 2 |",
        "| 通过率（Resolve Rate） | 25.0% | 75.0% | 50.0% |",
        "| 性能差距恢复率（PGR） | 0.0% | 100.0% | 50.0% |",
        "| 相对 high 的成本节省率（Cost Reduction） | — | 0.0% | 50.0% |",
        "| 累计估算费用（美元） | — | 2.000000 | 1.000000 |", "| 请求总数 | — | 1 | 2 |",
        "| low 调用次数（占比） | — | 0（0.0%） | 1（50.0%） |",
        "| medium 调用次数（占比） | — | 0（0.0%） | 0（0.0%） |",
        "| high 调用次数（占比） | — | 1（100.0%） | 1（50.0%） |",
        "| 档位切换次数 | — | — | 1 |", "| 防锚定交接次数 | — | — | 0 |", "| 观察遮蔽次数 | — | — | 1 |",
        "| 缓存词元数 / 输入词元数 | — | — | 10 / 100 |", "| 缓存命中率 | — | — | 10.0% |",
        "| 决策耗时均值（毫秒） | — | — | 1.50 |", "| 决策耗时 P95（毫秒） | — | — | 2.50 |",
        "| 首字延迟均值（毫秒） | — | — | 7.00 |",
    ]:
        assert line in report


def test_missing_results_logs_baselines_and_zero_denominators(tmp_path):
    write_json(tmp_path / "low" / "preds.json", {"a": {"model_patch": ""}})
    (tmp_path / "auto-router").mkdir()
    report = build_report(tmp_path)
    assert "| 指标 | auto-router | low |" in report
    for key in ("通过数", "通过率（Resolve Rate）", "性能差距恢复率（PGR）",
                "请求总数", "累计估算费用（美元）", "相对 high 的成本节省率（Cost Reduction）"):
        assert f"| {key} | — | — |" in report
    assert "| 总题数 | — | 1 |" in report

    write_json(tmp_path / "manifest.json", {"groups": ["low", "high"], "instance_ids": ["a", "b"]})
    for name in ("low", "high"):
        write_json(tmp_path / name / "evaluation.json", {"resolved_instances": 0, "total_instances": 500})
    write_log(tmp_path, [{"experiment_tag": name, "estimated_cost_usd": 0.0, "cached_tokens": 0,
                          "prompt_tokens": 0} for name in ("low", "high")])
    report = build_report(tmp_path)
    assert "| 通过率（Resolve Rate） | 0.0% | 0.0% |" in report
    assert "| 性能差距恢复率（PGR） | — | — |" in report
    assert "| 相对 high 的成本节省率（Cost Reduction） | — | — |" in report
    assert "| 缓存命中率 | — | — |" in report


def test_official_report_formats_and_denominators(tmp_path):
    write_json(tmp_path / "a" / "evaluation.json", {"submitted_instances": 4, "total_instances": 500, "resolved_instances": 2})
    write_json(tmp_path / "b" / "unrelated-filename.json", {"total_instances": 300, "resolved_ids": ["x", "z"]})
    write_json(tmp_path / "b" / "preds.json", {"x": {}, "y": {}})
    write_json(tmp_path / "c" / "logs/run_evaluation/example/results.json", {
        "submitted_ids": ["x", "y", "z"], "resolved_ids": ["y"], "total_instances": 300,
    })
    write_json(tmp_path / "d" / "only-stats.json", {"total_instances": 10, "resolved_instances": 3})
    report = build_report(tmp_path)
    assert "| 总题数 | 4 | 2 | 3 | 10 |" in report
    assert "| 通过数 | 2 | 1 | 1 | 3 |" in report
    assert "| 通过率（Resolve Rate） | 50.0% | 50.0% | 33.3% | 30.0% |" in report
    assert "d 使用报告的 total_instances 作分母" in report


def test_partial_usage_keeps_unmeasured_requests_out_of_ratios(tmp_path):
    write_json(tmp_path / "manifest.json", {"groups": ["high", "auto-router"]})
    write_log(tmp_path, [
        {"experiment_tag": "high", "estimated_cost_usd": 1.0},
        {"experiment_tag": "auto-router", "estimated_cost_usd": 0.25, "prompt_tokens": 90},
        {"experiment_tag": "auto-router", "prompt_tokens": 10, "cached_tokens": 5},
    ])
    report = build_report(tmp_path)
    assert "| 累计估算费用（美元） | 1.000000 | 0.250000 |" in report
    assert "| 相对 high 的成本节省率（Cost Reduction） | 0.0% | — |" in report
    assert "| 缓存命中率 | — | 50.0% |" in report


def test_cli_exports_utf8_markdown(tmp_path):
    write_json(tmp_path / "动态组" / "evaluation.json", {"resolved_ids": [], "submitted_ids": ["a"]})
    out = tmp_path / "成果" / "报告.md"
    script = Path(__file__).resolve().parents[1] / "scripts" / "eval_merge.py"
    cli = subprocess.run([sys.executable, "-X", "utf8", str(script), str(tmp_path), "--output", str(out)],
                         cwd=tmp_path, text=True, encoding="utf-8", capture_output=True, check=True)
    assert out.read_text(encoding="utf-8") == cli.stdout
    assert "| 指标 | 动态组 |" in cli.stdout
    assert "| 通过率（Resolve Rate） | 0.0% |" in cli.stdout
    assert build_report(tmp_path) == cli.stdout
