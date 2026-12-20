"""Opt-in client for an original Open-Jev System One service on loopback.

No built-in fallback, response synthesis, cloud credential or solver hooks.
Use an SSH loopback port forward when Open-Jev runs on another worker.
"""
from http.client import HTTPConnection
import json
import math

LEVELS=("low","medium","high")


def check(ok,message):
    if not ok:
        raise ValueError("Open-Jev System One: "+message)


def choices(questions):
    check(isinstance(questions,dict) and questions and
          all(isinstance(k,str) and isinstance(q,dict) and q.get("type")=="choice" and
              isinstance(q.get("criteria"),dict) and 1<=len(q["criteria"])<=255 and
              all(isinstance(key,str) for key in q["criteria"]) for k,q in questions.items()),
          "expected choice questions")


def receipt(output,questions):
    """Reject partial or malformed responses before the research mapping."""
    choices(questions)
    check(isinstance(output,dict) and isinstance(output.get("model"),str) and
          0<len(output["model"].strip()) and len(output["model"].encode())<=256,"model")
    usage=output.get("usage")
    check(isinstance(usage,dict) and all(type(usage.get(k)) is int and 0<=usage[k]<2**32
          for k in ("input_tokens","output_tokens")) and
          "inputTokens" not in usage and "outputTokens" not in usage,"usage")
    answers=output.get("answers")
    check(questions and isinstance(answers,dict) and answers.keys()==questions.keys(),"incomplete answers")
    def unit(n):
        return type(n) in (int,float) and math.isfinite(n) and 0<=n<=1
    for key,a in answers.items():
        q=questions[key]
        check(isinstance(a,dict) and q["type"]==a.get("type")=="choice" and
              isinstance(a.get("probabilities"),dict),"choice type")
        probs=a["probabilities"]
        check(probs.keys()==q["criteria"].keys() and isinstance(a.get("choice"),str) and a["choice"] in probs and
              all(unit(x) for x in probs.values()) and abs(sum(probs.values())-1)<1e-5 and
              probs[a["choice"]]==max(probs.values()) and unit(a.get("confidence")),"invalid choice")
    return output


class SystemOne:
    """One synchronous choice request. Routing state and identifiers stay outside the solver."""
    def __init__(self,port,model="open-jev",timeout=180):
        check(type(port) is int and 0<port<=65535,"loopback port")
        check(isinstance(model,str) and model.strip() and len(model.encode())<=256,"model name")
        check(type(timeout) in (int,float) and math.isfinite(timeout) and timeout>0,"timeout")
        check(timeout>=0.001,"sub-millisecond timeout")
        self.port=port
        self.model=model
        self.timeout=timeout

    def decide(self,state,questions):
        choices(questions)
        check(isinstance(state,(str,dict,list)),"state")
        body=json.dumps(dict(state=state,questions=questions,model=self.model),
                        ensure_ascii=False,separators=(",",":"),allow_nan=False).encode()
        check(len(body)<=4*1024*1024,"request too large")
        http=HTTPConnection("127.0.0.1",self.port,timeout=self.timeout)
        try:
            http.request("POST","/v1/systemone",body,{"Content-Type":"application/json"})
            response=http.getresponse()
            check(response.status==200,"status "+str(response.status))
            data=response.read(1024*1024+1)
            check(len(data)<=1024*1024,"response too large")
            return receipt(json.loads(data),questions)
        finally:
            http.close()

    def switchyard(self,request):
        """Use as a libsy classifier callback when the native message window fits."""
        return self.decide(request["input"],request["questions"])

    def codewhale(self,cw,summary,saving=False):
        """The summary and ternary effort projection belong to the frozen experiment."""
        check(type(saving) is bool,"saving flag")
        return self._codewhale_state(cw,cw.state(summary),saving)

    def codewhale_user(self,cw,latest_request,*,recent_context="",saving=False):
        """Original Rust request fields, even for multiline text prefixed by 'Coding task:'."""
        check(type(saving) is bool,"saving flag")
        check(isinstance(latest_request,str) and latest_request.strip() and
              isinstance(recent_context,str),"CodeWhale user and context")
        state=cw._call("request",latest_request=latest_request,recent_context=recent_context)["state"]
        return self._codewhale_state(cw,state,saving)

    def _codewhale_state(self,cw,state,saving):
        response=self.decide(state,cw.questions())
        output=cw._call("select",saving=saving,response=response)
        tier=output["tier"] or ("fast" if saving else "strong")
        thinking=output["decision"].get("thinking",output["default_thinking"])
        return cw.JOINT[tier][thinking],response

    def litellm(self):
        return LiteTier(self)


class LiteTier:
    """Async original LiteLLM classifier/HTTP client. Enter only in an isolated worker."""
    def __init__(self,endpoint):
        self.endpoint=endpoint
        self.handler=None
        self.router=None
        self.client=None

    async def __aenter__(self):
        import httpx
        import litellm
        from litellm.llms.custom_httpx.http_handler import AsyncHTTPHandler
        from litellm.router_api import RoutingContext
        from litellm.router_strategy.complexity_router.complexity_router import ComplexityRouter
        from litellm.router_strategy.complexity_router.jev_classifier import HttpJevClassifierClient
        check(self.handler is None,"session already opened")
        service=self.endpoint
        self.handler=AsyncHTTPHandler(client=httpx.AsyncClient(trust_env=False,follow_redirects=False),
                                      follow_redirects=False)
        try:
            client=HttpJevClassifierClient(None,"http://127.0.0.1:"+str(service.port),self.handler)
            tiers=dict(SIMPLE="luna-low",MEDIUM="luna-medium",COMPLEX="luna-high",REASONING="luna-high")
            cfg=dict(classifier_type="jev",tiers=tiers,jev_classifier_config={
                "model":service.model,"timeout_ms":int(service.timeout*1000)})
            context=RoutingContext(litellm.Router(model_list=[],num_retries=0))
            self.router=ComplexityRouter("complexity",context,cfg,jev_client=client,derive_savings_baseline=False)
            self.client=client
            return self
        except BaseException:
            await self.__aexit__(None,None,None)
            raise

    async def classify(self,text):
        check(self.router is not None,"closed classifier")
        outcome=await self.router.aclassify(text,request_kwargs={})
        check(outcome.cause=="jev_classifier" and outcome.jev_verdict is not None,"unexpected fallback")
        tier=outcome.tier
        alias=self.router.get_model_for_tier(tier)
        check(alias in {"luna-"+k for k in LEVELS},"unknown tier")
        return alias.removeprefix("luna-"),tier.value

    async def __aexit__(self,*args):
        self.client=None
        self.router=None
        if self.handler is not None:
            await self.handler.client.aclose()
            self.handler=None
