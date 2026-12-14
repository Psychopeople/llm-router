"""Report regressions and cross-study consistency. Uses only committed offline inputs."""
import csv
import json
import re
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
EV = json.loads((HERE / 'evidence.json').read_bytes())
PAGE = (HERE.parent / 'experiments.html').read_text(encoding='utf8')


class Report(unittest.TestCase):
    def test_links_and_research_groups(self):
        ids = re.findall(r'\bid="([^"]+)"', PAGE)
        self.assertEqual(len(ids), len(set(ids)))
        for ref in re.findall(r'href="([^"]+)"', PAGE):
            self.assertTrue(ref.startswith('#') and ref[1:] in ids, ref)
        self.assertFalse(re.search(r'<(?:link|script|img)\b[^>]+\bsrc=', PAGE))
        cards = re.findall(r'<article id="([^"]+)">', PAGE)
        self.assertEqual(len(cards),38)
        self.assertEqual({k for k in cards if re.fullmatch('e[0-9]+',k)}, {f'e{i}' for i in range(1,16)})
        groups = re.split(r'<div class="study" data-study="([^"]+)">',PAGE)
        actual = {}
        for name,html in zip(groups[1::2],groups[2::2]):
            actual.setdefault(name,[]).extend(re.findall(r'<article id="([^"]+)">',html))
        self.assertEqual(actual['feedback'],['jev-head','jev-phase','jev-live','jev-feedback'])
        self.assertEqual(actual['request'],['s1-frequency','s1-inputs','s1-check','s1-pilot','s1-repeat','s1-preedit'])
        self.assertEqual(actual['task'],['e9','e12','e13','e14','e15','cases'])
        self.assertEqual(actual['gateway'],['e8','e10','e11'])
        self.assertEqual(PAGE.count('class="chapter"'),10)
        self.assertEqual(PAGE.split('<article id="cases">')[1].split('<tbody>')[1].split('</tbody>')[0].count('<tr>'),50)

    def test_effort_reuse(self):
        panel=PAGE.split('<article id="fixed-thirty">')[1].split('</article>')[0]
        self.assertEqual([block.count('</tr>') for block in re.findall('<tbody>(.*?)</tbody>',panel,re.S)], [3,7,30])
        with (HERE.parent/'original/episodes.csv').open(encoding='utf-8-sig') as f:
            records=[r for r in csv.DictReader(f) if r['source'].startswith('fixed-effort-')]
        self.assertEqual(len(records),117)
        self.assertEqual({r['split'] for r in records},{'profile'})
        for a,n in [('low',13),('medium',18),('high',19)]:
            group=[r for r in records if r['source']=='fixed-effort-30' and r['arm']==a]
            self.assertEqual(sum(int(r['solved']) for r in group),n)
            self.assertIn(f'<td>{a.title()}</td><td>{n}/30</td>',panel)

    def test_independent_baselines(self):
        with (HERE.parent / 'original/episodes.csv').open(encoding='utf-8-sig') as f:
            archive = list(csv.DictReader(f))
        ids = {k: {r['task'] for r in archive if r['split']==k} for k in ('profile','test')}
        self.assertFalse(ids['profile'] & ids['test'])
        seen=set()
        for name, n, delta in [('pilot',9,'-16.69%'), ('repeat',17,'-7.56%')]:
            cohort = EV[name]
            tasks = cohort['tasks']
            self.assertEqual(len(tasks), n)
            self.assertFalse(seen.intersection(t['issue'] for t in tasks))
            seen.update(t['issue'] for t in tasks)
            self.assertEqual(sum(sum(a['mix']) for t in tasks for a in t['arms']),cohort['requests'])
            total = [sum(t['arms'][i]['nano'] for t in tasks) for i in range(3)]
            self.assertEqual(sum(total)+cohort['extra'],cohort['charge'])
            self.assertEqual(f'{total[1]/total[0]-1:+.2%}',delta)
            panel = PAGE.split('id="pairs-'+name+'">')[1].split('</details>')[0]
            labels, records = json.loads(panel.split('type="application/json">')[1].split('</script>')[0])
            self.assertEqual(labels[2], 'V4+' if name=='repeat' else 'V4')
            expected = [[t['issue'] in ids['test'], *[[a['passed'],a['nano']] for a in t['arms']]] for t in tasks]
            self.assertEqual(records,expected)
        self.assertEqual(len(seen),26)
        self.assertEqual(len(seen & ids['test']),5)
        self.assertEqual(len(seen & ids['profile']),14)
        self.assertEqual(set(json.loads(re.search(r'const sharedTasks=new Set\((.+)\);',PAGE).group(1))),
                         seen & ids['test'])
        self.assertEqual(EV['repeat']['omitted'],['sphinx-doc__sphinx-10673'])

    def test_feedback_and_decisions(self):
        j=EV['jev']
        self.assertEqual(j['first_nine']['mix'],[0,135,0])
        self.assertEqual(j['online']['staged']['mix'],[0,164,12])
        self.assertTrue(all(r['n']==12 for r in j['online'].values()))
        self.assertEqual(j['changed']['staged'],4)
        self.assertEqual(EV['router']['inputs']['v1'], EV['router']['frequency']['step'])
        self.assertTrue(all(sum(m[:3])==339 for m in EV['router']['inputs'].values()))
        self.assertEqual(EV['replay']['first_change'],[[9,5,3],[0,15,2]])


if __name__ == '__main__':
    unittest.main()
