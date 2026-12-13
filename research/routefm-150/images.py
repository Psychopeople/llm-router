"""Read-only loopback staging of allowlisted public SWE-bench images."""
import http.server as server, json, re, urllib.request as http
from pathlib import Path
from urllib.error import HTTPError

root = Path(__file__).resolve().parent
repos = {"swebench/sweb.eval.x86_64."+c["issue"].replace("__","_1776_")
         for c in json.loads((root/"cases.json").read_bytes())}
types = ", ".join(["application/vnd.oci.image.index.v1+json","application/vnd.oci.image.manifest.v1+json",
                   "application/vnd.docker.distribution.manifest.v2+json","application/vnd.docker.distribution.manifest.list.v2+json"])
if (root/"original/cases.json").is_file():
    repos.update("swebench/sweb.eval.x86_64."+c["issue"].replace("__","_1776_")
                 for c in json.loads((root/"original/cases.json").read_bytes()))


class Public(http.HTTPRedirectHandler):
    def redirect_request(self,*args):
        request = super().redirect_request(*args)
        if request:
            request.remove_header("Authorization")
        return request


class Handler(server.BaseHTTPRequestHandler):
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if self.path == '/v2/':
            self.send_response(200)
            self.end_headers()
            return
        match = re.fullmatch(r"/v2/(swebench/[^/]+)/(manifests|blobs)/(latest|sha256:[0-9a-f]{64})",self.path)
        if not match or match[1] not in repos:
            return self.send_error(404)
        try:
            token = json.load(http.urlopen("https://auth.docker.io/token?service=registry.docker.io&scope=repository:"
                                         +match[1]+":pull",timeout=45))["token"]
            headers = {"Authorization":"Bearer "+token,"Accept":types}
            if "Range" in self.headers:
                headers["Range"] = self.headers["Range"]
            req = http.Request("https://registry-1.docker.io"+self.path,headers=headers,method=self.command)
            with http.build_opener(Public).open(req,timeout=90) as res:
                self.send_response(res.status)
                for name in ("Content-Length","Content-Type","Content-Range","Docker-Content-Digest","Accept-Ranges"):
                    if name in res.headers:
                        self.send_header(name,res.headers[name])
                self.end_headers()
                if self.command == 'GET':
                    while block := res.read(256*1024):
                        self.wfile.write(block)
        except HTTPError as e:
            self.send_error(e.code)
        except (ConnectionError, OSError) as e:
            print(type(e).__name__,flush=True)


if __name__=="__main__":
    server.ThreadingHTTPServer(("127.0.0.1",28472),Handler).serve_forever()
