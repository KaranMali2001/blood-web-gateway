#!/usr/bin/env python3
"""One live search and one live page read through gatewayd, with the official MCP Inspector as the client.

It costs about $0.015 and adds what it spent to evals/usage.jsonl in this checkout.
`--fake` does the same against fake_providers.py: no keys, no cost, no usage line.
Keys live only in a temporary folder that is always removed. Nothing prints a key.
"""
import argparse
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path

from daemon_client import MADE_UP_KEYS, ROOT, Daemon
from fake_providers import FakeProviders

INSPECTOR = "@modelcontextprotocol/inspector@2.21.0"
UNITS = {"micro_usd": ("usd", 1_000_000), "credit": ("credit", 1), "request": ("request", 1), "token": ("token", 1)}


class Inspector:
    """Its home and npm cache are temporary too, so it reads and writes no settings of the user."""

    def __init__(self, folder, port, token):
        self.settings = folder / "client.json"
        server = {"type": "http", "url": f"http://127.0.0.1:{port}/mcp", "headers": {"Authorization": f"Bearer {token}"}}
        with open(os.open(self.settings, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
            json.dump({"mcpServers": {"gw": server}}, file)
        home = folder / "client-home"
        home.mkdir()
        self.env = {"HOME": str(home), "npm_config_cache": "/tmp/gatewayd-npm-cache", "PATH": os.environ["PATH"]}
        self.replies = []

    def run(self, *arguments):
        done = subprocess.run(
            ["npx", "-y", INSPECTOR, "--cli", "--config", str(self.settings), "--server", "gw", "--format", "json", *arguments],
            env=self.env, cwd=self.settings.parent, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
        self.replies += [done.stdout, done.stderr]
        if not done.stdout.strip():
            raise AssertionError(f"the inspector ended with {done.returncode} and no output")
        found = json.loads(done.stdout)
        return found.get("result", found)

    def call(self, tool, arguments):
        result = self.run("--method", "tools/call", "--tool-name", tool, "--tool-args-json", json.dumps(arguments))
        blocks = [block["text"] for block in result["content"]]
        answer = json.loads(blocks[0])
        if "error" in answer:
            raise AssertionError(f"{tool} failed: {answer['error']['code']}: {answer['error']['message']}")
        return answer, blocks[1:]


def used(status):
    return {(p["provider"], p.get("account", f"{p['provider']}-main"), q["unit"]): q["used"] for p in status["providers"] for q in p["quota"]}


class Spending:
    def __init__(self, daemon, usage_file):
        self.daemon, self.usage_file = daemon, usage_file
        self.before = used(daemon.call("gateway_status"))

    @contextlib.contextmanager
    def of(self, operation):
        """Records what the call added to the ledger, also when the call fails."""
        self.added = {}
        try:
            yield
        finally:
            after = used(self.daemon.call("gateway_status"))
            self.added = {k: n - self.before[k] for k, n in after.items() if n != self.before[k]}
            self.before = after
            if self.usage_file:
                self.write(operation)

    def write(self, operation):
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with open(self.usage_file, "a") as file:
            for (provider, account, unit), amount in self.added.items():
                name, scale = UNITS[unit]
                line = {"time": now, "provider": provider, "account": account, "operation": operation, "unit": name,
                        "amount": amount / scale if scale > 1 else amount}
                file.write(json.dumps(line) + "\n")

    def usd(self, prices):
        return sum(amount / UNITS[unit][1] * prices[account, UNITS[unit][0]] for (_, account, unit), amount in self.added.items())


def same_money(a, b):
    return abs(a - b) < 0.000002


def prove(daemon, folder, usage_file, fake):
    config = tomllib.loads((daemon.config / "gateway.toml").read_text())
    prices = {(name, l["unit"]): l["usd_per_unit"] for name, block in config["accounts"].items() for l in block["limits"]}
    client = Inspector(folder, daemon.port, daemon.token())
    spending = Spending(daemon, usage_file)

    for number, era in [(1, []), (2, ["--protocol-era", "modern"])]:
        tools = client.run("--method", "tools/list", *era)["tools"]
        assert len(tools) == 6, f"call {number} listed {len(tools)} tools"
        print(f"{number}. tools/list {' '.join(era)}: 6 tools")

    ask = {"query": "Model Context Protocol specification", "num_results": 3, "details": True}
    with spending.of("search"):
        first, _ = client.call("web_search", ask)
    print(f"3. web_search: {first['provider']}, {len(first['results'])} results, ${first['cost_usd']}, from_cache {first.get('from_cache', False)}")
    assert 1 <= len(first["results"]) <= 3 and any(a.get("ok") for a in first["attempts"]), "no usable search result"
    assert first["cost_usd"] > 0 and not first.get("from_cache"), "the first search was free or came from the cache"
    assert same_money(spending.usd(prices), first["cost_usd"]), "the ledger and the reply name different costs for the search"

    with spending.of("search"):
        second, _ = client.call("web_search", ask)
    print(f"4. the same search: {second['provider']}, ${second['cost_usd']}, from_cache {second.get('from_cache', False)}")
    assert second.get("from_cache") and not second.get("attempts") and second["cost_usd"] == 0 and not spending.added, "the second search was paid for again"

    with spending.of("fetch"):
        page, text = client.call("web_fetch", {"url": "https://example.com/", "details": True})
    print(f"5. web_fetch: {page['provider']}, {page['total_chars']} characters, ${page['cost_usd']}, from_cache {page.get('from_cache', False)}")
    assert text[0].startswith("<<<WEB_CONTENT id="), "the page text has no start marker"
    # The words "Example Domain" are only in the page's title.
    assert fake or "documentation examples" in text[0], f"not the text of example.com: {text[0][:300]!r}"
    assert same_money(spending.usd(prices), page["cost_usd"]), "the ledger and the reply name different costs for the page"

    status, _ = client.call("gateway_status", {})
    assert used(status) == spending.before, "the ledger changed without a call"
    off = [f"{p['provider']} ({p['reason']})" for p in status["providers"] if not p["on"]]
    print(f"6. gateway_status: the ledger matches calls 3 and 5; off: {', '.join(off) or 'none'}")
    return client


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fake", action="store_true")
    parser.add_argument("--binary", type=Path, help="a built gatewayd; built first when left out")
    args = parser.parse_args()
    usage_file = None if args.fake else ROOT / "evals/usage.jsonl"

    with tempfile.TemporaryDirectory(dir="/tmp", prefix="gatewayd-proof-") as root, FakeProviders() as fake:
        folder = Path(root).resolve()
        binary = args.binary
        if not binary:
            binary = folder / "gatewayd"
            subprocess.run([ROOT / "scripts/b", "build", "gatewayd.main", "-o", binary], check=True, stdout=subprocess.DEVNULL)
        daemon = Daemon(binary, folder, fake.url if args.fake else None, usage_file)
        daemon.write_config(MADE_UP_KEYS if args.fake else None)
        secrets = daemon.config / "secrets.json"
        if not args.fake:
            subprocess.run([sys.executable, ROOT / "scripts/import_keys.py", "--from", ROOT / ".env", "--to", secrets],
                           check=True, stdout=subprocess.DEVNULL)
        assert secrets.stat().st_mode & 0o777 == 0o600, "secrets.json can be read by others"
        try:
            daemon.start()
            client = prove(daemon, folder, usage_file, args.fake)
            code, seconds = daemon.stop()
            assert code == 0, f"the daemon ended with {code}"
            print(f"stopped in {seconds:.1f} s")
            daemon.replies += client.replies
            found = daemon.places_with({**json.loads(secrets.read_text())["keys"], "the token": daemon.token()})
            assert not found, f"secrets found: {', '.join(found)}"
            print("no key or token in the log, the data folder or any reply")
        finally:
            daemon.kill()
    print("live proof passed" if not args.fake else "dry run passed")


if __name__ == "__main__":
    try:
        main()
    except (AssertionError, subprocess.SubprocessError, OSError, ValueError, KeyError) as error:
        # A failed command's own text could hold a key, so only its kind is shown.
        print(f"FAILED: {error if isinstance(error, AssertionError) else type(error).__name__}", file=sys.stderr)
        sys.exit(1)
