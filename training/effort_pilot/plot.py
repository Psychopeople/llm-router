"""Chinese trial figures from scored observations. Requires matplotlib and a CJK font."""
from __future__ import annotations

import argparse
from collections import defaultdict
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
from matplotlib import font_manager
from matplotlib import pyplot as plt
from matplotlib.patches import Rectangle

from .prepare import check, read, table, EFFORTS
from .contrast_audit import paired_results

INK, MUTED, PALE = "#122D41", "#475E71", "#DCE6EB"
BLUE, ORANGE, TEAL = "#155EA4", "#99430C", "#007366"
LEVEL = dict(low="低", medium="中", high="高")
NAMES = dict(medium="固定中档", low="固定低档", high="固定高档", v2="v2 规则",
             linear="线性模型", catboost="CatBoost")
METHODS = tuple(NAMES)
NAMES["paired"] = "差值回归 *"


def setup(font):
    fonts = {f.name for f in font_manager.fontManager.ttflist}
    name = next((f for f in (font, "Microsoft YaHei", "Noto Sans CJK SC", "Source Han Sans SC",
                              "PingFang SC", "SimHei") if f and f in fonts), None)
    check(name, "Install a Chinese font or use --font 'family name'")
    plt.rcParams.update({"font.family": name, "font.size": 10.5, "text.color": INK, "pdf.fonttype": 42,
                         "axes.unicode_minus": False, "figure.facecolor": "white", "savefig.facecolor": "white"})


def canvas(height):
    fig = plt.figure(figsize=(11.5, height))
    ax = fig.add_axes([.035, .018, .93, .964])
    ax.set(xlim=(0, 100), ylim=(height, 0))
    ax.axis("off")
    return fig, ax


def label(ax, x, y, s, size=10.5, color=INK, align="left", bold=False):
    ax.text(x, y, s, ha=align, va="center", color=color, fontsize=size, weight="bold" if bold else "normal")


def area(ax, x, y, w, h, color):
    ax.add_patch(Rectangle((x, y), w, h, fc=color, ec="none"))


def issue(task):
    name = "Sphinx" if task.startswith("sphinx") else "Astropy"
    return f"{name}  {task.rsplit('-', 1)[1]}"


def matrix(folder):
    rows = table(folder / "observed.csv")
    extra = paired_results(folder)
    chosen = {(r["point"], r["method"]): r["selected"] for r in table(folder / "decisions.csv")
              if r["fold"] == "task"}
    if extra:
        for pid, r in extra["task"]["decisions"].items():
            chosen[pid, "paired"] = r["selected"]
    states = defaultdict(dict)
    for r in rows:
        states[(r["task"], int(r["first_step"]), r["point"])][r["effort"]] = r
    differing = sum(len({r["resolved"] for r in g.values()}) > 1 for g in states.values())
    h = 2.33 + .355 * len(states)
    fig, ax = canvas(h)
    label(ax, 0, .23, "同一步切换思考强度，结果如何？", 18, bold=True)
    label(ax, 100, .24, "01    /    分支实测", 10, TEAL, "right", True)
    label(ax, 0, .62, f"{len(states)} 个决策点中，{differing} 个点的三档结果有差异。每格显示最终判分和从该步到结束的估算费用，单位为千分之一美元。", 10.5, MUTED)
    area(ax, 0, .91, 100, .38, INK)
    label(ax, 1, 1.1, "任务", 10.5, "white", bold=True)
    markers = [("v2", 78.7), ("catboost", 87), ("paired", 96)] if extra else [("v2", 81), ("catboost", 94)]
    names = ["v2", "主模型", "差值 *"] if extra else ["v2 选择", "模型选择"]
    for x, s in zip([18, 25, 37, 52, 67] + [x for _, x in markers], ["编号", "第几步", "低档", "中档", "高档"] + names):
        label(ax, x, 1.1, s, 10.5, "white", "center", True)
    prev = None
    for j, ((task, step, point), cells) in enumerate(sorted(states.items())):
        y = 1.49 + j * .355
        check(set(cells) == set(EFFORTS), "Incomplete point")
        if j % 2 == 1:
            area(ax, 0, y-.168, 100, .336, "#F5F8FA")
        if task != prev:
            if prev:
                area(ax, 0, y-.183, 100, .011, "#B9CBD6")
            label(ax, 1, y, issue(task), 10.2, bold=True)
            prev = task
        if len({r["resolved"] for r in cells.values()}) > 1:
            area(ax, 14.55, y-.113, .42, .226, TEAL)
        label(ax, 18, y, point, 10, INK, "center")
        label(ax, 25, y, str(step), 10, MUTED, "center")
        for e, x in zip(EFFORTS, (37, 52, 67)):
            r = cells[e]
            ok = int(r["resolved"])
            col = BLUE if ok else ORANGE
            status = "通过" if ok else ("无提交" if r["status"] != "Submitted" else "未过")
            area(ax, x-7.23, y-.157, 14.46, .314, "#E7F2FC" if ok else "#FDEBDD")
            label(ax, x-6.15, y, status, 9.5, col)
            label(ax, x+6.15, y, f'{float(r["cost"])*1000:.2f}', 10.2, col, "right", True)
        for method, x in markers:
            e = chosen[point, method]
            label(ax, x, y, LEVEL[e], 10.5, BLUE if int(cells[e]["resolved"]) else ORANGE, "center", True)
    area(ax, 0, h-.8, 100, .012, PALE)
    label(ax, 0, h-.54, "绿色短线标出有分歧的点。仅干预下一个有效动作，之后均为中档。每档只采样一次，差异可能来自生成波动。", 10.1, MUTED)
    foot = "按题留出后预测。主模型为 CatBoost。* 差值回归为事后补充的探索性对照。相邻步骤共享前缀，不能视为独立任务。"
    label(ax, 0, h-.24, foot if extra else "按题留出后预测。相邻步骤共享前缀，不能视为独立任务。", 10.1, MUTED)
    return fig


def comparison(folder):
    data = read(folder / "final_info.json")
    extra = paired_results(folder)
    methods = METHODS + (("paired",) if extra else ())
    h = 9.12 if extra else 8.28
    fig, ax = canvas(h)
    label(ax, 0, .26, "各策略在同一批分支上的表现", 18, bold=True)
    label(ax, 100, .27, "02    /    留出评估", 10, TEAL, "right", True)
    label(ax, 0, .67, f'{data["task_count"]} 道开发题，{data["points"]} 个决策点。先在每道题内求平均，再让每道题等权。条形均从零开始。', 10.5, MUTED)
    xmax = max(r["task_macro_usd"]*1000 for k in ("task", "repository") for r in data[k]["scores"]
               if r["method"] in METHODS) * 1.06
    if extra:
        xmax = max(xmax, max(r["task_macro_usd"]*1060 for r in extra.values()))
    for idx, (key, title) in enumerate((("task", "逐题留出"), ("repository", "按仓库留出"))):
        rows = {r["method"]: r for r in data[key]["scores"]}
        if extra:
            rows["paired"] = extra[key]
        start = 1.15 + idx * (3.58 if extra else 3.16)
        area(ax, 0, start-.195, 100, .39, INK)
        for x, s in ((1, title), (16, "通过率  /  越高越好"), (50, "剩余费用  /  千分之一美元"), (83, "选择次数  低 / 中 / 高")):
            label(ax, x, start, s, 10.3, "white", bold=True)
        for j, method in enumerate(methods):
            y = start + .45 + .421*j
            r = rows[method]
            if method in ("catboost", "medium"):
                area(ax, 0, y-.192, 100, .384, "#E9F6F4" if method == "catboost" else "#F1F5F8")
            if method == "paired":
                area(ax, 0, y-.192, 100, .384, "#F3F0FB")
            label(ax, 1, y, NAMES[method], 10.5, bold=method in ("catboost", "medium"))
            for x, value, fraction, base in ((16, f'{r["task_macro_solved"]:.1%}', r["task_macro_solved"], BLUE),
                                              (50, f'{r["task_macro_usd"]*1000:.2f}', 1000*r["task_macro_usd"]/xmax, ORANGE)):
                area(ax, x, y-.073, 22, .146, "#E1E9ED")
                area(ax, x, y-.073, 22*fraction, .146, base)
                label(ax, x+29, y, value, 10.5, base, "right", True)
            label(ax, 91, y, "  /  ".join(str(r[e]) for e in EFFORTS), 10.5, INK, "center")
    area(ax, 0, h-.85, 100, .012, PALE)
    label(ax, 0, h-.56, "每次只改一个动作，后续固定中档。固定档和 v2 直接查询相应分支。模型仅用当前留出组之外的题训练。", 10.1, MUTED)
    foot = "* 差值回归为查看主试验结果后补做的对照。费用按项目价格及实际缓存用量估算。两组图使用同一批决策点。"
    label(ax, 0, h-.25, foot if extra else "费用按项目价格和实际缓存用量估算。两组图使用同一批决策点。", 10.1, MUTED)
    return fig


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--folder", type=Path, required=True, help="Directory from experiment.py")
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--font")
    params = ap.parse_args()
    setup(params.font)
    params.output.mkdir(parents=True, exist_ok=True)
    tex = []
    for stem, plot, caption in (
        ("Figure_1", matrix, "单步思考强度干预的最终判分与剩余费用。每个决策点保留三个实测分支。"),
        ("Figure_2", comparison, "按题和按仓库划分的留出评估。各题等权，同一任务的状态始终在同一折。"),
    ):
        fig = plot(params.folder)
        for suffix, dpi in ((".png", 300), (".pdf", 300), ("_preview.png", 105)):
            fig.savefig(params.output / (stem + suffix), dpi=dpi)
        plt.close(fig)
        tex.append(r"\begin{figure}[htbp]" + "\n" + r"  \centering" + "\n"
                   + r"  \includegraphics[width=\linewidth]{figures/" + stem + ".pdf}\n"
                   + r"  \caption{" + caption + "}\n" + r"  \label{fig:effort-" + stem[-1] + "}\n"
                   + r"\end{figure}" + "\n")
    (params.output / "figures.tex").write_text("\n".join(tex), encoding="utf-8")


if __name__ == "__main__":
    main()
