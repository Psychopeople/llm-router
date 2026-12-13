"""Offline integrity checks. No network and no inference."""
import json, unittest, tempfile, runpy
from pathlib import Path
from unittest.mock import patch

root=Path(__file__).resolve().parent
audit=runpy.run_path(str(root/"audit.py"))["audit"]


class Offline(unittest.TestCase):
    def test_split(self):
        cases=json.loads((root/"cases.json").read_bytes())
        train={r['issue'] for r in cases if r['split']=='profile'}
        test={r['issue'] for r in cases if r['split']=='test'}
        self.assertEqual((len(train),len(test),len(train&test)),(100,50,0))
        for n in (9,30):
            rows=json.loads((root.parent/f'fixed-effort-{n}/cases.json').read_bytes())
            self.assertTrue(test.isdisjoint(c["issue"] for c in rows))

    def test_audit(self):
        with tempfile.TemporaryDirectory() as tmp,patch.dict(audit.__globals__,root=Path(tmp)):
            p=Path(tmp)
            (p/'cases.json').write_text('[{"issue":"a","split":"profile"}]')
            folder=p/'local/records/a'
            folder.mkdir(parents=True)
            log=p/'local/usage.jsonl'
            log.touch()
            for i,arm in enumerate(['low','medium','high']):
                row=dict(task='a',arm=arm,session=arm,ids=[i],estimated_nano=600,
                         resolved=True,outcome='passed')
                with log.open('a') as stream:
                    print(json.dumps(dict(task='a',effort=arm,session=arm,request=i,
                               model='gpt-6-luna',usage=dict(prompt_tokens=1,completion_tokens=1))),file=stream)
                f=folder/(arm+'.json')
                f.write_text(json.dumps(row))
                self.assertEqual(audit()[0]['profile'],int(i==2))
            for change in [dict(estimated_nano=601),dict(ids=[0]),dict(session="other")]:
                f.write_text(json.dumps(dict(row,**change)))
                with self.assertRaises(AssertionError):audit()

if __name__=="__main__":unittest.main()
