"""Reported cache reads versus the immediately preceding main request.

The gap is a difference between two observed counts, not a measurement of
physical prefix equality or the causal cost of an effort switch.
"""
from collections import Counter,defaultdict
from audit_tests import check
from .plan import LEVELS

DIRECTIONS=("up","down","stay")
LABELS={"up":"升档","down":"降档","stay":"保持"}


def classify(prev,cur):
    ctx=f'{cur["arm"]} #{cur["index"]} {cur["request_id"]}'
    if cur["kind"]=="opening":
        check(prev is None,ctx+" repeated opening")
        return "opening"
    check(prev and prev["session"]==cur["session"] and cur["previous"]==prev["effort"] and
          not prev["unpriced"],ctx+" invalid cache predecessor")
    if cur["kind"]=="retry":return "retry"
    check(cur["kind"]=="tools" and prev["status"]=="action",ctx+" no tool predecessor")
    if cur["unpriced"]:return "unpriced"
    if cur["expired_idle_s"] is not None:return "expired"
    if prev["finish"] in ("length","content_filter"):return "incomplete"
    check(cur["committed"]==prev["effort"] and
          cur["updates"]==prev["updates"]+cur["change"],ctx+" configuration chain")
    diff=LEVELS.index(cur["effort"])-LEVELS.index(prev["effort"])
    check(bool(diff)==bool(cur["change"]),ctx+" switch vs previous")
    return "up" if diff>0 else "down" if diff<0 else "stay"


def annotate(steps):
    """Set three derived columns and build profiles, keeping unknown charges separate."""
    previous={}
    buckets=defaultdict(Counter)
    gaps=defaultdict(Counter)
    counts=Counter()
    paired=defaultdict(list)
    zeros=set()
    for cur in steps:
        key=(cur["arm"],cur["index"])
        before=previous.get(key)
        name=classify(before,cur)
        previous[key]=cur
        cur.update(cache_turn=name,previous_prompt=None,cache_gap=None)
        counts[name]+=1
        if name not in DIRECTIONS:continue
        gap=before["prompt"]-cur["hit"]
        cur.update(previous_prompt=before["prompt"],cache_gap=gap)
        if before["hit"]+before["write"]>0:
            paired[key].append((name,gap,cur["hit"],cur["prompt"]))
        if name=="stay" and not cur["hit"]:
            zeros.add((cur["index"],cur.get("step"),before["prompt"]))
        for k in (("all",name),(cur["arm"],name)):
            gaps[k][gap]+=1
            buckets[k].update(n=1,hit=cur["hit"],prompt=cur["prompt"],previous_prompt=before["prompt"],
                writes=cur["write"],positive=int(cur["hit"]>0),previous_no_cache=int(not (before["hit"]+before["write"])),
                no_read_after_uncached=int(not (before["hit"]+before["write"]) and cur["hit"]==0))
    rows=[]
    for (arm,turn),c in sorted(buckets.items()):
        hist=gaps[arm,turn]
        check(sum(hist.values())==c["n"] and sum(k*v for k,v in hist.items())==c["previous_prompt"]-c["hit"],
              f"cache register {arm} {turn}")
        rows.append(dict(arm=arm,turn=turn,**c,zero=c["n"]-c["positive"],
                         hit_pct=round(100*c["hit"]/c["prompt"],4),gap_min=min(hist),gap_max=max(hist),
                         gap_counts="|".join(f"{k}={v}" for k,v in sorted(hist.items()))))
    overall=[v for v in rows if v["arm"]=="all"]
    mixed=[]
    for (arm,i),items in sorted(paired.items()):
        stay=[item for item in items if item[0]=="stay"]
        switch=[item for item in items if item[0]!="stay"]
        if not stay or not switch:continue
        record=dict(arm=arm,index=i)
        for label,group in (("switch",switch),("stay",stay)):
            _,values,reads,prompts=zip(*group,strict=True)
            record.update({label+"_n":len(group),label+"_min":min(values),label+"_max":max(values),
                           label+"_gap":sum(values),label+"_hit":sum(reads),label+"_prompt":sum(prompts)})
        mixed.append(record)
    return rows,dict(counts=dict(counts),directions=overall,within=mixed,zero_stay=sorted(zeros))


def describe(stats):
    data=stats["directions"]
    counts=Counter(stats["counts"])
    switches=[x for x in data if x["turn"]!="stay"]
    n=sum(x["n"] for x in switches)
    if not n:return "尚无可比较的换档回执。"
    low,high=min(x["gap_min"] for x in switches),max(x["gap_max"] for x in switches)
    positive=sum(x["positive"] for x in switches)
    if high==low:
        comparison=f'每次的差值都为 {low} 个 Token。'
    else:
        comparison=f'差值从 {low} 到 {high} 个 Token。'
    keep=next((x for x in data if x["turn"]=="stay"),None)
    if keep and low==high:
        same=dict(s.split("=") for s in keep["gap_counts"].split("|")).get(str(low),"0")
        comparison+=f'保持档位时，{same} / {keep["n"]} 次也有相同差值。'
        if keep["zero"] and keep["no_read_after_uncached"]==keep["zero"]:
            comparison+=f'保持档位的 {keep["zero"]} 次零命中，前一请求均未报告缓存读写。'
    if keep and len(stats["zero_stay"])==1 and keep["zero"]:
        i,step,p=stats["zero_stay"][0]
        comparison+=f'这些零命中都出现在第 {i+1} 题第 {step} 步，上次输入为 {p:,} Token。'
    paired=stats["within"]
    if paired:
        def detail(k):
            n=sum(r[k+"_n"] for r in paired)
            lo=min(r[k+"_min"] for r in paired)
            hi=max(r[k+"_max"] for r in paired)
            return f"{n:,} 次，差值"+(f"均为 {lo}" if lo==hi else f"为 {lo} 到 {hi}")
        comparison+=(f'只看前次有缓存读写且既有保持又有换档的 {len(paired)} 条同组同题轨迹，'
                     f'换档 {detail("switch")}，保持 {detail("stay")}。')
    return (f'新组有 {n} 次可比较的工具轮换档，其中 {positive} 次有缓存读取。'
            '差值用上一主请求的输入量减去本次缓存读取量。'+comparison+
            f'另列 {counts["expired"]} 次会话过期、{counts["incomplete"]} 次上一步未完成和 '
            f'{counts["unpriced"]} 次无用量回执。排除开局、格式重试和独立分类。'
            '这些数字反映计费回执，不能确定物理缓存内容，也不能把差值直接计为换档损失。')
