"""Measure synchronous router work without conflating CPU inference and queueing."""
from collections import Counter, defaultdict
from decimal import Decimal

ARMS = ("classifier", "dual", "saving", "complexity")


def micros(ms):
    v = Decimal(str(ms))*1000
    if not v.is_finite() or v<0 or v!=int(v):
        raise ValueError("invalid service time")
    return int(v)


def summarize(steps):
    per_group = defaultdict(Counter)
    phases = defaultdict(Counter)
    maxima = {}
    seen = set()
    for r in steps:
        a = r["arm"]
        if (a in ARMS and r["kind"]!="retry") != bool(r["judge_input"]):
            raise ValueError("decision without service record")
        if not r["judge_input"]:
            continue
        k = r["request_id"]
        if k in seen:
            raise ValueError("duplicate timing: "+k)
        seen.add(k)
        if r["kind"]=="opening" and not r["change"]:
            phase = "opening"
        elif r["kind"]=="tools":
            phase = "switch" if r["change"] else "hold"
        else:
            raise ValueError("unexpected timing phase")
        service, wait = micros(r["judge_compute_ms"]), micros(r["queue_ms"])
        residual = r["latency_us"]-service-wait
        if residual<0:
            raise ValueError("service exceeds worker duration: "+k)
        segment = dict(n=1, total_us=r["latency_us"], compute_us=service, queue_us=wait, other_us=residual)
        for group in (a,"all"):
            per_group[group].update(segment)
            per_group[group][phase] += 1
            if group not in maxima or maxima[group]["other_us"]<residual:
                maxima[group] = dict(arm=a, index=r["index"], step=r["step"], attempt=r["attempt"],
                                     request_id=k, **segment)
            phases[group,phase].update(segment)
    keys = [a for a in (*ARMS,"all") if a in per_group]
    details = {a: dict(per_group[a], peak=maxima[a],
                       tool_compute_us=per_group[a]["compute_us"]-phases[a,"opening"]["compute_us"],
                       **{p:per_group[a][p] for p in ("opening","hold","switch")}) for a in keys}
    table = [dict(arm=a, phase=phase, **phases[a,phase]) for a in keys
             for phase in ("opening","hold","switch") if phases[a,phase]["n"]]
    return table, details


def note(result):
    if not result:
        return ""
    all_calls = result["all"]
    p = all_calls["peak"]
    total = all_calls["total_us"]
    return (f'本地分类 {all_calls["n"]:,} 次。服务端计算占累计路由用时 {all_calls["compute_us"]/total:.1%}，'
            f'等待分类锁占 {all_calls["queue_us"]/total:.1%}。其余时间包含取证、适配、通信和中断。'
            f'最大一笔出现在 {p["arm"]} 组第 {p["index"]+1} 题第 {p["step"]} 步，扣除服务端计算和等待后仍有 '
            f'{p["other_us"]/1e6:.1f} 秒。各执行机并行，累计值不能当作实验持续时间。')
