"""Loopback-only experimental transport. No upstream key on the workers."""
import getpass, http.server, json, threading, time, secrets, subprocess, random
from pathlib import Path
from urllib.error import HTTPError
import http.client, queue
from urllib.parse import urlsplit
from probe import MODEL, ARMS, URL
from hashlib import sha256

root = Path(__file__).resolve().parent
work = root/"local"
work.mkdir(exist_ok=True)
PORT = 28475
cases = json.loads((root/"cases.json").read_bytes())
sessions = {sha256(f"routefm150-v1/{a}/{c['issue']}".encode()).hexdigest()[:32]: (a,c['issue'])
            for c in cases for a in ARMS}
lock = threading.Lock()
slots = threading.BoundedSemaphore(5)
next_request = 0.0
endpoint = urlsplit(URL)
connections = queue.LifoQueue()


def request(key, data):
    try:
        conn = connections.get_nowait()
    except queue.Empty:
        conn = http.client.HTTPSConnection(endpoint.hostname, timeout=150)
    try:
        conn.request("POST", endpoint.path, json.dumps(data), {
            "Authorization": "Bearer "+key, "Content-Type": "application/json"})
        reply = conn.getresponse()
        content = reply.read()
        if reply.status != 200:
            raise HTTPError(URL,reply.status,reply.reason,reply.headers,None)
        result = json.loads(content)
    except Exception:
        conn.close()
        raise
    if not reply.will_close:
        connections.put(conn)
    return result


def pace():
    global next_request
    with lock:
        start = max(time.monotonic(), next_request)
        next_request = start + 2.6
    time.sleep(max(0,start-time.monotonic()))


def record(row):
    with lock, (work/"usage.jsonl").open("a") as f:
        print(json.dumps(row),file=f,flush=True)


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def do_POST(self):
        session = self.headers.get("X-Session-Id")
        if self.path != "/v1/chat/completions" or session not in sessions or not secrets.compare_digest(
                self.headers.get("Authorization",""),"Bearer "+secret):
            return self.send_error(403)
        arm, issue = sessions[session]
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if payload["model"] != arm or payload.get("stream"):
            return self.send_error(400)
        data = dict(model=MODEL,reasoning_effort=arm,max_completion_tokens=16384,
                    messages=payload["messages"],tools=payload["tools"])
        if payload.get("tool_choice"):
            data["tool_choice"] = payload["tool_choice"]
        meta = dict(session=session,task=issue,effort=arm,step=self.headers.get("X-Agent-Step"),
                    request=self.headers.get("X-Router-Calibration-Id"),
                    digest=sha256(json.dumps(data).encode()).hexdigest())
        began = time.monotonic()
        for retry in range(8):
            t = time.time()
            try:
                with slots:
                    pace()
                    response = request(key, data)
            except Exception as e:
                code = e.code if isinstance(e, HTTPError) else type(e).__name__
                record(dict(meta,retry=retry,error=code,ts=t,duration=time.time()-t))
                if code in (400,401,403,404,422) or retry==7 or time.monotonic()-began>235:
                    return self.send_error(502)
                delay = e.headers.get("Retry-After","") if isinstance(e,HTTPError) else ""
                pause = float(delay) if delay.isdigit() else min(60, 6*2**retry)
                if pause + time.monotonic()-began > 235:
                    return self.send_error(502)
                time.sleep(pause+random.uniform(0.2,3))
                continue
            usage = response.get("usage") or {}
            record(dict(meta,retry=retry,ts=t,duration=time.time()-t,model=response.get("model"),
                        usage=usage,finish=response.get("choices",[{}])[0].get("finish_reason")))
            if response.get("model") != MODEL or not usage or usage.get("completion_tokens",0)>16384:
                return self.send_error(502)
            body = json.dumps(response).encode()
            self.send_response(200)
            self.send_header("Content-Type","application/json")
            self.send_header("Content-Length",str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return


if __name__=="__main__":
    key = getpass.getpass("Key: ")
    secret = secrets.token_hex(32)
    # Only the per-run local transport credential is distributed over SSH.
    server = http.server.ThreadingHTTPServer(("127.0.0.1",PORT),Handler)
    server.timeout=1
    def tunnel(host):
        while not (work/"stop-persistent").exists():
            cmd = ["ssh","-o","BatchMode=yes","-o","ExitOnForwardFailure=yes",
                   "-o","ServerAliveInterval=15","-o","ServerAliveCountMax=3",
                   "-R",f"127.0.0.1:{PORT}:127.0.0.1:{PORT}",
                   "-R","127.0.0.1:28476:127.0.0.1:28472",host,
                   "cd /root/workspace/routefm150-v1 && umask 077 && cat > .persistent.tmp && mv .persistent.tmp .persistent && sleep 43200"]
            proc = subprocess.Popen(cmd,stdin=subprocess.PIPE)
            proc.stdin.write(secret.encode())
            proc.stdin.close()
            while proc.poll() is None:
                if (work/"stop-persistent").exists():
                    proc.terminate()
                    return
                time.sleep(2)
            time.sleep(5)
    for host in sorted(set(c["host"] for c in cases)):
        threading.Thread(target=tunnel,args=(host,),daemon=True).start()
    while not (work/"stop-persistent").exists():
        server.handle_request()
    time.sleep(3)
