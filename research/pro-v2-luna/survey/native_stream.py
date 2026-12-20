"""Optional process reuse for survey05n's line-framed upstream executables.

Opt in from an isolated, serial routing worker. No routing policy, cache of
answers, automatic retry or network calls live here. A broken frame or timed
out exchange ends this transport, including a pending classification dialogue.
Never install into an active server or share this context between threads.
"""
from concurrent.futures import ThreadPoolExecutor, TimeoutError as CallTimeout
from contextlib import contextmanager,ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import threading
from unittest.mock import patch

MAX_FRAME=32*1024*1024
NODE="8142d37c6f2f372ef040419e7a111a6baf17df89f8078d02447d6c639ae20c1d"
_ACTIVE=threading.Lock()


def require(value,why):
    if not value:raise ValueError("native stream: "+why)


class Pipe:
    """One process, one writer, bounded request/response pairs, no retries."""
    def __init__(self,args):
        self.cw=Path(args[0]).stem=="cw-native"
        self.io=ThreadPoolExecutor(max_workers=1,thread_name_prefix="native-stdio")
        self.p=subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        self.closed=False
        self.owner=threading.get_ident()

    def exchange(self,frame):
        self.p.stdin.write(frame+b"\n")
        self.p.stdin.flush()
        line=self.p.stdout.readline(MAX_FRAME+1)
        require(0<len(line)<=MAX_FRAME and line.endswith(b"\n"),"missing, partial or oversized response")
        # Do not log a malformed upstream payload that could contain user text.
        try:doc=json.loads(line)
        except ValueError:raise ValueError("invalid JSON reply") from None
        # A rejected recommendation is a complete, valid protocol response.
        # Let cw._call raise the normal domain error caught by routing.catalog.
        if (self.cw and doc=={"error":"Unknown inventory selection"} and
                json.loads(frame).get("op")=="parse"):
            return line
        require(isinstance(doc,dict) and "error" not in doc,"unexpected error response")
        return line

    def ask(self,frame,timeout):
        require(self.owner==threading.get_ident() and not self.closed,"wrong worker or closed")
        try:
            require(isinstance(frame,bytes) and 0<len(frame)<MAX_FRAME and b"\n" not in frame
                    and b"\r" not in frame and timeout>0,"invalid request frame")
            return self.io.submit(self.exchange,frame).result(timeout=timeout)
        except CallTimeout as exc:
            self.close(abort=True)
            raise TimeoutError("upstream stdio timed out, no resend") from exc
        except BaseException:
            self.close(abort=True)
            raise

    def close(self,abort=False):
        if self.closed:return
        self.closed=True
        if abort and self.p.poll() is None:self.p.kill()
        if abort:self.p.wait()
        self.io.shutdown(wait=True,cancel_futures=True)
        try:
            try:self.p.stdin.close()
            except BrokenPipeError:pass
            try:self.p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait()
        finally:
            self.p.stdout.close()


class Transport:
    def __init__(self):
        self.pipes={}
        self.owner=threading.get_ident()
        self.failed=False
        self.frames=0

    def close(self,abort=False):
        self.failed=True
        for p in self.pipes.values():p.close(abort)

    def request(self,args,frames,timeout):
        require(not self.failed and self.owner==threading.get_ident(),"inactive worker")
        try:
            key=tuple(str(v) for v in args)
            if key not in self.pipes:self.pipes[key]=Pipe(key)
            for frame in frames:
                self.frames+=1
                yield self.pipes[key].ask(frame,timeout)
        except BaseException:
            self.close(True)
            raise

    def run(self,args,*,input,timeout,capture_output,check=False):
        """Same narrow signature used by the three existing noninteractive wrappers."""
        require(capture_output and isinstance(check,bool) and input,"unsupported CLI")
        try:raw=b"".join(self.request(args,input.splitlines(),timeout))
        except ValueError as exc:
            raise RuntimeError("native request framing failed: "+str(exc)) from exc
        return subprocess.CompletedProcess(args,0,stdout=raw,stderr=b"")

    def libsy(self,adapter,messages,mode,answer=None):
        require(mode in ("stage","classifier"),"unknown libsy mode")
        args=[adapter.BIN/"stage05",mode]
        def send(obj):
            data=json.dumps(obj,separators=(",",":"),allow_nan=False).encode()
            line,=self.request(args,[data],30)
            return json.loads(line)
        try:
            item=send(adapter.visible(messages))
            if mode=="classifier":
                reply=answer(item)
                target=reply["answers"]["route"]["choice"]
                item=send(dict(target=target))
                require(item["effort"]==target,"classifier target mismatch")
                item.update(judge=reply,target=target)
            return item
        except BaseException:
            # A classifier waiting for the second frame cannot be reused.
            self.close(True)
            raise


def begin_episode(module):
    """Reset the exact Python memoization scopes used by the per-task worker."""
    module.upstream.project.cache_clear()
    module.cw._questions.cache_clear()


def verify(base,pins,names):
    for name in names:
        require(sha256((base/name).read_bytes()).hexdigest()==pins[name],"deployment "+name)


@contextmanager
def installed(module,pins,*,history=False):
    """Bind only the adapter modules' stdio objects in this single-purpose process.

    For an execution worker module is routing. For the controller it is
    gh_native. The frozen upstream files and subprocess module are never edited.
    """
    require(_ACTIVE.acquire(blocking=False),"nested or concurrent binding")
    io=Transport()
    try:
        with ExitStack() as stack:
            if history:
                root=module.root()
                verify(root,dict(pins,node=NODE),("node","gh_driver.cjs","gh_native.py"))
                require(not os.environ.get("GH_NODE") or Path(os.environ["GH_NODE"]).resolve()==root/"node",
                        "unexpected Node executable")
                module.verify(root,module.JS)
                stack.enter_context(patch.object(module,"subprocess",io))
            else:
                adapter=module.upstream
                base=Path(module.HERE)
                verify(base,pins,("cw-native","stage05","mom-native","gh-table","native_adapters.py",
                                  "routing.py","cw.py","gh_native.py"))
                require(adapter.BIN==base and module.cw.binary()==base/"cw-native" and
                        module.gh_routes.root()==base,"unexpected native path")
                begin_episode(module)
                stack.callback(begin_episode,module)
                stack.enter_context(patch.object(module.cw,"subprocess",io))
                stack.enter_context(patch.object(module.gh_routes,"subprocess",io))
                stack.enter_context(patch.object(adapter,"sp",io))
                stack.enter_context(patch.object(adapter,"libsy",lambda *a,**k:io.libsy(adapter,*a,**k)))
            yield io
    finally:
        try:io.close()
        finally:_ACTIVE.release()
