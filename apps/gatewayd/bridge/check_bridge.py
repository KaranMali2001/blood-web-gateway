#!/usr/bin/env python3
"""Checks of `gatewayd stdio` against the real daemon and fake providers. Use: check_bridge.py BINARY [NAME ...]"""
import json
import queue
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from daemon_client import MADE_UP_KEYS, Daemon, wait_for
from fake_providers import FakeProviders

META = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientInfo": {"name": "check", "version": "1"},
    "io.modelcontextprotocol/clientCapabilities": {},
}


class Bridge:
    def __init__(self, daemon, modern=True, capabilities=None):
        self.daemon, self.modern = daemon, modern
        self.meta = {**META, "io.modelcontextprotocol/clientCapabilities": capabilities or {}}
        self.lines, self.waiting, self.next_id, self.lock = [], {}, 0, threading.Lock()
        self.errors = tempfile.TemporaryFile()
        self.process = subprocess.Popen(
            [daemon.binary, "stdio"], env=daemon.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.errors)
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()

    def read(self):
        for line in self.process.stdout:
            self.lines.append(line)
            try:
                reply = json.loads(line)
                self.waiting[reply["id"]].put(reply)
            except (ValueError, KeyError, TypeError):
                pass  # `leaks` reports it.

    def write(self, message):
        with self.lock:
            self.process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
            self.process.stdin.flush()

    def send(self, method, **params):
        """Returns a function that waits for the reply."""
        with self.lock:
            self.next_id += 1
            number = self.next_id
        box = self.waiting[number] = queue.Queue()
        self.write({"id": number, "method": method, "params": {**params, **({"_meta": self.meta} if self.modern else {})}})
        return lambda: box.get(timeout=30)

    def ask(self, method, **params):
        return self.send(method, **params)()

    def tool(self, name, **arguments):
        return self.send("tools/call", name=name, arguments=arguments)

    def handshake(self):
        self.modern = False
        reply = self.ask("initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo={"name": "check", "version": "1"})
        assert reply["result"]["protocolVersion"] == "2025-06-18", reply
        self.write({"method": "notifications/initialized"})
        return self


def content(reply):
    return json.loads(reply["result"]["content"][0]["text"])


def old_and_new_clients_get_the_same_answer(new, connect, searches):
    d = new().start()
    for bridge in [connect(d).handshake(), connect(d)]:
        assert len(bridge.ask("tools/list")["result"]["tools"]) == 6
        found = content(bridge.tool("web_search", query="task groups")())
        assert found["results"][0]["url"] == "https://docs.example.com/3/library/widget-task.html"


def a_restarted_daemon_needs_nothing_from_the_client(new, connect, searches):
    d = new().start()
    bridge = connect(d).handshake()
    d.kill()
    d.start()
    replies = [bridge.send("tools/list") for _ in range(6)]
    assert all(len(reply()["result"]["tools"]) == 6 for reply in replies)


def a_stopped_daemon_gives_an_error_and_recovers(new, connect, searches):
    d = new()
    bridge = connect(d)
    assert "not running" in bridge.ask("tools/list")["error"]["message"]
    d.start()
    assert "result" in bridge.ask("tools/list")


def a_lost_call_is_not_sent_again(new, connect, searches):
    d = new().start()
    bridge = connect(d)
    reply = bridge.tool("web_search", query="slow lost call")
    wait_for("the provider call", lambda: searches() == 1)
    d.kill()
    d.start()
    assert "may have cost" in reply()["error"]["message"]
    assert "result" in bridge.ask("tools/list")
    assert searches() == 1


def a_slow_call_does_not_delay_a_fast_one(new, connect, searches):
    d = new().start()
    bridge = connect(d)
    bridge.tool("web_search", query="slow neighbour")
    wait_for("the provider call", lambda: searches() == 1)
    started = time.monotonic()
    assert "result" in bridge.tool("gateway_status")()
    assert time.monotonic() - started < 1


def a_cancelled_call_gets_no_reply(new, connect, searches):
    d = new().start()
    bridge = connect(d)
    bridge.tool("web_search", query="slow and cancelled")
    wait_for("the provider call", lambda: searches() == 1)
    bridge.write({"method": "notifications/cancelled", "params": {"requestId": 1}})
    assert "result" in bridge.ask("tools/list")
    d.kill()
    assert "error" in bridge.ask("tools/list")
    bridge.process.stdin.close()
    bridge.process.wait(timeout=5)
    bridge.reader.join()
    assert [json.loads(line)["id"] for line in bridge.lines] == [2, 3]


def closing_stdin_ends_it_within_3_seconds(new, connect, searches):
    d = new().start()
    bridge = connect(d)
    bridge.tool("web_search", query="slow at the end")
    wait_for("the provider call", lambda: searches() == 1)
    started = time.monotonic()
    bridge.process.stdin.close()
    assert bridge.process.wait(timeout=10) == 0
    assert time.monotonic() - started < 3


def closing_stdin_ends_it_while_the_daemon_is_frozen(new, connect, searches):
    d = new().start()
    bridge = connect(d).handshake()
    assert "result" in bridge.ask("tools/list")
    d.process.send_signal(signal.SIGSTOP)
    for _ in range(2):
        bridge.write({"method": "notifications/roots/list_changed"})
    bridge.send("tools/list")
    started = time.monotonic()
    bridge.process.stdin.close()
    assert bridge.process.wait(timeout=30) == 0
    assert time.monotonic() - started < 3


def nothing_overtakes_the_handshake(new, connect, searches):
    d = new().start()
    bridge = connect(d, modern=False)
    hello = bridge.send("initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo={"name": "check", "version": "1"})
    bridge.write({"method": "notifications/initialized"})
    tools = bridge.send("tools/list")
    assert "result" in hello() and "result" in tools()


CHECKS = [
    old_and_new_clients_get_the_same_answer, a_restarted_daemon_needs_nothing_from_the_client,
    a_stopped_daemon_gives_an_error_and_recovers, a_lost_call_is_not_sent_again,
    a_slow_call_does_not_delay_a_fast_one, a_cancelled_call_gets_no_reply, closing_stdin_ends_it_within_3_seconds,
    closing_stdin_ends_it_while_the_daemon_is_frozen, nothing_overtakes_the_handshake,
]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def leaks(bridge):
    """What the client or another program could see that it must not."""
    token = bridge.daemon.token() if (bridge.daemon.config / "token").exists() else None
    for line in bridge.lines:
        message = json.loads(line)
        assert message["jsonrpc"] == "2.0" and message["id"] in bridge.waiting and ("result" in message) != ("error" in message)
    bridge.errors.seek(0)
    shown = subprocess.run(["/bin/ps", "-Eww", "-o", "command=", "-p", str(bridge.process.pid)], capture_output=True, text=True).stdout
    assert bridge.process.poll() is not None or "stdio" in shown
    assert token is None or token not in shown + bridge.errors.read().decode() + b"".join(bridge.lines).decode()


def exa_searches(fake):
    return lambda: fake.counts()["/exa/search"]


def run(check, binary, given):
    """Returns the problems of the check itself and of `leaks`."""
    started, bridges, leaked = [], [], None
    with tempfile.TemporaryDirectory(dir="/tmp") as root, FakeProviders() as fake:
        def new():
            folder = Path(root).resolve() / str(len(started))
            folder.mkdir(mode=0o700)
            d = Daemon(binary, folder, fake.url).write_config(MADE_UP_KEYS)
            # A fixed port, so that a bridge finds the daemon again after a restart.
            d.env["GATEWAY_PORT"] = str(free_port())
            started.append(d)
            return d

        def connect(d, modern=True, capabilities=None):
            bridges.append(Bridge(d, modern, capabilities))
            return bridges[-1]

        problem = None
        try:
            check(new, connect, given(fake))
        except Exception:
            problem = traceback.format_exc()
        try:
            for b in bridges:
                leaks(b)
        except Exception:
            leaked = traceback.format_exc()
        for b in bridges:
            b.process.kill()
            b.process.wait()
        for d in started:
            d.kill()
        return problem, leaked


def main(binary, names, checks=CHECKS, given=exa_searches):
    """Each check also gets what `given` makes of the fake providers."""
    checks = [c for c in checks if not names or c.__name__ in names]
    with ThreadPoolExecutor(4) as pool:
        found = list(pool.map(lambda c: run(c, binary, given), checks))
    results = [(c.__name__, problem) for c, (problem, _) in zip(checks, found)]
    results.append(("stdout_holds_only_replies_and_the_token_shows_nowhere", "".join(leaked for _, leaked in found if leaked)))
    for name, problem in results:
        print(f"FAIL {name}\n{problem}" if problem else f"ok   {name}", flush=True)
    return 1 if any(problem for _, problem in results) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2:]))
