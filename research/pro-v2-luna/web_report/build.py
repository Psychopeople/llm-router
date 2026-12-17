"""Build the offline report from checked-in artifacts. Python 3.10+ and lxml."""
import csv
import json
import re
from collections import Counter
from math import ceil
from pathlib import Path
from statistics import median

from lxml import html

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
ARMS = ("low", "ladder", "session", "none", "medium", "high")
DYNAMIC = ("ladder", "session")
FIELDS = "solved calls prompt output reasoning hit write nano".split()
BUDGETS = {"ladder": 162694645, "session": 174589165, "low": 153802835,
           "medium": 424505900, "high": 709937365, "none": 316763775}


def rows(path):
    with (ROOT / path).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def text(element):
    return " ".join(element.text_content().split())


def archive():
    """Only copy text and table cells. Preserve provenance, not old scripts or event handlers."""
    doc = html.fromstring((ROOT.parent / "routefm-150/experiments.html").read_text(encoding="utf-8"))
    items = []
    for category in doc.xpath('//div[@class="chapter"]'):
        title = text(category.find("h2")).split(" · ")[0]
        for article in category.getparent().xpath('./article[@id!="cases"]'):
            key = article.get("id")
            purpose, method = article.xpath("./p")[:2]
            conclusion = article.find("aside")
            assert text(purpose).startswith("目的") and text(method).startswith("做法")
            assert text(conclusion).startswith("结论")
            parts = []
            for node in article.xpath("./p | ./div/table | ./details/summary | ./details/p | ./details/div/table"):
                if node in (purpose, method):
                    continue
                if node.tag == "table":
                    table = [[text(x) for x in r.xpath("./td|./th")] for r in node.xpath(".//tr")]
                    assert len(table) > 1
                    parts.append(["table", table])
                else:
                    # The original page includes a separate live filter and linked appendix.
                    note = text(node).split("浅黄色表示三组判分有差异。")[0]
                    parts.append([node.tag, note])
            assert any(k == "table" for k, _ in parts)
            items.append(dict(topic=title, id=key, title=text(article.find("h3")),
                              scope=text(article.find("small")).split(" / ")[-1],
                              why=text(purpose)[2:].strip(), how=text(method)[2:].strip(),
                              result=text(conclusion)[2:].strip(), body=parts, source=text(article.find("footer"))))
    assert len(items) == len({r["id"] for r in items}) == 37
    return items


def collect():
    cases = json.loads((ROOT / "cases.json").read_text(encoding="utf-8"))
    assert len(cases) == 50 and len({c["id"] for c in cases}) == 50
    data = []
    for i, c in enumerate(cases):
        task = c["id"]
        name = re.sub(r"-[a-f0-9]{40}.*$", "", task.removeprefix("instance_")).replace("__", "/")
        data.append(dict(id=task, repo=name, i=i, arms={}, steps={a: [] for a in DYNAMIC}))
    pairs = rows("dynamic/pairs.csv")
    for row in pairs:
        c, a = data[int(row["index"])], row["arm"]
        assert c["id"] == row["task"] and a in ARMS and a not in c["arms"]
        entry = {k: int(row[k]) for k in FIELDS}
        assert entry["solved"] in (0, 1) and entry["nano"] >= 0
        assert entry["hit"] + entry["write"] <= entry["prompt"] and entry["reasoning"] <= entry["output"]
        c["arms"][a] = entry
    assert len(pairs) == 300
    replay = rows("vsr/replay.csv")
    assert len(replay) == len(set(x["index"] for x in replay)) == 50
    for r in replay:
        c = data[int(r["index"])]
        assert c["id"] == r["instance_id"]
        for a in ("none", "low", "medium", "high"):
            assert all(int(r[a + "_" + k]) == c["arms"][a][k] for k in FIELDS)
        assert (r["ladder"], r["session"], r["mom"]) == ("low", "low", "high")
    steps = rows("dynamic/steps.csv")
    assert len(steps) == len({r["request_id"] for r in steps}) == 999
    costs = Counter()
    stats = {}
    for a in DYNAMIC:
        batch = [s for s in steps if s["arm"] == a]
        lat = sorted(int(s["latency_us"]) for s in batch)
        stats[a] = dict(changed=len({r["index"] for r in batch if int(r["delta"])}),
                        up=sum(int(s["delta"]) > 0 for s in batch), down=sum(int(s["delta"]) < 0 for s in batch),
                        levels=Counter(s["effort"] for s in batch),
                        high=len({r["index"] for r in batch if r["effort"] == "high"}),
                        median=median(lat) / 1000, p95=lat[ceil(.95 * len(lat))-1] / 1000,
                        retry=sum(int(s["attempt"]) > 1 for s in batch),
                        tools=sum(int(s["calls"]) for s in batch))
    for r in steps:
        a, i = r["arm"], int(r["index"])
        seq = data[i]["steps"][a]
        seq.append([int(r["step"]), int(r["attempt"]), r["effort"], r["reason"], int(r["delta"]),
                    r["issues"], r["test_signals"], int(r["nano"]), r["finish"]])
        for k in ("prompt", "output", "reasoning", "hit", "write", "nano"):
            costs[i, a, k] += int(r[k])
    for c in data:
        for a in DYNAMIC:
            assert len(c["steps"][a]) == c["arms"][a]["calls"]
            for k in ("prompt", "output", "reasoning", "hit", "write", "nano"):
                assert c["arms"][a][k] == costs[c["i"], a, k]
    assert {a: sum(t["arms"][a]["nano"] for t in data) for a in ARMS} == BUDGETS
    assert [sum(t["arms"][a]["solved"] for t in data) for a in ARMS] == [40, 42, 45, 44, 47, 47]
    assert stats["session"]["up"] == 33 and stats["ladder"]["up"] == 7
    return dict(cases=data, stats=stats, history=archive())


def build():
    payload = json.dumps(collect(), ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
    page = (HERE / "page.html.in").read_text(encoding="utf-8")
    for marker, value in [("/* STYLE */", (HERE / "report.css").read_text(encoding="utf-8")),
                          ("/* APP */", (HERE / "report.js").read_text(encoding="utf-8")),
                          ("/* DATA */", payload)]:
        assert page.count(marker) == 1
        page = page.replace(marker, value)
    dest = ROOT / "experiments.html"
    dest.write_text(page, encoding="utf-8", newline="\n")
    print(f"{dest.name}  |  50 x 6 cases  |  999 billed requests  |  37 earlier studies")


if __name__ == "__main__":
    build()
