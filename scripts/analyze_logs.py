"""汇总路由审计日志，生成可比较多组实验的中文报表。"""

import argparse
import json
import math
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from html import escape
from pathlib import Path


TOKEN_FIELDS = {
    "输入词元数": "prompt_tokens", "缓存词元数": "cached_tokens",
    "输出词元数": "completion_tokens", "推理词元数": "reasoning_tokens",
}
TRIGGER_FIELDS = {
    "档位切换次数": "switch_triggered", "防锚定交接次数": "handoff_triggered",
    "观察遮蔽次数": "masking_triggered",
}
# 只剥离末尾的编号、短哈希或完整 UUID，保留组名内部的分隔符。
RUN_SUFFIX = re.compile(
    r"(?:^|[-:_])(?:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|[0-9a-f]{8,}|[0-9]+)\Z",
    re.IGNORECASE,
)
DEFAULT_LOG = Path(__file__).resolve().parents[1] / "logs" / "routing.jsonl"


def percentage(part: int, total: int) -> str:
    return f"{part / total:.1%}" if total else "0.0%"


def measurement(value) -> bool:
    return type(value) in (int, float) and 0 <= value <= sys.float_info.max


@dataclass
class Summary:
    counts: Counter = field(default_factory=Counter)
    profiles: Counter = field(default_factory=Counter)
    decisions: list[float] = field(default_factory=list)
    ttft_sum: float = 0.0
    cost: float = 0.0

    def record(self, row: dict) -> None:
        self.counts["requests"] += 1
        status = row.get("http_status_code")
        if status is None:
            status = row.get("status_code")
        self.counts["http_200"] += status == 200
        if row.get("stream") is True:
            self.counts["streams"] += 1
            self.counts["completed"] += row.get("stream_outcome") == "completed"
        profile = row.get("profile")
        self.profiles[profile if isinstance(profile, str) and profile else "未记录档位"] += 1
        for key in TOKEN_FIELDS.values():
            value = row.get(key)
            if type(value) is int and value >= 0:
                self.counts[key] += value
        for key in TRIGGER_FIELDS.values():
            self.counts[key] += row.get(key) is True
        if measurement(value := row.get("decision_ms")):
            self.decisions.append(value)
        if measurement(value := row.get("ttft_ms")):
            self.ttft_sum += value
            self.counts["ttft_samples"] += 1
        if measurement(value := row.get("estimated_cost_usd")):
            self.cost += value

    def metrics(self, profiles: list[str]) -> dict:
        c = self.counts
        times = sorted(self.decisions)
        values = {
            "请求总数": c["requests"],
            "HTTP 200 成功率": percentage(c["http_200"], c["requests"]),
            "流完成率": percentage(c["completed"], c["streams"]),
            "流完成数 / 流请求数": f"{c['completed']} / {c['streams']}",
            "决策耗时均值（毫秒）": f"{sum(times) / len(times):.2f}" if times else "—",
            "决策耗时 P95（毫秒）": f"{times[math.ceil(0.95 * len(times)) - 1]:.2f}" if times else "—",
            "首字延迟均值（毫秒）": f"{self.ttft_sum / c['ttft_samples']:.2f}" if c["ttft_samples"] else "—",
        }
        for profile in profiles:
            n = self.profiles[profile]
            values[f"{profile} 调用次数（占比）"] = f"{n}（{percentage(n, c['requests'])}）"
        values.update((label, c[key]) for label, key in TOKEN_FIELDS.items())
        values["缓存命中率"] = percentage(c["cached_tokens"], c["prompt_tokens"])
        values.update((label, c[key]) for label, key in TRIGGER_FIELDS.items())
        values["累计估算费用（美元）"] = f"{self.cost:.6f}"
        return values


def cell(value) -> str:
    return escape(str(value), quote=False).replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def analyze(path: Path, group_by: str | None = None) -> tuple[str, int, int]:
    """逐行统计；仅保留计算精确分位数所需的耗时样本。"""
    total = Summary()
    groups: dict[str, Summary] = {}
    blank = broken = 0
    with path.open("rb") as lines:
        for raw in lines:
            if not raw.strip():
                blank += 1
                continue
            try:
                row = json.loads(raw.decode(encoding="utf-8-sig"))
            except (ValueError, RecursionError):
                row = None
            if not isinstance(row, dict):
                broken += 1
                continue
            total.record(row)
            if group_by:
                name = row.get("experiment_tag" if group_by == "tag" else "session_id")
                if not isinstance(name, str) or not name:
                    name = "未记录标签" if group_by == "tag" else "未记录会话"
                if group_by == "prefix":
                    name = RUN_SUFFIX.sub("", name) or name
                if name not in groups:
                    groups[name] = Summary()
                groups[name].record(row)
    profiles = ["low", "medium", "high"]
    profiles.extend(sorted(total.profiles.keys() - set(profiles)))
    columns = [("整体", total.metrics(profiles))]
    label = {"session": "会话", "prefix": "前缀", "tag": "标签"}.get(group_by)
    columns.extend((f"{label} {name}", groups[name].metrics(profiles)) for name in sorted(groups))
    rows = [["指标", *(name for name, _ in columns)], ["---", *["---:"] * len(columns)]]
    for metric in columns[0][1]:
        rows.append([metric, *(values[metric] for _, values in columns)])
    table = "\n".join("| " + " | ".join(cell(v) for v in row) + " |" for row in rows)
    return "# 路由审计统计\n\n" + table + "\n", blank, broken


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", "--log", type=Path, default=os.environ.get("ROUTER_LOG_PATH") or DEFAULT_LOG,
                        help="审计日志路径")
    parser.add_argument("--group-by", choices=("session", "prefix", "tag"), help="按会话、实验前缀或模型标签分组")
    parser.add_argument("--output", type=Path, help="同时导出中文报表")
    args = parser.parse_args(argv)
    try:
        if args.output and args.input.resolve() == args.output.resolve():
            parser.error("输出文件与输入日志不能使用同一路径")
        report, blank, broken = analyze(args.input, args.group_by)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(report, encoding="utf-8")
    except OSError as exc:
        print(f"读写文件失败：{exc}", file=sys.stderr)
        return 1
    print(report, end="")
    if blank or broken:
        print(f"警告：已跳过 {blank} 个空行、{broken} 个损坏或非对象记录。", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
