"""将 SWE-bench 官方评测和网关路由日志合并为中文 Markdown 报表。"""

import argparse
import json
import sys
from pathlib import Path

if __package__:
    from .analyze_logs import Summary, TRIGGER_FIELDS, cell, measurement
else:
    from analyze_logs import Summary, TRIGGER_FIELDS, cell, measurement


MISSING = "—"
COST = "累计估算费用（美元）"
CACHE = "缓存命中率"
LATENCIES = ("决策耗时均值（毫秒）", "决策耗时 P95（毫秒）", "首字延迟均值（毫秒）")


def read_json(path: Path):
    try:
        with path.open(encoding="utf-8-sig") as source:
            return json.load(source)
    except (FileNotFoundError, ValueError, RecursionError):
        return None


def id_set(value) -> set[str] | None:
    if isinstance(value, list) and all(isinstance(item, str) and item for item in value):
        return set(value)
    return None


def count(value) -> int | None:
    return value if type(value) is int and value >= 0 else None


def prediction_ids(group: Path) -> set[str] | None:
    predictions = read_json(group / "preds.json")
    if isinstance(predictions, dict):
        return set(predictions)
    if isinstance(predictions, list):
        return id_set([row.get("instance_id") if isinstance(row, dict) else None for row in predictions])
    return None


def is_report(data) -> bool:
    return isinstance(data, dict) and (
        id_set(data.get("resolved_ids")) is not None or count(data.get("resolved_instances")) is not None
    )


def group_report(group: Path, notes: list[str]) -> dict:
    """优先读取套件归档的报告，独立使用时按内容识别官方聚合文件。"""
    canonical = group / "evaluation.json"
    if canonical.is_file():
        data = read_json(canonical)
        if is_report(data):
            return data
        notes.append(f"{cell(group.name)} 的 evaluation.json 无法识别。")
        return {}
    candidates = list(group.glob("*.json"))
    candidates.extend(group.glob("logs/run_evaluation/*/results.json"))
    reports = []
    for path in candidates:
        if path.name != "preds.json" and is_report(data := read_json(path)):
            reports.append(data)
    if len(reports) > 1:
        notes.append(f"{cell(group.name)} 有多份聚合报告，请将目标报告保存为 evaluation.json。")
    return reports[0] if len(reports) == 1 else {}


def evaluation(group: Path | None, selected: set[str] | None, notes: list[str]):
    report = group_report(group, notes) if group else {}
    if selected is None and group:
        selected = prediction_ids(group)
    if selected is None:
        selected = id_set(report.get("submitted_ids"))
    total = len(selected) if selected is not None else count(report.get("submitted_instances"))
    if total is None and (reported_total := count(report.get("total_instances"))) is not None:
        incomplete = id_set(report.get("incomplete_ids"))
        if incomplete is not None and len(incomplete) <= reported_total:
            total = reported_total - len(incomplete)
        else:
            total = reported_total
            notes.append(f"{cell(group.name)} 使用报告的 total_instances 作分母，可能覆盖整个数据集划分。")
    resolved_ids = id_set(report.get("resolved_ids"))
    if resolved_ids is None:
        passed = count(report.get("resolved_instances"))
    else:
        passed = len(resolved_ids if selected is None else resolved_ids & selected)
    if passed is not None and total is not None and passed > total:
        notes.append(f"{cell(group.name)} 的通过数超出选题数，请核对报告范围。")
        passed = None
    return total, passed, passed / total if total and passed is not None else None


class Routing(Summary):
    def record(self, row: dict) -> None:
        super().record(row)
        if measurement(row.get("estimated_cost_usd")):
            self.counts["priced"] += 1
        prompt, cached = count(row.get("prompt_tokens")), count(row.get("cached_tokens"))
        if prompt is not None and cached is not None and cached <= prompt:
            self.counts["cache_samples"] += 1
            self.counts["paired_prompt"] += prompt
            self.counts["paired_cached"] += cached
        for flag in TRIGGER_FIELDS.values():
            if type(row.get(flag)) is bool:
                self.counts[f"{flag}_samples"] += 1

    def report_metrics(self, profiles: list[str]) -> dict:
        metrics = self.metrics(profiles)
        observed = self.counts
        wanted = ["请求总数", *(f"{p} 调用次数（占比）" for p in profiles), *TRIGGER_FIELDS, *LATENCIES]
        values = {key: metrics[key] for key in wanted}
        for label, flag in TRIGGER_FIELDS.items():
            if observed[f"{flag}_samples"] != observed["requests"]:
                values[label] = MISSING
        values[COST] = metrics[COST] if observed["priced"] else MISSING
        values["有费用估算的请求数"] = observed["priced"]
        prompt, cached = observed["paired_prompt"], observed["paired_cached"]
        values["缓存词元数 / 输入词元数"] = f"{cached} / {prompt}" if observed["cache_samples"] else MISSING
        values[CACHE] = percent(cached / prompt if prompt else None)
        return values

    def comparable_cost(self) -> float | None:
        return self.cost if self.counts["priced"] == self.counts["requests"] else None


def read_routing(path: Path, notes: list[str]) -> dict[str, Routing]:
    groups: dict[str, Routing] = {}
    if not path.is_file():
        return groups
    broken = 0
    with path.open("rb") as source:
        for line in source:
            if not line.strip():
                continue
            try:
                row = json.loads(line.decode("utf-8-sig"))
            except (ValueError, RecursionError):
                row = None
            if not isinstance(row, dict):
                broken += 1
                continue
            tag = row.get("experiment_tag")
            if isinstance(tag, str) and tag:
                if tag not in groups:
                    groups[tag] = Routing()
                groups[tag].record(row)
    if broken:
        notes.append(f"routing.jsonl 中有 {broken} 条无效记录，已跳过。")
    return groups


def percent(value: float | None) -> str:
    return f"{value:.1%}" if value is not None else MISSING


def build_report(run_dir: Path) -> str:
    manifest = read_json(run_dir / "manifest.json")
    if not isinstance(manifest, dict):
        manifest = {}
    selected = id_set(manifest.get("instance_ids"))
    notes = []
    routes = read_routing(run_dir / "routing.jsonl", notes)
    directories = {p.name: p for p in run_dir.iterdir() if p.is_dir() and not p.name.startswith(".")}
    declared = manifest.get("groups")
    if declared and id_set(declared) is not None:
        groups = list(dict.fromkeys(declared))
    else:
        groups = set(routes)
        for name, directory in directories.items():
            if (name.split("+", 1)[0] in {"low", "medium", "high", "auto-router"}
                    or any(directory.glob("*.json")) or (directory / "logs/run_evaluation").is_dir()):
                groups.add(name)
        groups = sorted(groups)
    if not groups:
        return "# SWE-bench 评测与路由统计\n\n未找到实验组。\n"

    results = {name: evaluation(directories.get(name), selected, notes) for name in groups}
    low = results["low"][2] if "low" in results else None
    high = results["high"][2] if "high" in results else None
    high_cost = routes["high"].comparable_cost() if "high" in routes and "high" in groups else None
    observed_profiles = {p for name in groups if name in routes for p in routes[name].profiles}
    profiles = ["low", "medium", "high"]
    profiles.extend(sorted(observed_profiles - set(profiles)))

    columns = []
    for name in groups:
        total, passed, rate = results[name]
        route = routes.get(name)
        cost = route.comparable_cost() if route else None
        pgr = (rate - low) / (high - low) if None not in (rate, low, high) and high != low else None
        reduction = (high_cost - cost) / high_cost if high_cost and cost is not None else None
        values = {
            "总题数": total if total is not None else MISSING,
            "通过数": passed if passed is not None else MISSING,
            "通过率（Resolve Rate）": percent(rate),
            "性能差距恢复率（PGR）": percent(pgr),
            "相对 high 的成本节省率（Cost Reduction）": percent(reduction),
        }
        if route:
            values.update(route.report_metrics(profiles))
        else:
            values.update(dict.fromkeys(Routing().report_metrics(profiles), MISSING))
        columns.append(values)

    rows = [["指标", *groups], ["---", *["---:"] * len(groups)]]
    rows.extend([key, *(col[key] for col in columns)] for key in columns[0])
    table = "\n".join("| " + " | ".join(cell(item) for item in row) + " |" for row in rows)
    explanation = (
        "通过率按选题数计算。PGR =（本组通过率 - low 通过率）/（high 通过率 - low 通过率）。\n\n"
        "费用累计已记录的估算值。成本节省率 = 1 - 本组费用 / high 费用，要求两组的请求均有估算。"
        "缓存命中率按同时记录有效 cached_tokens 和 prompt_tokens 的请求汇总词元数计算。"
        "缺少测量或分母为零时显示 —。"
    )
    return "# SWE-bench 评测与路由统计\n\n" + table + "\n\n" + explanation + "\n" + "".join("\n" + note + "\n" for note in notes)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path, help="包含各实验组与 routing.jsonl 的运行目录")
    parser.add_argument("--output", type=Path, help="同时将 Markdown 导出到指定路径")
    args = parser.parse_args(argv)
    try:
        report = build_report(args.run_dir)
        if args.output:
            target = args.output.resolve()
            root = args.run_dir.resolve()
            if root in target.parents and target.is_file() and target.suffix.lower() in (".json", ".jsonl"):
                parser.error("输出路径与运行目录内的 JSON 数据文件冲突")
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(report, encoding="utf-8")
    except OSError as exc:
        print(f"读写文件失败：{exc}", file=sys.stderr)
        return 1
    print(report, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
