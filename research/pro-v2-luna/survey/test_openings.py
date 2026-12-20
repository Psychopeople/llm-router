"""Regression checks for the actual, already-rendered 17-arm P2 messages."""
from collections import Counter
import unittest

from . import openings as o


def trace():
    cfg=dict(agent_type="minisweagent.agents.default.DefaultAgent",
             environment_type="minisweagent.environments.docker.DockerEnvironment",
             agent=dict(system_template="P2",instance_template="P2-user",step_limit=0,cost_limit=3.0,
                        wall_time_limit_seconds=2940,max_consecutive_format_errors=3,output_path="a"),
             model=dict(model_kwargs=dict(api_key="PRIVATE",drop_params=True,num_retries=0,
                                          max_completion_tokens=16384,timeout=2),
                        set_cache_control=False,observation_template="tool",format_error_template="retry"),
             environment=dict(cwd="/app",image="image",run_args=["--cpus=1","--memory=4g"],
                              timeout=3,container_timeout=100,interpreter=["bash"],executable="docker"))
    return dict(config=cfg,mini_version="2.4.6")


def setup():
    arms=o.PRIOR+("task","alias")
    ids=(1,2,3,4,27)
    data=[]
    for i in ids:
        for a in arms:
            k=int((a,i) in (("medium",1),("session",2),("high",3)))
            identity=a+str(i)
            data.append(dict(arm=a,index=i,system_sha256=o.SYSTEM,settings_sha256=o.SETTINGS,
                             kernel=o.KERNELS[k].split()[1],opening_sha256=f"{i}-{k}",
                             normalized_sha256=str(i),image_sha256="image"+str(i),session="s"+identity,
                             first_id=identity,trace_sha256="trace"+identity))
    expected={(r["arm"],r["index"]):dict(first_id=r["first_id"]) for r in data}
    pins={i:"image"+str(i) for i in ids}
    traces={r["session"]:r["trace_sha256"] for r in data}
    groups={a:{i:Counter(solved=1,nano=100,prompt=1,output=2,reasoning=1,hit=1,calls=1) for i in ids} for a in arms}
    return data,(expected,pins,traces,arms),groups


class OpeningTests(unittest.TestCase):
    def test_only_uname_outside_issue_is_replaceable(self):
        task="<pr_description>Linux support</pr_description>\n"
        def match(kernel,body=task):
            return o.kernel_line(body+kernel+"\nEnd.")
        a,b=map(match,o.KERNELS)
        self.assertNotEqual(a[0],b[0])
        self.assertEqual(a[1],b[1])
        self.assertNotEqual(a[1],match(o.KERNELS[1],task+"guidance\n")[1])
        for line in ("Linux changed",o.KERNELS[0]+"\n"+o.KERNELS[0],"\n".join(o.KERNELS)):
            with self.assertRaises(ValueError):match(line)
        with self.assertRaisesRegex(ValueError,"inside issue"):
            o.kernel_line("<pr_description>\n"+o.KERNELS[0]+"\n</pr_description>")

    def test_settings_ignore_secrets_and_paths_only_in_selected_fields(self):
        info=trace()
        cfg=info["config"]
        kw=cfg["model"]["model_kwargs"]
        stamp=o.settings(info,"alias","image")
        kw["api_key"]="other"
        cfg["agent"]["output_path"]="b"
        self.assertEqual(stamp,o.settings(info,"alias","image"))
        kw["reasoning_effort"]="high"
        with self.assertRaisesRegex(ValueError,"inherited"):
            o.settings(info,"alias","image")
        self.assertEqual(stamp,o.settings(info,"high","image"))
        cfg["model"]["observation_template"]="overridden"
        self.assertNotEqual(stamp,o.settings(info,"high","image"))
        kw["max_completion_tokens"]=4096
        with self.assertRaisesRegex(ValueError,"limits"):
            o.settings(info,"high","image")

    def test_cross_arm_fingerprints_reject_prompt_request_and_trace_drift(self):
        rows,args,_=setup()
        self.assertEqual(o.check_rows(rows,*args),sorted(rows,key=lambda r:(args[-1].index(r["arm"]),r["index"])))
        for change in (dict(session=rows[0]["session"]),dict(normalized_sha256="new"),
                       dict(first_id="unknown"),dict(trace_sha256="new"),dict(image_sha256="new"),
                       dict(settings_sha256="new"),dict(system_sha256="new"),dict(kernel="unknown"),
                       dict(opening_sha256="new"),dict(kernel=o.KERNELS[1].split()[1],opening_sha256="27-1")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                o.check_rows(rows[:-1]+[dict(rows[-1],**change)],*args)
        with self.assertRaisesRegex(ValueError,"incomplete"):
            o.check_rows(rows[:-1],*args)

    def test_matched_subsets_exclude_same_cases_before_summing(self):
        rows,args,g=setup()
        g["task"][27]["nano"]=100000
        g["task"][27]["unpriced"]=1
        g["task"][3]["nano"]=10
        g["task"][3]["solved"]=0
        g["session"][4]["solved"]=0
        coverage,records=o.cohorts(rows,g,("task","alias"))
        self.assertEqual({k:v["indices"] for k,v in coverage.items()},
                         dict(medium=[2,3,4],session=[1,3,4],primary=[3,4],all=[4]))
        p=next(v for v in records if v["arm"]=="task" and v["scope"]=="primary")
        self.assertEqual((p["n"],p["nano"],p["solved"],p["medium_saved_pct"]),(2,110,1,45))
        self.assertEqual((p["medium_wins"],p["medium_losses"],p["session_wins"],p["session_losses"]),(0,1,1,1))
        g["task"][4]["unpriced"]=1
        with self.assertRaisesRegex(ValueError,"unpriced"):o.cohorts(rows,g,("task","alias"))

class MatchedOutcomeTest(unittest.TestCase):
    def test_tied_subset_does_not_imply_equal_tasks(self):
        from .report import adaptive_subsets
        pairs=[dict(index=i,arm=a,official_solved=b) for a,v in (("session",[1,0,1]),("adaptive",[0,1,0]))
               for i,b in enumerate(v)]
        d=dict(openings={"all":{"indices":[0,1]},"primary":{"indices":[0,1,2]}},
               matched=[dict(scope=scope,arm=arm,solved=solved,nano=nano,session_saved_pct=10,
                             session_wins=1,session_losses=1)
                        for scope in ("all","primary")
                        for arm,solved,nano in (("adaptive",1,900),("session",1+int(scope=="primary"),1000))])
        text=adaptive_subsets(d,pairs)
        for val in ("10.00%","历史自适应独解第 2 题","Session Policy 独解第 1 题","第 3 题"):self.assertIn(val,text)
        pairs[-1]["official_solved"]=None
        with self.assertRaisesRegex(ValueError,"ungraded"):adaptive_subsets(d,pairs)
        pairs[-1]["official_solved"]=0
        d["matched"][0]["session_wins"]=0
        with self.assertRaisesRegex(ValueError,"matched wins"):adaptive_subsets(d,pairs)
