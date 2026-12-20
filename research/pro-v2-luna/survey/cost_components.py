"""Account for price differences using disjoint parts of the gateway invoice."""
from collections import Counter, defaultdict

FIELDS = ("ordinary", "cache_read", "cache_write", "other_output", "reasoning")
LABELS = ("普通输入", "缓存读", "缓存写", "其他输出", "推理输出")


def parts(row):
    """One unit is a billionth of a US dollar, including any paid classification."""
    prompt, hit, written, long, out, reasoning, total = (
        row[k] for k in ("prompt","hit","write","long","output","reasoning","nano"))
    if (any(type(v)!=int or v<0 for v in (prompt,hit,written,long,out,reasoning,total))
            or long>written or hit+written>prompt or reasoning>out):
        raise ValueError("invalid disjoint token counts")
    fees = dict(ordinary=100*(prompt-hit-written), cache_read=10*hit, cache_write=125*(written-long)+250*long,
                other_output=500*(out-reasoning), reasoning=500*reasoning)
    if sum(fees.values())!=total:
        raise ValueError("component amounts do not match the receipt")
    return fees


def split(pairs, summary):
    records = []
    by_arm = defaultdict(Counter)
    seen = set()
    for r in pairs:
        key = r["arm"], r["index"]
        if key in seen:
            raise ValueError("duplicate component record")
        seen.add(key)
        fees = parts(r)
        by_arm[key[0]].update(fees)
        records.append(dict(arm=key[0], index=key[1], cost_basis=r["cost_basis"],
                            **{k+"_nano":v for k,v in fees.items()}, known_nano=r["nano"]))
    amounts = {r["arm"]:parts(r) for r in summary}
    if amounts!={arm:dict(c) for arm,c in by_arm.items()}:
        raise ValueError("component totals disagree")
    return records, amounts


def gap(totals):
    if "mom" not in totals or "medium" not in totals:
        return ""
    diff = [totals["mom"][k]-totals["medium"][k] for k in FIELDS]
    total = sum(diff)
    if total<=0:
        return ""
    return (f'MoM 比固定 Medium 多花 ${total/1e9:.6f}。输入费用占差额的 {sum(diff[:3])/total:.1%}，'
            f'其中缓存读取费用增加 ${diff[1]/1e9:.6f}。推理 Token 占差额的 {diff[4]/total:.1%}，'
            f'其余输出占 {diff[3]/total:.1%}。两组生成了不同轨迹，费用差不能直接解释为换档导致的损失。')
