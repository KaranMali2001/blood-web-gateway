#!/usr/bin/env python3
"""Lets the conformance tool reach the gateway: it can neither send a token nor start a STDIO server.

front.py http PORT TOKEN_FILE    passes each request to the daemon and adds the token
front.py stdio COMMAND...        gives each request to one STDIO server

Prints its own port, and ends when its stdin closes.
"""
import http.client
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOP_BY_HOP = {"connection", "keep-alive", "transfer-encoding", "content-length"}
RETURNED = ["Content-Type", "WWW-Authenticate", "Mcp-Session-Id"]


class Front(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def reply(self, status, body=b"", headers=()):
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


def http_front(port, token_file):
    token = Path(token_file).read_text().strip()

    class Handler(Front):
        def forward(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            link = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
            try:
                link.putrequest(self.command, self.path, skip_host=True, skip_accept_encoding=True)
                for name, value in self.headers.items():
                    if name.lower() == "host" and value == f"localhost:{self.server.server_address[1]}":
                        value = f"localhost:{port}"
                    if name.lower() not in HOP_BY_HOP:
                        link.putheader(name, value)
                link.putheader("Authorization", f"Bearer {token}")
                link.putheader("Content-Length", str(len(body)))
                link.endheaders(body)
                answer = link.getresponse()
                self.reply(answer.status, answer.read(), [(n, answer.headers[n]) for n in RETURNED if answer.headers[n]])
            finally:
                link.close()

        do_GET = do_POST = do_DELETE = forward

    return Handler


def stdio_front(child):
    lock = threading.Lock()

    class Handler(Front):
        def do_POST(self):
            message = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            with lock:
                child.stdin.write(json.dumps(message).encode() + b"\n")
                child.stdin.flush()
                if "id" not in message:
                    return self.reply(202)
                line = child.stdout.readline()
            if not line:
                return self.reply(502, b"the STDIO server ended")
            self.reply(200, line.strip(), [("Content-Type", "application/json")])

        def refuse(self):
            self.reply(405)

        do_GET = do_DELETE = refuse

    return Handler


def main(kind, *args):
    child = None
    if kind == "stdio":
        child = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        handler = stdio_front(child)
    else:
        handler = http_front(int(args[0]), args[1])
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(server.server_address[1], flush=True)
    sys.stdin.read()
    if child:
        child.stdin.close()
        try:
            child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


if __name__ == "__main__":
    main(*sys.argv[1:])
