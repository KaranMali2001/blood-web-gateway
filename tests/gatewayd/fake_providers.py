#!/usr/bin/env python3
"""A stand-in for the providers on 127.0.0.1, for GATEWAY_TEST_BASE_URL.

Run it: it prints its port, and ends when its stdin closes.
Import it: `with FakeProviders() as fake:` gives `fake.url` and `fake.counts()`.

Words in a search query or page link pick the behaviour:
  slow      the answer takes 12 seconds
  pause     the answer takes 2 seconds
  brief     the answer takes 0.7 seconds
  held      the answer waits until `fake.release` is set
  fail429   Exa answers 429; the others answer as usual
GET /__counts returns the number of requests per path.
"""
import json
import sys
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PACKAGES = Path(__file__).resolve().parents[2] / "packages"
ANSWERS = {
    "/exa/search": "provider_exa/tests/fixtures/search.json",
    "/octen/search": "provider_octen/tests/fixtures/search.json",
    "/tavily/extract": "provider_tavily/tests/fixtures/fetch.json",
    "/parallel/v1/search": "provider_parallel/tests/fixtures/search.json",
    "/parallel/v1/extract": "provider_parallel/tests/fixtures/fetch.json",
    "/keenable/v1/search": "provider_keenable/tests/fixtures/search.json",
    "/brightdata/trials/free_tier": "provider_brightdata/tests/fixtures/free_tier.json",
}
SLOW_SECONDS = 12
PAUSE_SECONDS = 2
BRIEF_SECONDS = 0.7


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def reply(self, status, body, headers=()):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(raw)

    def answer(self):
        asked = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        path = self.path.partition("?")[0]
        if path == "/__counts":
            with self.server.lock:
                return self.reply(200, dict(self.server.seen))
        with self.server.lock:
            self.server.seen[path] += 1
        if "slow" in asked:
            time.sleep(SLOW_SECONDS)
        if "pause" in asked:
            time.sleep(PAUSE_SECONDS)
        if "brief" in asked:
            time.sleep(BRIEF_SECONDS)
        if "held" in asked:
            self.server.release.wait(timeout=60)
        if path == "/exa/search" and "fail429" in asked:
            return self.reply(429, {"error": "too many requests"}, [("Retry-After", "60")])
        if path not in ANSWERS:
            # Some providers repeat the key in an error, so this one does too.
            sent = [self.headers.get(name) for name in ("Authorization", "x-api-key", "X-Subscription-Token")]
            return self.reply(500, {"error": "not faked", "you_sent": [s for s in sent if s], "link": self.path, "body": asked})
        body = json.loads((PACKAGES / ANSWERS[path]).read_text())
        if path == "/tavily/extract":
            body["results"][0]["url"] = json.loads(asked)["urls"][0]
        self.reply(200, body)

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except ConnectionError:
            self.close_connection = True

    do_GET = do_POST = do_DELETE = answer

    def log_message(self, *_):
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128


class FakeProviders:
    def __init__(self):
        self.server = Server(("127.0.0.1", 0), Handler)
        self.release = self.server.release = threading.Event()
        self.server.seen, self.server.lock = Counter(), threading.Lock()
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()

    def counts(self):
        with self.server.lock:
            return Counter(self.server.seen)


if __name__ == "__main__":
    with FakeProviders() as running:
        print(running.port, flush=True)
        sys.stdin.read()
