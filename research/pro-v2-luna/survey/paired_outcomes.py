"""After grading only. Identify the exact benchmark items behind equal totals."""
from collections import defaultdict


def summarize(rows,order):
    matrix=defaultdict(dict)
    for r in rows:
        batch=matrix[r["index"]]
        if r["arm"] in batch or r["arm"] not in order:
            raise ValueError("duplicate or unknown group")
        if (r["official_solved"] is None)!=(r["verification"]=="verifier_timeout") or (
                r["solved"] not in (0,1) or r["solved"]!=(r["official_solved"] or 0)):
            raise ValueError("inconsistent recorded outcome")
        batch[r["arm"]]=r
    if not matrix or set(matrix)!=set(range(len(matrix))):
        raise ValueError("missing task")
    entries=[]
    for i,batch in sorted(matrix.items()):
        if batch.keys()!=set(order) or len({v["task"] for v in batch.values()})!=1:
            raise ValueError("different or incomplete task set")
        passed=[a for a in order if batch[a]["official_solved"]==1]
        missed=[a for a in order if batch[a]["official_solved"]==0]
        absent=[a for a in order if batch[a]["official_solved"] is None]
        entries.append(dict(index=i,task=batch["medium"]["task"],medium=batch["medium"]["official_solved"],
                   session=batch["session"]["official_solved"],confirmed=len(passed),graded=len(order)-len(absent),
                   passed="|".join(passed),missed="|".join(missed),ungraded="|".join(absent)))
    medium={r["index"] for r in entries if r["medium"]==1}
    # Even when a timeout cannot change the observed score, it is not proof that
    # two methods make exactly the same mistakes.
    identical=[a for a in order if a!="medium" and
               all(g[a]["official_solved"] is not None and g["medium"]["official_solved"] is not None
                   for g in matrix.values()) and
               {i for i,g in matrix.items() if g[a]["official_solved"]==1}==medium]
    uncovered=[dict(index=r["index"],passed=r["passed"].split("|") if r["passed"] else [],
                    ungraded=r["ungraded"].split("|") if r["ungraded"] else [])
               for r in entries if r["medium"]==0]
    return entries,dict(tasks=len(entries),groups=len(order),identical=identical,uncovered=uncovered,
                        all_solved=sum(v["confirmed"]==len(order) for v in entries),
                        any_solved=sum(v["confirmed"]>0 for v in entries))


def describe(stats,names):
    if not stats:return ""
    text=(f'{stats["groups"]} 组中有 {stats["all_solved"]} 题每组都通过，'
          f'有 {stats["any_solved"]} 题至少一组通过。')
    if stats["identical"]:
        text+="、".join(names[a] for a in stats["identical"])+"和固定 Medium 通过的题目完全相同。"
    if stats["uncovered"]:
        text+="固定 Medium 漏掉的题中，"
        cases=[]
        for rec in stats["uncovered"]:
            case=f'第 {rec["index"]+1} 题'
            case+=("由"+"、".join(names[a] for a in rec["passed"])+"通过" if rec["passed"] else "没有通过记录")
            if rec["ungraded"]:case+="（"+"、".join(names[a] for a in rec["ungraded"])+"判分超时）"
            cases.append(case)
        text+="，".join(cases)+"。"
    return text+"这是事后逐题核对，各组独立采样，不能据此预测下一轮选哪一档。"
