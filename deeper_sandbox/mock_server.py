"""UVP Deeper mock service. Runs inside the sandbox, on the internal network only.

It answers from a fixed scenario (environment variable UVP_MOCK_SCENARIO, JSON) and logs every
request it receives as one JSON line on stdout. It has no outbound client code: it never forwards,
proxies or fetches anything. A request for a route the scenario does not define gets a local 404.
"""
import hashlib
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

MAX_BODY = 64 * 1024
SCENARIO = json.loads(os.environ.get("UVP_MOCK_SCENARIO", "{}"))
NONCE = os.environ.get("UVP_MOCK_NONCE", "")
PORT = int(os.environ.get("UVP_MOCK_PORT", "80"))


def log(event: dict) -> None:
    sys.stdout.write(json.dumps(event, sort_keys=True) + "\n")
    sys.stdout.flush()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *a):  # silence the default stderr access log
        pass

    def _handle(self):
        parts = urlsplit(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(min(length, MAX_BODY)) if length > 0 else b""
        if parts.path == "/__uvp_health" and self.command == "GET":
            log({"event": "health"})
            return self._send(200, NONCE.encode(), "text/plain")
        route = next((r for r in SCENARIO.get("routes", [])
                      if r.get("method", "GET") == self.command and r.get("path") == parts.path), None)
        log({"event": "request", "method": self.command, "host": self.headers.get("Host", ""),
             "path": parts.path, "query": parts.query, "body_len": len(body),
             "body_sha256": hashlib.sha256(body).hexdigest() if body else None,
             "route_matched": route is not None, "t": round(time.monotonic(), 3)})
        if route is None:
            return self._send(404, b'{"error": "no such route in this scenario"}', "application/json")
        if route.get("delay_s"):
            time.sleep(float(route["delay_s"]))
        payload = json.dumps(route["json"]).encode() if "json" in route else b""
        self._send(int(route.get("status", 200)), payload, "application/json")

    def _send(self, status, payload, ctype):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if payload:
            self.wfile.write(payload)

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = _handle


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    log({"event": "ready", "port": PORT})
    server.serve_forever()
