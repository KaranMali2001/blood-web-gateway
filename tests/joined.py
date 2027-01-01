#!/usr/bin/env python3
"""Checks of the real binary with fake providers that apps/gatewayd/join_smoke.py does not have. Use: joined.py BINARY"""
import http.client
import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "apps/gatewayd"))

from daemon_client import MADE_UP_KEYS, PROVIDERS, Daemon, wait_for
from fake_providers import FakeProviders, Handler

CRAWL = "/firecrawl/v2/crawl"
FIXTURES = ROOT / "packages/provider_firecrawl/fixtures"


def crawl_server(fake):
    """Firecrawl as in its saved replies: one page, then `scraping` until `release` is set, then the last page."""
    asked, release = [], threading.Event()

    class WithCrawl(Handler):
        def answer(self):
            if not self.path.startswith(CRAWL):
                return super().answer()
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            call = f"{self.command} {self.path.removeprefix(CRAWL)}"
            asked.append(call)
            if call == "GET /0199-ab?skip=2" and not release.is_set():
                name = "crawl_scraping"
            else:
                name = {"POST ": "crawl_start", "GET /0199-ab": "crawl_page_next", "GET /0199-ab?skip=2": "crawl_completed"}[call]
            body = json.loads((FIXTURES / f"{name}.json").read_text())
            if name == "crawl_scraping":
                body["next"] = "https://api.firecrawl.dev/v2/crawl/0199-ab?skip=2"
            self.reply(200, body)

        do_GET = do_POST = do_DELETE = answer

    fake.server.RequestHandlerClass = WithCrawl
    return asked, release


def interrupted_crawl(new, fake, interrupt):
    asked, release = crawl_server(fake)
    d = new().write_config(MADE_UP_KEYS).start()
    wanted = {"url": "https://a.com/docs", "action": "crawl", "max_pages": 5, "idempotency_key": "k"}

    def ask():
        try:
            d.call("web_crawl", **wanted)
        except (OSError, AssertionError, ValueError, KeyError):
            pass
    threading.Thread(target=ask, daemon=True).start()
    wait_for("the poll after the first saved page", lambda: "GET /0199-ab?skip=2" in asked)
    held = d.used("firecrawl")
    interrupt(d)
    d.start()
    release.set()
    job = d.call("web_crawl", **wanted)
    assert job["status"] == "completed", job
    assert [p["url"] for p in job["result"]["pages"]] == ["https://a.com/docs", "https://a.com/docs/b"], job
    assert [asked.count(c) for c in ("POST ", "GET /0199-ab")] == [1, 1], asked
    # A call cut off by a crash keeps its estimate, once.
    assert held > 0 and d.used("firecrawl") == held


def kill_during_a_crawl(new, fake):
    interrupted_crawl(new, fake, lambda d: d.kill())


def stop_during_a_crawl(new, fake):
    def stop(d):
        assert d.stop()[0] == 0
    interrupted_crawl(new, fake, stop)


def one_broken_provider_block_turns_off_only_that_provider(new, fake):
    d = new().write_config(MADE_UP_KEYS, edit=lambda text: text.replace("cap = 5.0", "cap = -5.0")).start()
    wait_for("Bright Data's own count", lambda: d.provider("brightdata")["on"])
    states = {p["provider"]: p for p in d.call("gateway_status")["providers"]}
    assert [name for name in PROVIDERS if not states[name]["on"]] == ["octen"]
    assert "providers.octen.limits.0.cap" in states["octen"]["reason"]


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


def the_dashboard_answers_only_its_own_page(new, fake):
    page = Page(new().write_config(MADE_UP_KEYS).start())
    port = page.own.partition(":")[2]
    for headers, status in [
        ({}, 200), ({"Host": f"localhost:{port}", "Origin": f"http://localhost:{port}"}, 200),
        ({"Host": f"evil.example:{port}"}, 403), ({"Host": "127.0.0.1"}, 403),
        ({"Origin": "https://evil.example"}, 403), ({"Origin": "null"}, 403),
    ]:
        assert page.data(**headers)[0].status == status, headers
        assert page.ask("GET", "/dashboard", **headers)[0].status == status, headers
        assert page.ask("POST", "/dashboard/session", "{}", **headers)[0].status == (401 if status == 200 else 403), headers
    for reply in [page.data()[0], page.ask("GET", "/dashboard")[0], page.ask("GET", "/dashboard/data")[0]]:
        sent = [reply.getheader(n) for n in ("Cache-Control", "X-Content-Type-Options", "X-Frame-Options", "Referrer-Policy")]
        assert sent == ["no-store", "nosniff", "DENY", "no-referrer"], (reply.status, sent)
        assert not reply.getheader("Access-Control-Allow-Origin")
    policy = page.ask("GET", "/dashboard")[0].getheader("Content-Security-Policy")
    assert policy.startswith("default-src 'none'; connect-src 'self'; script-src 'sha256-") and "unsafe" not in policy


def the_dashboard_matches_the_ledger_and_holds_no_secret(new, fake):
    d = new()
    usage = d.folder / "usage.jsonl"
    usage.write_text(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "provider": "exa",
                                 "operation": "search", "unit": "usd", "amount": 0.5}) + "\n")
    d.env["GATEWAY_USAGE_FILE"] = str(usage)
    d.write_config(MADE_UP_KEYS).start()

    def cut_off():
        try:
            d.call("web_search", query="slow zebra")
        except (OSError, AssertionError, ValueError, KeyError):
            pass
    threading.Thread(target=cut_off, daemon=True).start()
    wait_for("the search to cut off", lambda: fake.counts()["/exa/search"])
    d.kill()
    d.start()
    for query in ["zebra crossing", "zebra crossing", "fail429 zebra"]:
        d.call("web_search", query=query)
    d.call("web_fetch", url="https://example.com/zebra-page")
    d.call("web_fetch", url="https://example.com/zebra-page", provider="jina", mode="only", refresh=True)
    d.call("web_crawl", url="https://example.com/zebra-page", action="crawl", max_pages=2)
    wait_for("the last quota check", lambda: any(e["provider"] == "firecrawl" for e in d.events("quota_check")))

    def ledger():
        with closing(sqlite3.connect(d.data / "gateway.sqlite", timeout=10)) as db:
            return {t: db.execute(f"SELECT * FROM {t}").fetchall()
                    for t in ("attempts", "attempt_usage", "jobs", "official_readings", "provider_state", "cache_lookups")}
    with closing(sqlite3.connect(d.data / "gateway.sqlite", timeout=10)) as db, db:
        db.execute("UPDATE jobs SET error = error || ?", (f" at https://example.com/zebra-page with {MADE_UP_KEYS['exa']}",))
    page = Page(d)
    before = fake.counts(), ledger()
    texts = [page.data(period)[1] for period in ("today", "7d", "30d")]
    assert (fake.counts(), ledger()) == before

    data = json.loads(texts[0])
    use = {u.pop("provider"): u for u in data["usage"]["providers"]}
    assert use["exa"] == {"calls": 3, "failed": 2, "cost_usd": 0.014, "exact": False, "imported_usd": 0.5}, use["exa"]
    assert (use["octen"]["calls"], use["octen"]["failed"], use["octen"]["imported_usd"]) == (1, 0, 0), use["octen"]
    exa = [(c["result"], c["in_job"]) for c in data["recent"] if c["provider"] == "exa"]
    assert exa == [("RateLimited", False), ("ok", False), ("cut off", False)], exa
    assert "exa" in next(c for c in data["recent"] if c["provider"] == "octen")["fallback_reason"]
    lookups = {c["operation"]: (c["hits"], c["misses"]) for c in data["cache"]["lookups"]}
    assert lookups["search"] == (1, 2), lookups
    assert "(link) with <REDACTED>" in data["jobs"]["list"][0]["error"], data["jobs"]
    assert data["providers"] == d.call("gateway_status")["providers"]
    assert data["health"]["cpu_seconds"] > 0 and data["health"]["memory_bytes"] > 1_000_000

    requests = {f"request {row[0]}": row[6] for row in before[1]["attempts"] if row[6]}
    assert requests
    hidden = {**MADE_UP_KEYS, **requests, "token": d.token(), "session key": page.key, "query or link": "zebra", "a link": "://"}
    assert [name for name, secret in hidden.items() if any(secret in text for text in texts)] == []


def the_total_quota_counts_only_what_can_be_used(new, fake):
    d = new()
    usage = d.folder / "usage.jsonl"
    usage.write_text(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "provider": "exa",
                                 "operation": "search", "unit": "usd", "amount": 0.48}) + "\n")
    d.env["GATEWAY_USAGE_FILE"] = str(usage)
    d.write_config({p: k for p, k in MADE_UP_KEYS.items() if p != "brave"}, lambda text: text
                   .replace("[providers.tavily]\nenabled = true", "[providers.tavily]\nenabled = false")
                   .replace('expires = "2027-04-01"', 'expires = "2026-12-01"')).start()
    wait_for("the last quota check", lambda: any(e["provider"] == "firecrawl" for e in d.events("quota_check")))
    now = int(time.time() * 1000)
    with closing(sqlite3.connect(d.data / "gateway.sqlite", timeout=10)) as db, db:
        for provider, left in [("serpapi", 245), ("brightdata", 100)]:
            db.execute("INSERT OR REPLACE INTO official_readings VALUES(?, 'request', ?, NULL, NULL, ?)", (provider, left, now))
        db.execute("INSERT OR REPLACE INTO provider_state VALUES('exa', 'search', 3, ?, 'rate_limited')", (now + 3_600_000,))
        db.execute("INSERT OR REPLACE INTO provider_state VALUES('firecrawl', 'search', 0, ?, 'auth_invalid')", (2**63 - 1,))

    data = json.loads(Page(d).data()[1])
    total = data["totals"]
    left = {p["provider"]: (p["cap_usd"], p["left_usd"], p["searches_left"]) for p in total["providers"]}
    assert left == {"exa": (10, 9.52, 1360), "octen": (5, 5, 5000), "you": (0, 0, 0), "jina": (0.5, 0.5, 1000),
                    "serpapi": (6.25, 6.125, 245), "brightdata": (6.75, 0.15, 100)}, left
    sums = [total[name] for name in ("cap_usd", "left_usd", "searches_left", "renewing_usd", "once_usd")]
    assert sums == [28.5, 21.295, 7705, 23, 5.5], sums
    off = {p["provider"]: p["reason"] for p in total["not_counted"]}
    assert off == {"tavily": "turned off in gateway.toml", "brave": "no key in secrets.json", "firecrawl": "key was rejected"}, off


def the_total_quota_leaves_out_what_the_router_refuses(new, fake):
    class NoCount(Handler):
        def answer(self):
            if not self.path.startswith("/brightdata/trials"):
                return super().answer()
            self.reply(500, {"error": "down"})

        do_GET = do_POST = do_DELETE = answer

    fake.server.RequestHandlerClass = NoCount
    d = new().write_config(MADE_UP_KEYS, lambda text: text.replace('expires = "2027-04-01"', 'expires = "2099-01-01"')).start()
    wait_for("the last quota check", lambda: any(e["provider"] == "firecrawl" for e in d.events("quota_check")))
    page, hour = Page(d), 3_600_000

    def refuse(*rows):
        now = int(time.time() * 1000)
        with closing(sqlite3.connect(d.data / "gateway.sqlite", timeout=10)) as db, db:
            for provider, operation, ms in rows:
                db.execute("INSERT OR REPLACE INTO provider_state VALUES(?, ?, 0, ?, 'quota_exhausted')", (provider, operation, now + ms))
        total = json.loads(page.data()[1])["totals"]
        return total, {p["provider"]: p["reason"] for p in total["not_counted"]}

    total, off = refuse(("exa", "search", hour), ("octen", "fetch", hour), ("you", "search", -hour),
                        *[("tavily", operation, hour) for operation in ("search", "fetch", "map", "crawl")])
    left = {p["provider"]: (p["cap_usd"], p["left_usd"], p["searches_left"]) for p in total["providers"]}
    assert off == {"tavily": "no quota left", "brightdata": "its own count could not be read"}, (off, left)
    assert left["exa"] == (10, 10, 0) and left["octen"] == (5, 5, 5000) and left["you"] == (10, 10, 2000), left
    assert [total[name] for name in ("cap_usd", "left_usd", "searches_left")] == [38.75, 38.75, 9750], total

    # A refused search after a good reading, which leaves the other operations alone.
    refuse(("brightdata", "search", hour), *[("brightdata", operation, -hour) for operation in ("fetch", "map", "crawl")])
    assert refuse()[1]["brightdata"] == "no quota left"


CHECKS = [
    kill_during_a_crawl, stop_during_a_crawl, one_broken_provider_block_turns_off_only_that_provider,
    the_dashboard_answers_only_its_own_page, the_dashboard_matches_the_ledger_and_holds_no_secret,
    the_total_quota_counts_only_what_can_be_used, the_total_quota_leaves_out_what_the_router_refuses,
]


def run(check, binary):
    started = []
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="gateway-joined-") as root, FakeProviders() as fake:
        def new():
            folder = Path(root).resolve() / str(len(started))
            folder.mkdir(mode=0o700)
            started.append(Daemon(binary, folder, fake.url))
            return started[-1]
        try:
            check(new, fake)
        except Exception:
            return traceback.format_exc()
        finally:
            for d in started:
                d.kill()


def main(binary):
    with ThreadPoolExecutor(len(CHECKS)) as pool:
        problems = list(pool.map(lambda c: run(c, binary), CHECKS))
    for check, problem in zip(CHECKS, problems):
        print(f"FAIL {check.__name__}\n{problem}" if problem else f"ok   {check.__name__}")
    return 1 if any(problems) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
