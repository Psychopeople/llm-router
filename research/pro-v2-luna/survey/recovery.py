"""Check the recovered generation and charges without specifying any test verdict."""
from collections import Counter
from datetime import datetime
from .replay import digest
from audit_tests import check
from .restore_diff import FILES, INDEX, ARM

# Evidence pinned before those patches were graded. Never accept a replacement sample.
AFFECTED={
    "adaptive":("Submitted", 12,3908950,"0db8e95c4ad2a0d37ba2bbb1d0efe3346514755adaa6247411dc2e1ac373b5bf"),
    "stage":("Submitted",11,5015740,"51cb1787fd0d9d2805a478a1a56c3b15a5d65d2b496e3676a5b2d44adb99c52a"),
    "mom":("TimeExceeded",17,11102020,"c652f3c1baff7a7ceb1723e00efe01408ea63452e9b7b11f24301d524d0e2518"),
    ARM:("TimeExceeded",13,8521060,"486a9738b981c8b4ebb6d32c8161afe7c9d331dc82654754e1891ffbbc63155a"),
}
EXPORT={**FILES,"export-proof.json":"3a57d4ac1e1e9fdf19f48c4c5b43b85b93aed38cdc7de1e0a43bc1f742fcbbe3"}
TIMEOUT={f"review-{INDEX}/{arm}.timeout.log":"6a6ce6644d6079ab896188c932776b24f4069116ea76a7a2c5d49f41d60166d7"
         for arm in ("adaptive","stage")}


# This is an observed discontinuity, not permission to drop any configuration
# history after a long tool call. Bind the two raw gateway and wire records.
BOUNDARY="cbccb4b12ee0e6821455c569f3848e93384cecd24cf249757e509f17110f03ee"
TTL_SECONDS=1800


def expiration(arm,i,step,attempt,previous,q,w,committed,baseline,history):
    if (arm,i,step,attempt)!=(ARM,INDEX,13,1):
        return None
    ctx=f"{arm} #{i} {q['calibration_id']} 会话中断"
    check(previous and digest([previous,[q,w]])==BOUNDARY,ctx+" 回执或外发记录被修改")
    before=previous[0]
    elapsed=(datetime.fromisoformat(q["ts"])-datetime.fromisoformat(before["ts"])).total_seconds()
    # Both timestamps follow the API response. Subtract request duration
    # before comparing against the deployed SessionStore idle timeout.
    idle=elapsed-q["total_ms"]/1000
    check(idle>TTL_SECONDS and before["session_id"]==q["session_id"] and
          previous[1]["prompt_cache_key"]==w["prompt_cache_key"] and
          committed==baseline==before["profile"]==q["profile"]=="medium" and
          history==previous[1]["updates"]==[{"index":18,"effort":"high"},{"index":22,"effort":"medium"}] and
          q["prev_profile"] is None and not w["updates"] and not q["switch_triggered"] and
          q["cached_tokens"]==0 and q["cache_write_tokens"]==22305,ctx+" 时长、历史或用量")
    return round(idle,3)


def verify(arm,i,record):
    row=record["row"]
    ctx=f"{arm} #{i} 恢复证据"
    if (arm,i)!=(ARM,INDEX):
        check(not set(row).intersection({"export_recovery","seconds_source"}) and
              "export_hashes" not in record,ctx+" 意外的导出替换")
    else:
        check(record.get("export_hashes")==EXPORT and row.get("export_recovery")=="git_diff_8_12" and
              row.get("seconds_source")=="last_tool_minus_first_response_plus_first_elapsed" and
              row["seconds"]==3612.6 and row["patch_bytes"]==9551,ctx+" 原始输出、轨迹或耗时")
    if i==INDEX and arm in AFFECTED:
        check((row["status"],len(row["ids"]),row["estimated_nano"],row["sha256"])==AFFECTED[arm],
              ctx+" 状态、请求、费用或补丁不符")


def archive(data,evidence):
    for node,part in enumerate(data):
        check(part.get("archived_timeouts")== (TIMEOUT if node==4 else {}), f"节点 {node} 判分超时记录")
    ids={k:evidence[k][INDEX]["row"]["ids"] for k in AFFECTED}
    resends=Counter(e["id"] for e in data[0]["redeliveries"])
    known=Counter(ids["adaptive"][:1]*2+ids["adaptive"][:10]+ids["stage"][:1])
    check(Counter({i:resends[i] for seq in ids.values() for i in seq})==known,
          f"#{INDEX} 重传 ID 或次数不符")
