from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from . import lite_precedence as p


def matrix():
    rows=[]
    for path,alias,caller in p.cases():
        body=dict(model="gpt-6-luna")
        if path==p.PATHS[0]:
            body.update(messages=[{"role":"user","content":"abc"}],reasoning_effort=caller or alias)
        else:
            body.update(input=["abc"],tools=["bash"],max_output_tokens=16384,reasoning=dict(effort=caller or alias))
        rows.append(dict(position=len(rows)+1,**p.inspect(path,body,alias,caller)))
    return rows


class EffortPrecedence(unittest.TestCase):
    def test_conflicting_overrides_and_reset(self):
        rows=matrix()
        p.verify(rows)
        self.assertEqual(sum(r["override"] for r in rows),12)
        self.assertEqual([r["actual"] for r in rows[:5]],["low","low","medium","high","low"])
        for index,key,value in [(4,"actual","high"),(0,"caller","medium"),(19,"other_fields_sha256","0"*64),
                                (1,"override",1),(5,"position",1),(15,"path",p.PATHS[0])]:
            broken=deepcopy(rows)
            broken[index][key]=value
            with self.assertRaises(ValueError):p.verify(broken)
        with self.assertRaises(ValueError):p.verify(rows[:-1])

    def test_both_protocols_cannot_be_mixed(self):
        body=dict(model="gpt-6-luna",input=["xyz"],max_output_tokens=16384,tools=["bash"],
                  reasoning={"effort":"high"})
        with self.assertRaises(ValueError):p.inspect(p.PATHS[1],body,"low",None)
        p.inspect(p.PATHS[1],body,"low","high")
        with self.assertRaises(ValueError):p.inspect(p.PATHS[1],dict(body,reasoning_effort="low"),"low","high")
        with self.assertRaises(ValueError):p.inspect(p.PATHS[0],body,"low","high")
        with self.assertRaises(ValueError):p.inspect(p.PATHS[1],dict(body,max_output_tokens=2),"low","high")

    def test_node_drift_and_missing_rows(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            rows=matrix()
            (root/"precedence-1.json").write_text(json.dumps(rows))
            self.assertEqual(len(p.load(root,[1,2],False)),30)
            with self.assertRaises(FileNotFoundError):p.load(root,[1,2],True)
            (root/"precedence-2.json").write_text(json.dumps(rows))
            self.assertEqual(len(p.load(root,[1,2],True)),60)
            for r in rows[:15]:
                r["other_fields_sha256"]="0"*64
            (root/"precedence-2.json").write_text(json.dumps(rows))
            with self.assertRaises(ValueError):p.load(root,[1,2],True)
