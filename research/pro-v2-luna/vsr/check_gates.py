"""Check the port against the two pinned Go predicates, independent of Python routing."""
from collections import Counter
import json
import re
import subprocess
import tempfile
from pathlib import Path

from collect import LOCAL
from rules import active


def extract(source, function):
    match = re.search(r"^func " + function + r"\(.*?^\}", source, re.MULTILINE | re.DOTALL)
    if not match:
        raise ValueError(function)
    return match.group().replace("classification.ConversationFacts", "ConversationFacts")


def run():
    pkg = LOCAL / "src/semantic-router/pkg"
    cls = (pkg / "classification/classifier_signal_conversation.go").read_text(encoding="utf8")
    proc = (pkg / "extproc/req_filter_classification.go").read_text(encoding="utf8")
    move = (pkg / "extproc/router_learning_retention_move.go").read_text(encoding="utf8")
    guard = re.search(r'if move\.direction != 0 && conversationFactsIndicateActiveToolLoop\(facts\)'
                      r' \{\s*return retentionMove\{\}, "active_tool_loop"\s*\}', move)
    if not guard:
        raise ValueError("Missing pinned retention guard")
    source = """
package main
import ("encoding/json"; "os")
type ConversationFacts struct {
    LastMessageRole string
    LastMessageToolResult, LastUserAfterToolResult, LastAssistantToolCall bool
}
""" + extract(cls, "activeToolLoopCount") + "\n" + extract(proc, "conversationFactsIndicateActiveToolLoop") + """
func main() {
    var rows []ConversationFacts
    if err := json.NewDecoder(os.Stdin).Decode(&rows); err != nil { panic(err) }
    out := json.NewEncoder(os.Stdout)
    for _, f := range rows {
        out.Encode([2]bool{conversationFactsIndicateActiveToolLoop(f),activeToolLoopCount(f)>0})
    }
}
"""
    episodes = json.loads((LOCAL / "boundaries.json").read_bytes())
    turns = [t for e in episodes for t in e["turns"]]
    facts = [dict(LastMessageRole=t["last"], LastMessageToolResult=t["last"] == "tool",
                  LastUserAfterToolResult=t["after_tool"]) for t in turns]
    with tempfile.TemporaryDirectory() as tmp:
        main = Path(tmp) / "main.go"
        main.write_text(source, encoding="utf8")
        result = subprocess.check_output(["go", "run", str(main)], input=json.dumps(facts).encode())
    outcomes = Counter()
    for t, line in zip(turns, result.splitlines(), strict=True):
        if json.loads(line) != [active(t), active(t)]:
            raise ValueError(t["id"])
        outcomes["loop" if active(t) else "open"] += 1
    print("Both Go predicates agree with the replay", outcomes)


if __name__ == "__main__":
    run()
