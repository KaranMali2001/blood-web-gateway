"""Starts a built gatewayd in its own folders and talks MCP to it. For the smoke checks, tests/joined.py and live_proof.py."""
import http.client
import json
import os
import re
import signal
import subprocess
import time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROVIDERS = ["exa", "octen", "tavily", "brave", "you", "jina", "serpapi", "brightdata", "firecrawl", "parallel", "keenable"]
MADE_UP_KEYS = {p: f"made-up-{p}-key-0123456789" for p in PROVIDERS}
TEST_LEVELS = {
    "search.normal": ["exa", "octen", "brave", "you", "tavily", "firecrawl", "serpapi", "brightdata", "jina"],
    "fetch.normal": ["tavily", "exa", "you", "firecrawl", "jina"],
    "fetch.browser": ["firecrawl"],
    "crawl.normal": ["firecrawl", "tavily"],
}


def with_levels(text, first=1000, **changed):
    """Replaces the levels at the end of the file; `search=["exa"]` changes the normal one.
    With so large a share the first provider has every turn of a check, and `first=1` lets all take turns."""
    levels = TEST_LEVELS | {f"{name}.normal": names for name, names in changed.items()}
    blocks = [f"[levels.{level}]\nmembers = [" + ", ".join(
        f'{{ account = "{name if "-" in name else name + "-main"}", share = {1 if i else first} }}' for i, name in enumerate(names)) + "]\n" for level, names in levels.items()]
    return text.partition("\n[levels.")[0] + "\n" + "\n".join(blocks)


class Daemon:
    def __init__(self, binary, folder, fake_url=None, usage=None):
        self.binary, self.folder, self.is_fake = str(binary), Path(folder), bool(fake_url)
        self.config, self.data = self.folder / "config", self.folder / "data"
        self.log_path = self.folder / "log"
        self.process, self.port, self.replies = None, None, []
        # Only what a program needs, so nothing from the caller's environment changes the run.
        self.env = {
            "HOME": str(self.folder), "PATH": "/usr/bin:/bin", "GATEWAY_PORT": "0",
            "GATEWAY_CONFIG_DIR": str(self.config), "GATEWAY_DATA_DIR": str(self.data),
        }
        if fake_url:
            self.env["GATEWAY_TEST_BASE_URL"] = fake_url
        if usage:
            self.env["GATEWAY_USAGE_FILE"] = str(usage)

    def write_config(self, keys=None, edit=lambda text: text):
        self.config.mkdir(mode=0o700, parents=True, exist_ok=True)
        text = (ROOT / "config/gateway.example.toml").read_text()
        if self.is_fake:
            text = with_levels(text)
        (self.config / "gateway.toml").write_text(edit(text))
        if keys is not None:
            path = self.config / "secrets.json"
            with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as file:
                json.dump({"keys": keys}, file)
        return self

    def launch(self):
        with open(self.log_path, "ab") as log:
            self.process = subprocess.Popen([self.binary, "serve"], env=self.env, stdin=subprocess.DEVNULL, stderr=log)
        return self

    def start(self):
        before = self.log_path.stat().st_size if self.log_path.exists() else 0
        self.launch()
        until = time.monotonic() + 15
        while time.monotonic() < until:
            new = self.log_path.read_bytes()[before:].decode()
            found = re.search(r"^listening on 127\.0\.0\.1:(\d+)$", new, re.M)
            if found:
                self.port = int(found[1])
                return self
            if self.process.poll() is not None:
                raise AssertionError(f"gatewayd ended with {self.process.returncode}: {new[-500:]}")
            time.sleep(0.02)
        raise AssertionError("gatewayd did not start listening")

    def exit_code(self):
        """For a start that must be refused."""
        self.launch()
        return self.process.wait(timeout=15)

    def stop(self):
        """Returns the exit code and the seconds it took."""
        started = time.monotonic()
        self.process.send_signal(signal.SIGTERM)
        code = self.process.wait(timeout=30)
        return code, time.monotonic() - started

    def kill(self):
        if self.process and self.process.poll() is None:
            self.process.kill()
            self.process.wait()

    def token(self):
        return (self.config / "token").read_text().strip()

    def post(self, path, body, headers=()):
        link = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        try:
            link.request("POST", path, json.dumps(body), {
                "Content-Type": "application/json", "Authorization": f"Bearer {self.token()}", **dict(headers)})
            reply = link.getresponse()
            text = reply.read().decode()
        finally:
            link.close()
        self.replies.append(text)
        return reply.status, text

    def call(self, tool, **arguments):
        """Returns the first text block, decoded. An error reply has the key `error`."""
        meta = {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientInfo": {"name": "smoke", "version": "1"},
            "io.modelcontextprotocol/clientCapabilities": {},
        }
        status, text = self.post("/mcp", {
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": tool, "arguments": arguments, "_meta": meta},
        }, {
            "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2026-07-28",
            "Mcp-Method": "tools/call", "Mcp-Name": tool,
        })
        if status != 200:
            raise AssertionError(f"{tool} gave HTTP {status}")
        return json.loads(json.loads(text)["result"]["content"][0]["text"])

    def provider(self, name):
        """The main account of a provider, or a further account such as `exa-2`."""
        return next(p for p in self.call("gateway_status")["providers"] if p.get("account", p["provider"]) == name)

    def used(self, name):
        return self.provider(name)["quota"][0]["used"]

    def events(self, name):
        rows = [json.loads(line) for line in self.log_path.read_text().splitlines() if line.startswith("{")]
        return [row for row in rows if row["event"] == name]

    def places_with(self, secrets):
        """Names of secrets found in the log, the data folder or a reply, with the place. Never the secret."""
        places = {"log": self.log_path.read_bytes(), "a reply": "\n".join(self.replies).encode()}
        for path in self.data.rglob("*"):
            if path.is_file():
                places[f"data/{path.relative_to(self.data)}"] = path.read_bytes()
        return [f"{name} in {place}" for name, secret in secrets.items()
                for place, content in places.items() if secret.encode() in content]


class Page:
    """Signs in as the dashboard page does, with a link from `gatewayd dashboard --print`."""
    def __init__(self, d):
        self.own = f"127.0.0.1:{d.port}"
        done = subprocess.run([d.binary, "dashboard", "--print"], env={**d.env, "GATEWAY_PORT": str(d.port)},
                              capture_output=True, text=True, timeout=15)
        address, _, code = done.stdout.strip().partition("#code=")
        assert address == f"http://{self.own}/dashboard" and len(code) >= 32, done
        reply, body = self.ask("POST", "/dashboard/session", json.dumps({"code": code}))
        assert reply.status == 200, reply.status
        self.key = json.loads(body)["key"]

    def ask(self, method, path, body=None, **headers):
        with closing(http.client.HTTPConnection(self.own, timeout=15)) as link:
            link.request(method, path, body, headers)
            reply = link.getresponse()
            return reply, reply.read().decode()

    def data(self, period="today", **headers):
        midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        days = ",".join(str(int((midnight - timedelta(days=n)).timestamp() * 1000)) for n in range(29, -1, -1))
        return self.ask("GET", f"/dashboard/data?period={period}&days={days}", Authorization=f"Bearer {self.key}", **headers)


def wait_for(what, check, seconds=20):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        found = check()
        if found:
            return found
        time.sleep(0.1)
    raise AssertionError(f"waited {seconds} s for: {what}")
