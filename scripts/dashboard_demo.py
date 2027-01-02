#!/usr/bin/env python3
"""The real gateway with fake providers and made-up rows, to look at the dashboard. Use: dashboard_demo.py [BINARY] [--rows N]

It builds the program when no BINARY is given, prints the dashboard link, and runs until Ctrl-C or SIGTERM.
At the start and then every 3 minutes, more calls come for 35 seconds than may run, so that some wait.
Everything is in one temporary folder, which is removed at the end.
"""
import argparse
import json
import random
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests/gatewayd"))

from daemon_client import MADE_UP_KEYS, ROOT, Daemon, wait_for
from fake_providers import ANSWERS, FakeProviders, Handler

HOUR_MS = 3_600_000
PRICES = {
    "exa": ("search", "micro_usd", 7_000), "octen": ("search", "micro_usd", 1_000), "tavily": ("fetch", "milli_credit", 1_000),
    "you": ("search", "micro_usd", 5_000), "jina": ("fetch", "token", 9_000), "firecrawl": ("crawl", "milli_credit", 5_000),
    "brightdata": ("search", "request", 1),
}
# Who answered how often in the last 7 days: operation, level, tool, and calls by account and mode.
ANSWERED = [
    ("search", "normal", "web_search", {("you", None): 300, ("octen", None): 150, ("keenable", None): 70, ("tavily", None): 30, ("serpapi", None): 25}),
    ("search", "premium", "web_search", {("parallel", "fast"): 40, ("exa", "lite"): 35}),
    ("fetch", "normal", "web_fetch", {("keenable", None): 90, ("you", None): 60, ("firecrawl", None): 30}),
    ("crawl", "normal", "web_crawl", {("firecrawl", None): 8}),
]
RUNNING, CALLERS = 5, 7
BUSY_SECONDS, QUIET_SECONDS = 35, 145


class WithPages(Handler):
    def answer(self):
        if self.path != "/keenable/v1/fetch":
            return super().answer()
        asked = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        self.reply(200, {"results": [{"url": asked["urls"][0], "title": "Made up", "content": "A made-up page. " * 40}]})

    do_GET = do_POST = do_DELETE = answer


def midnight_ms(day=0):
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    return int(datetime.fromordinal(today.toordinal() - day).timestamp() * 1000)


def moment(pick, day, now):
    """A time on that day, at least 15 minutes ago. Just after midnight, today has no such time and yesterday is taken."""
    latest = now - 900_000
    if latest < midnight_ms(day):
        day += 1
    return pick.randint(midnight_ms(day), min(midnight_ms(day) + 23 * HOUR_MS, latest))


def month_start_ms():
    return int(datetime.now(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)


def add_call(db, at, provider, status="settled", amount=None, exact=1, error=None, reason=None, job=None, ms=800):
    operation, unit, price = PRICES.get(provider, ("search", "request", 1))
    amount = price if amount is None else amount
    opening, still_open = status == "opening", status == "reserved"
    row = db.execute(
        "INSERT INTO attempts(provider, account_id, operation, job_id, fallback_reason, latency_ms, error, status, opening_source, created_at_ms, closed_at_ms)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (provider, f"{provider}-main", None if opening else operation, job, reason, None if opening or still_open else ms, error, status,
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
            at = moment(pick, day, now)
            provider = pick.choice(list(PRICES))
            # A small part of the price, so that thousands of rows still fit in the credit.
            amount = max(PRICES[provider][2] * 300 // max(rows, 300), 1)
            if pick.random() < 0.05:
                call(at, provider, status="released", amount=0, error=pick.choice(["timeout", "server_error", "connect_failed"]), ms=pick.randint(900, 15_000))
            else:
                call(at, provider, amount=amount, exact=int(provider != "jina"), ms=pick.randint(180, 4_000))

        call(midnight_ms(3), "exa", status="opening", amount=1_250_000, exact=0)
        # Imported, because this much on one day would hide the other days in the chart.
        call(max(now - 780_000, month_start_ms()), "serpapi", status="opening", amount=250, exact=0)
        used = sum(rest.get("amount", 1) for at, provider, rest in calls if provider == "tavily" and at >= month_start_ms())
        call(max(now - 720_000, month_start_ms()), "tavily", status="opening", amount=max(960_000 - used, 1), exact=0)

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
        db.execute("INSERT OR REPLACE INTO account_state VALUES('exa-main', 'search', 3, ?, 'rate_limited')", (now + 6 * HOUR_MS,))
        db.execute("INSERT OR REPLACE INTO official_readings VALUES('firecrawl-main', 'milli_credit', 940_000, NULL, NULL, ?)", (now,))
        # Bright Data's one reply that said "paid" stops it until its quota renews.
        next_month = (datetime.fromtimestamp(month_start_ms() / 1000, timezone.utc) + timedelta(days=32)).replace(day=1)
        until = int(next_month.timestamp() * 1000)
        db.execute("INSERT OR REPLACE INTO settings_changed VALUES('paid_until.brightdata-main', ?, ?)", (str(until), now))
        for operation in ("search", "fetch", "map", "crawl"):
            db.execute("INSERT OR REPLACE INTO account_state VALUES('brightdata-main', ?, 0, ?, 'quota_exhausted')", (operation, until))
        for day in range(12):
            for operation, hits, misses in [("search", 14, 22), ("fetch", 9, 31)]:
                db.execute("INSERT OR REPLACE INTO cache_lookups VALUES(?,?,?,?)", (midnight_ms(day), operation, hits + day, misses + day))


def fill_telemetry(path):
    pick, now = random.Random(51), int(time.time() * 1000)

    def has_tables():
        with closing(sqlite3.connect(path, timeout=10)) as db:
            return db.execute("SELECT COUNT(*) FROM sqlite_master WHERE name IN ('spans', 'minutes')").fetchone()[0] == 2
    wait_for("the telemetry file", lambda: path.exists() and has_tables())
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        def span(trace, kind, name, at, ms, **attributes):
            db.execute("INSERT INTO spans VALUES(?,?,NULL,?,?,?,?,?,?)", (
                trace, pick.randbytes(8), name, kind, at, ms * 1_000, 2 if "error.type" in attributes else 0, json.dumps(attributes)))

        def request(tool, level, ms, result="ok", cache="miss", wait=0, late=False, answer=None):
            at, trace = moment(pick, pick.choice([0, 0, 1, 2, 3, 4, 5, 6]), now), pick.randbytes(16)
            span(trace, 2, f"tools/call {tool}", at, ms, **{
                "gateway.level": level, "gateway.wait_ms": wait, "gateway.cache": cache, "gateway.late": late}, **({} if result == "ok" else {"error.type": result}))
            if answer:
                operation, (provider, mode) = answer
                span(trace, 3, f"attempt {provider}", at, ms - wait, **{
                    "gateway.account": f"{provider}-main", "gateway.provider": provider, "gateway.operation": operation,
                    "gateway.cost_micro_usd": 1_000, "gateway.answered_as": mode or ""}, **({"gateway.mode": mode} if mode else {}))

        for operation, level, tool, answered in ANSWERED:
            for account, calls in answered.items():
                for _ in range(calls):
                    wait = pick.randint(200, 9_000) if pick.random() < 0.12 else 0
                    ms = wait + pick.randint(300, 4_000)
                    request(tool, level, ms, wait=wait, late=ms > 5_000, answer=(operation, account))
        for _ in range(180):
            request("web_search", "normal", 4, cache="hit")
        for result, times in [("busy", 20), ("invalid_input", 18), ("all_providers_failed", 9)]:
            for _ in range(times):
                request("web_search", "normal", 15_000 if result == "busy" else 30, result, "skipped")


def settings(text):
    """The levels of the example file, so that the shares look as in daily use, and long calls."""
    ended = (datetime.now() - timedelta(days=2)).strftime("%Y-%m-%d")
    levels = (ROOT / "config/gateway.example.toml").read_text().partition("\n[levels.")
    text = text.partition("\n[levels.")[0] + levels[1] + levels[2]
    text = re.sub(r'(\[accounts\.jina-main\]\nprovider = "jina"\nenabled = )true', r"\1false", text)
    text = re.sub(r"(attempt_timeout_ms|wait_ms) = 15000", r"\1 = 40000", text)
    text = re.sub(r"\nrunning = 20 ", f"\nrunning = {RUNNING} ", text)
    return re.sub(r'(period = "once", expires = )"[0-9-]+"', rf'\1"{ended}"', text)


def start(d, rows):
    """Starts a gateway with every state in its ledger.

    Fine: Firecrawl, Parallel and Keenable. Given once: Octen. Given once and ended: You.com. Resting: Exa.
    Nearly used up: Tavily. Used up: SerpApi. Off: Jina in the settings, Brave without a key. Stopped after a charged call: Bright Data.
    """
    d.write_config({p: k for p, k in MADE_UP_KEYS.items() if p != "brave"}, settings).start()
    fill(d.data / "gateway.sqlite", rows)
    fill_telemetry(d.data / "telemetry.sqlite")


def ask(d, tool, **arguments):
    try:
        d.call(tool, **arguments)
    except (OSError, AssertionError, ValueError, KeyError):
        pass


def busy(d, fake, wave):
    fake.release.clear()
    for n in range(CALLERS):
        threading.Thread(target=ask, args=(d, "web_search"), kwargs={"query": f"held {wave}-{n}"}, daemon=True).start()
    time.sleep(2)
    threading.Thread(target=ask, args=(d, "web_research"), kwargs={"question": f"demo {wave}", "depth": "quick"}, daemon=True).start()
    time.sleep(BUSY_SECONDS)
    fake.release.set()


def link(d):
    return subprocess.run([d.binary, "dashboard", "--print"], env={**d.env, "GATEWAY_PORT": str(d.port)},
                          capture_output=True, text=True, timeout=15, check=True).stdout.strip()


def main():
    options = argparse.ArgumentParser()
    options.add_argument("binary", nargs="?")
    options.add_argument("--rows", type=int, default=600)
    options = options.parse_args()
    for name in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(name, lambda *_: sys.exit(0))
    ANSWERS["/tavily/search"] = "provider_tavily/tests/fixtures/search.json"
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="gateway-demo-") as root, FakeProviders() as fake:
        binary = options.binary and Path(options.binary).resolve()
        if not binary:
            binary = Path(root) / "gatewayd"
            subprocess.run([ROOT / "scripts/b", "build", "gatewayd.main", "-o", binary], check=True, cwd=ROOT, stdout=sys.stderr)
        folder = Path(root).resolve() / "gateway"
        folder.mkdir(mode=0o700)
        fake.server.RequestHandlerClass = WithPages
        d = Daemon(binary, folder, fake.url)
        try:
            start(d, options.rows)
            print(f"Open within a minute: {link(d)}")
            env = " ".join(f"{k}={v}" for k, v in {**d.env, "GATEWAY_PORT": d.port}.items() if k != "PATH")
            print(f"For a new link: env {env} {d.binary} dashboard --print")
            print(f"Process {d.process.pid}. Ctrl-C stops it.", flush=True)
            wave = 0
            while d.process.poll() is None:
                busy(d, fake, wave)
                for _ in range(2):
                    ask(d, "web_search", query=f"demo {wave}")
                time.sleep(QUIET_SECONDS)
                wave += 1
        except KeyboardInterrupt:
            pass
        finally:
            d.kill()


if __name__ == "__main__":
    main()
