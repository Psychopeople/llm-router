"""Stable loopback relay. Only retry a broken tunnel against the same idempotent gateway."""
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import http.client
from pathlib import Path
import sys
import time


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != "/v1/chat/completions" or not self.headers.get("X-Router-Calibration-Id"):
            return self.send_error(400)
        body = self.rfile.read(int(self.headers["Content-Length"]))
        headers = {k:v for k,v in self.headers.items() if k.lower().startswith("x-") or k.lower()=="content-type"}
        end = time.monotonic()+222
        while time.monotonic()<end:
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=max(2,end-time.monotonic()))
            try:
                connection.request("POST", self.path, body, headers)
                result = connection.getresponse()
                data = result.read()
                status = result.status
                break
            except (http.client.HTTPException,OSError) as exc:
                print("LINK", self.headers.get("X-Router-Calibration-Id"),type(exc).__name__,flush=True)
                time.sleep(2)
            finally:
                connection.close()
        else:
            return self.send_error(504)
        self.send_response(status)
        self.send_header("Content-Length",str(len(data)))
        self.send_header("Content-Type","application/json")
        self.end_headers()
        self.wfile.write(data)


if __name__=="__main__":
    port = 28697 if int(sys.argv[1]) else 28696
    server = ThreadingHTTPServer(("127.0.0.1",28698),Handler)
    server.timeout=1
    while not Path("stop").exists():
        server.handle_request()
