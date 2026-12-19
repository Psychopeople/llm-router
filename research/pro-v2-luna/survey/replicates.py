"""Distinguish observed single-effort paths and the repeated Session Policy.

Never select tasks on the basis of a pass. A constant-effort contrast is
reported only if the entire new arm had that same profile on every attempt.
"""
from collections import Counter
from audit_tests import check
from .plan import ARMS,LEVELS


def contrasts(groups):
    out=[]
    for a in ARMS:
        arms=groups[a]
        if not arms:continue
        used=[k for k in LEVELS if any(v[k] for v in arms.values())]
        check(all(sum(v[k] for k in LEVELS)==v["main_calls"]>0 for v in arms.values()),"invalid profile coverage")
        if a=="alias":b="session"
        elif len(used)==1:b=used[0]
        else:continue
        baseline=groups[b]
        check(all(i in baseline for i in arms),"missing matched baseline")
        count=Counter()
        for i,q in arms.items():
            c=baseline[i]
            check(q["nano"]==q["main_nano"]+q["router_nano"],"inconsistent subtotal")
            count.update(n=1,solved=q["solved"],baseline_solved=c["solved"],
                         wins=int(q["solved"]>c["solved"]),losses=int(q["solved"]<c["solved"]),
                         main_nano=q["main_nano"],router_nano=q["router_nano"],
                         total_nano=q["nano"],baseline_nano=c["nano"],unpriced=q["unpriced"],
                         main_calls=q["main_calls"],same_outcome=int(q["solved"]==c["solved"]))
        out.append(dict(arm=a,baseline=b,reason="same_selector" if b=="session" else "single_effort",
                        **dict(count),main_difference=count["main_nano"]-count["baseline_nano"],
                        total_difference=count["total_nano"]-count["baseline_nano"]))
    return out
