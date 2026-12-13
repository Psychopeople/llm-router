"""Chinese figures for the completed, verified intervention dataset. Only reads evaluated rows."""
from __future__ import annotations

import argparse
from pathlib import Path

from training.effort_pilot.plot import plt, setup, canvas, area, label, INK, MUTED, TEAL, ORANGE, PALE, BLUE
from training.effort_pilot.prepare import read, table, check, EFFORTS

MODELS = dict(low="固定低档", medium="固定中档", high="固定高档", pilot_direct="原版 · 成功率预测",
              expanded_direct="扩容 · 成功率预测", pilot_paired="原版 · 差值预测", expanded_paired="扩容 · 差值预测")
REPOS = {"pytest-dev__pytest":"pytest", "sympy__sympy":"SymPy", "pydata__xarray":"xarray",
         "sphinx-doc__sphinx":"Sphinx", "astropy__astropy":"Astropy",
         "scikit-learn__scikit-learn":"scikit-learn", "matplotlib__matplotlib":"Matplotlib"}
FILL = "#EEF6F7"


def title(ax, n, heading, description):
    label(ax, 0, .28, f"{n:02d}    /    AGENT ROUTER     •     SWE-BENCH VERIFIED", 9.8, TEAL, bold=True)
    label(ax, 0, .75, heading, 18.5, bold=True)
    label(ax, 0, 1.16, description, 10.9, MUTED)
    area(ax, 0, 1.43, 100, .018, PALE)


def population(folder):
    data = read(folder/"final_info.json")
    rows = table(folder/"train.csv")+table(folder/"validation.csv")
    check(len(rows) == data["all"]["branches"], "Wrong population")
    names = [k for k in REPOS if any(r["repository"] == k for r in rows)]
    gap = .48*(len(names)-5)
    fig, ax = canvas(7.25+gap)
    added = data["added"]
    train, holdout = data["train"], data["validation"]
    title(ax, 1, f"新增 {added['tasks']} 道题、{added['branches']} 条分支，合并后共有 {data['all']['branches']} 条",
          f"合并后训练集有 {train['tasks']} 道题、{train['states']} 个状态、{train['branches']} 条分支。"
          f"独立验证集有 {holdout['tasks']} 道题、{holdout['states']} 个状态、{holdout['branches']} 条分支。")
    label(ax, 0, 1.75, "来源仓库", 10, MUTED, bold=True)
    for x, text in ((21,"原训练题"),(32,"新增训练题"),(44,"验证题"),(54,"状态合计"),(68,"分支合计"),(90,"有分歧的轮数 / 总轮数")):
        label(ax,x,1.75,text,10,MUTED,"center",True)
    for i,key in enumerate(names):
        name = REPOS[key]
        part = [r for r in rows if r["repository"] == key]
        task_counts = [len({r["task"] for r in part if r["split"] == split and (r["stage"]=="pilot")==old})
                       for split, old in (("train",True),("train",False),("validation",False))]
        states = len({r["first_input"] for r in part})
        rounds = {r["point"] for r in part}
        distinct = sum(len({r["resolved"] for r in part if r["point"] == pid})>1 for pid in rounds)
        y = 2.16+i*.48
        if i%2 == 0:
            area(ax, 0, y-.225, 100, .45, "#F3F7F9")
        label(ax, .8, y, name, 11, INK, bold=True)
        for v,x in zip([*task_counts, states, len(part)],(21,32,44,54,68)):
            label(ax, x, y, str(v), 11.4, INK if v else MUTED, "center")
        area(ax, 78, y-.058, 11, .116, PALE)
        area(ax, 78, y-.058, 11*distinct/len(rounds), .116, TEAL)
        label(ax, 99, y, f"{distinct} / {len(rounds)}", 10.8, TEAL, "right", True)
    area(ax, 0, 4.46+gap, 100, .016, PALE)
    rpt = added["repeatability"]
    label(ax, 0, 4.83+gap, f"同一状态重复两轮时，解题结果有多稳定？", 13.2, bold=True)
    for x, n, caption, color in ((0,rpt["same_effort_disagreement"],"同档跨轮，结果不同",TEAL),
                                 (35,rpt["other_effort_disagreement"],"同轮跨档，结果不同",ORANGE),
                                 (70,added["discordant"]/added["triples"],"新增轮次中，三档结果有分歧",BLUE)):
        label(ax, x, 5.34+gap, f"{n:.1%}", 18, color, bold=True)
        label(ax, x, 5.76+gap, caption, 10.6, INK)
    area(ax, 0, 6.10+gap, 100, .015, PALE)
    label(ax, 0, 6.40+gap, f"前两项仅比较重复采样的 {rpt['states']} 个状态。同档跨轮比较 {rpt['comparisons']} 对，"
          f"同轮跨档比较 {2*rpt['comparisons']} 对。", 10.4, MUTED)
    label(ax, 0, 6.80+gap, "一轮包含同一状态下的低、中、高三条分支。重复轮次共享同一输入，不能当作新的独立题目。", 10.4, MUTED)
    return fig


def comparison(folder):
    data = read(folder/"final_info.json")
    results = data["metrics"]
    val = data["validation"]
    fig, ax = canvas(7.35)
    title(ax, 2, "新旧策略在独立验证题上的单步表现",
          f"共 {val['tasks']} 道题、{val['states']} 个不同状态、{val['triples']} 轮实测。"
          "同一状态先对重复轮次取均值，每道题再等权计入。")
    price = max(r["macro"]["cost"] for r in results.values())
    for x,s in [(0,"选档方式"),(23,"解题成功率"),(51,"平均后续费用（美元）"),(89,"选档次数  低 / 中 / 高")]:
        label(ax, x, 1.78, s, 10.4, MUTED, "center" if x==89 else "left", True)
    for i,(key,name) in enumerate(MODELS.items()):
        y = 2.2 + .545*i
        if key.startswith("expanded"):
            area(ax, 0, y-.245, 100, .49, FILL)
        c = TEAL if key.startswith("expanded") else BLUE if key == "medium" else MUTED
        r = results[key]
        label(ax, .7, y, name, 10.5, c, bold=(c!=MUTED))
        q, cost = r["macro"]["solved"], r["macro"]["cost"]
        for x,frac,fmt in ((23,q,f"{q:.2%}"),(51,cost/price,f"{cost:.6f}")):
            area(ax, x, y-.064, 13, .128, PALE)
            area(ax, x, y-.064, 13*frac, .128, c)
            label(ax, x+23, y, fmt, 10.8, c, "right", True)
        label(ax, 89, y, "  /  ".join(str(r["decisions"].get(e,0)) for e in EFFORTS), 10.8, INK, "center")
    area(ax, 0, 5.87, 100, .015, PALE)
    label(ax, 0, 6.18, "每条分支只改变下一步的档位，后续一律用中档。费用从该步开始，包含后续调用，按项目费率和实际用量估算。", 10.1, MUTED)
    label(ax, 0, 6.57, "成功率预测直接估计各档的通过概率。差值预测估计低档或高档相对中档的变化。选档次数按去重后的状态计。", 10.1, MUTED)
    label(ax, 0, 6.96, "验证题不参与训练和调参。这里衡量单步选档效果，不能直接推算全程动态切换的节省比例。", 10.1, MUTED)
    return fig


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--folder",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--font")
    args = p.parse_args()
    setup(args.font)
    args.output.mkdir(parents=True,exist_ok=True)
    tex = []
    for i,(plot,caption) in enumerate(((population,"合并原始与新增数据后的组成及新增状态的重复采样稳定性。"),
                                      (comparison,"在独立验证题上实测新旧路由模型的单步选择效果。")),1):
        fig = plot(args.folder)
        for ext,dpi in ((".png",300),(".pdf",300),("_preview.png",105)):
            fig.savefig(args.output/f"Figure_{i}{ext}",dpi=dpi)
        plt.close(fig)
        tex.append(r"\begin{figure}[htbp]"+"\n"+r"\centering"+"\n"
                   +r"\includegraphics[width=\linewidth]{figures/Figure_"+str(i)+".pdf}\n"
                   +r"\caption{"+caption+"}\n"+r"\label{fig:expanded-effort-"+str(i)+"}\n"+r"\end{figure}"+"\n")
    (args.output/"figures.tex").write_text("\n".join(tex),encoding="utf-8")


if __name__ == "__main__":
    main()
