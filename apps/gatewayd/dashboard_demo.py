#!/usr/bin/env python3
"""The real gateway with fake providers and made-up rows, to look at the dashboard. Use: dashboard_demo.py [BINARY] [--rows N]

It builds the program when no BINARY is given, prints the dashboard link, and runs until Ctrl-C or SIGTERM.
Everything is in one temporary folder, which is removed at the end.
"""
import argparse
import random
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from daemon_client import MADE_UP_KEYS, ROOT, Daemon
from fake_providers import FakeProviders

HOUR_MS = 3_600_000
PRICES = {
    "exa": ("search", "micro_usd", 7_000), "octen": ("search", "micro_usd", 1_000), "tavily": ("fetch", "credit", 1),
    "you": ("search", "micro_usd", 5_000), "jina": ("fetch", "token", 9_000), "firecrawl": ("crawl", "credit", 5),
    "brightdata": ("search", "request", 1),
}


def midnight_ms(day=0):
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    return int(datetime.fromordinal(today.toordinal() - day).timestamp() * 1000)


def month_start_ms():
    return int(datetime.now(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)


def add_call(db, at, provider, status="settled", amount=None, exact=1, error=None, reason=None, job=None, ms=800):
    operation, unit, price = PRICES.get(provider, ("search", "request", 1))
    amount = price if amount is None else amount
    opening, still_open = status == "opening", status == "reserved"
    row = db.execute(
        "INSERT INTO attempts(provider, operation, job_id, fallback_reason, latency_ms, error, status, opening_source, created_at_ms, closed_at_ms)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        (provider, None if opening else operation, job, reason, None if opening or still_open else ms, error, status,
         f"demo-{at}" if opening else None, at, None if still_open else at + ms)).lastrowid
    db.execute("INSERT INTO attempt_usage(attempt_id, unit, estimated, charged, exact) VALUES(?,?,?,?,?)",
               (row, unit, amount, 0 if still_open else amount, 0 if still_open else exact))


def fill(path, rows):
    pick, now = random.Random(50), int(time.time() * 1000)
    calls = []

    def call(at, provider, **rest):
        calls.append((at, provider, rest))

    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        for _ in range(rows):
            day = min(int(pick.expovariate(0.12)), 29)
            at = pick.randint(midnight_ms(day), min(midnight_ms(day) + 23 * HOUR_MS, now - 900_000) if day == 0 else midnight_ms(day) + 23 * HOUR_MS)
            provider = pick.choice(list(PRICES))
            # A small part of the price, so that thousands of rows still fit in the credit.
            amount = max(PRICES[provider][2] * 300 // max(rows, 300), 1)
            if pick.random() < 0.05:
                call(at, provider, status="released", amount=0, error=pick.choice(["timeout", "server_error", "connect_failed"]), ms=pick.randint(900, 15_000))
            else:
                call(at, provider, amount=amount, exact=int(provider != "jina"), ms=pick.randint(180, 4_000))

        call(midnight_ms(3), "exa", status="opening", amount=1_250_000, exact=0)
        # Imported, because this much on one day would hide the other days in the chart.
        call(now - 780_000, "serpapi", status="opening", amount=250, exact=0)
        used = sum(rest.get("amount", 1) for at, provider, rest in calls if provider == "tavily" and at >= month_start_ms())
        call(now - 720_000, "tavily", status="opening", amount=max(960 - used, 1), exact=0)

        jobs = [
            ("research", "completed", None, 680_000), ("crawl", "partial", "the cost limit was reached", 620_000),
            ("research", "cancelled", None, 560_000),
            ("crawl", "failed", "firecrawl: ServerError, the provider answered 500 for https://example.com/made-up", 500_000),
            ("research", "running", None, 95_000),
        ]
        for n, (kind, status, error, ago) in enumerate(jobs):
            # A lease far ahead keeps the workers away from the running job.
            db.execute("INSERT INTO jobs(id, kind, status, input_json, error, lease, lease_until_ms, tries, created_at_ms, updated_at_ms) VALUES(?,?,?,'{}',?,1,?,1,?,?)",
                       (f"demo-{n}", kind, status, error, now + 999 * HOUR_MS if status == "running" else 0, now - ago, now - ago // 2))
            call(now - ago + 2_000, "firecrawl" if kind == "crawl" else "octen", job=f"demo-{n}")

        call(now - 420_000, "exa", status="released", amount=0, error="rate_limited", ms=240)
        call(now - 419_000, "octen", reason="exa: rate limited", ms=510)
        call(now - 300_000, "firecrawl", status="released", amount=0, error="server_error", ms=1_900)
        call(now - 240_000, "you", status="unknown", exact=0, ms=45_000, error="timeout")
        call(now - 30_000, "octen", status="reserved")
        # The last 50 calls are the last 50 rows.
        for at, provider, rest in sorted(calls, key=lambda c: c[0]):
            add_call(db, at, provider, **rest)
        db.execute("INSERT OR REPLACE INTO provider_state VALUES('exa', 'search', 3, ?, 'rate_limited')", (now + 6 * HOUR_MS,))
        for day in range(12):
            for operation, hits, misses in [("search", 14, 22), ("fetch", 9, 31)]:
                db.execute("INSERT OR REPLACE INTO cache_lookups VALUES(?,?,?,?)", (midnight_ms(day), operation, hits + day, misses + day))


def start(binary, folder, fake, rows):
    """A running gateway with every state in its ledger.

    Fine: Firecrawl and Bright Data. Given once: Octen. Given once and ended: You.com. Resting: Exa.
    Nearly used up: Tavily. Used up: SerpApi. Off: Jina in the settings, Brave without a key.
    """
    def edit(text):
        ended = (datetime.now() - timedelta(days=2)).strftime("%Y-%m-%d")
        text = re.sub(r"(\[providers\.jina\]\nenabled = )true", r"\1false", text)
        return re.sub(r'(period = "once", expires = )"[0-9-]+"', rf'\1"{ended}"', text)
    keys = {p: k for p, k in MADE_UP_KEYS.items() if p != "brave"}
    d = Daemon(binary, folder, fake.url).write_config(keys, edit).start()
    fill(d.data / "gateway.sqlite", rows)
    return d


def link(d):
    return subprocess.run([d.binary, "dashboard", "--print"], env={**d.env, "GATEWAY_PORT": str(d.port)},
                          capture_output=True, text=True, timeout=15, check=True).stdout.strip()


def main():
    options = argparse.ArgumentParser()
    options.add_argument("binary", nargs="?")
    options.add_argument("--rows", type=int, default=600)
    options = options.parse_args()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="gateway-demo-") as root, FakeProviders() as fake:
        binary = options.binary and Path(options.binary).resolve()
        if not binary:
            binary = Path(root) / "gatewayd"
            subprocess.run([ROOT / "scripts/b", "build", "gatewayd.main", "-o", binary], check=True, cwd=ROOT, stdout=sys.stderr)
        folder = Path(root).resolve() / "gateway"
        folder.mkdir(mode=0o700)
        d = start(binary, folder, fake, options.rows)
        try:
            print(f"Open within a minute: {link(d)}")
            settings = " ".join(f"{k}={v}" for k, v in {**d.env, "GATEWAY_PORT": d.port}.items() if k != "PATH")
            print(f"For a new link: env {settings} {d.binary} dashboard --print")
            print(f"Process {d.process.pid}. Ctrl-C stops it.", flush=True)
            n = 0
            while d.process.poll() is None:
                time.sleep(15)
                d.call("web_search", query=f"demo {n // 2}", provider="octen", mode="only")
                n += 1
        except KeyboardInterrupt:
            pass
        finally:
            d.kill()


if __name__ == "__main__":
    main()
