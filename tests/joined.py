#!/usr/bin/env python3
"""Checks of the real binary with fake providers that apps/gatewayd/join_smoke.py does not have. Use: joined.py BINARY"""
import json
import re
import sqlite3
import sys
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "apps/gatewayd"))

from daemon_client import MADE_UP_KEYS, PROVIDERS, Daemon, Page, wait_for, with_levels
from fake_providers import FakeProviders, Handler

CRAWL = "/firecrawl/v2/crawl"
FIXTURES = ROOT / "packages/provider_firecrawl/fixtures"


def crawl_server(fake):
    """Firecrawl as in its saved replies: one page, then `scraping` until `release` is set, then the last page."""
    asked, keys, release = [], set(), threading.Event()

    class WithCrawl(Handler):
        def answer(self):
            if not self.path.startswith(CRAWL):
                return super().answer()
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            call = f"{self.command} {self.path.removeprefix(CRAWL)}"
            asked.append(call)
            keys.add(self.headers.get("Authorization"))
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
    return asked, keys, release


def further_account(account, provider, limit):
    return f'\n[accounts.{account}]\nprovider = "{provider}"\nlimits = [{limit}]\n'


def interrupted_crawl(new, fake, interrupt):
    asked, keys, release = crawl_server(fake)
    second = further_account("firecrawl-2", "firecrawl", '{ unit = "credit", period = "month", cap = 100, usd_per_unit = 0.002 }')
    d = new().write_config(MADE_UP_KEYS | {"firecrawl-2": "made-up-second-firecrawl-key"},
                           lambda text: with_levels(text, crawl=["firecrawl-2"]) + second).start()
    wanted = {"url": "https://a.com/docs", "action": "crawl", "max_pages": 5, "idempotency_key": "k"}

    def ask():
        try:
            d.call("web_crawl", **wanted)
        except (OSError, AssertionError, ValueError, KeyError):
            pass
    threading.Thread(target=ask, daemon=True).start()
    wait_for("the poll after the first saved page", lambda: "GET /0199-ab?skip=2" in asked)
    held = d.used("firecrawl-2")
    interrupt(d)
    d.start()
    release.set()
    job = d.call("web_crawl", **wanted)
    assert job["status"] == "completed", job
    assert [p["url"] for p in job["result"]["pages"]] == ["https://a.com/docs", "https://a.com/docs/b"], job
    assert [asked.count(c) for c in ("POST ", "GET /0199-ab")] == [1, 1], asked
    # A call cut off by a crash keeps its estimate, once.
    assert held > 0 and d.used("firecrawl-2") == held
    assert keys == {"Bearer made-up-second-firecrawl-key"}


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
    assert "accounts.octen-main.limits.0.cap" in states["octen"]["reason"]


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
    signed_in = {"Authorization": f"Bearer {page.key}"}
    for headers, size, status in [
        ({}, 2, 401), (signed_in, 2, 403), (signed_in, 2_000, 413), ({**signed_in, "Origin": "https://evil.example"}, 2, 403),
    ]:
        assert page.ask("POST", "/dashboard/limit", "x" * size, **headers)[0].status == status, (size, status)
    policy = page.ask("GET", "/dashboard")[0].getheader("Content-Security-Policy")
    assert policy.startswith("default-src 'none'; connect-src 'self'; script-src 'sha256-") and "unsafe" not in policy


def limit_of(page):
    return json.loads(page.data()[1])["queue"]["limit"]


def the_dashboard_changes_only_the_number_of_calls_at_once(new, fake):
    d = new().write_config(MADE_UP_KEYS, lambda text: text.replace("running = 20 ", "running = 12 ")).start()
    page = Page(d)
    own = {"Origin": f"http://{page.own}", "Content-Type": "application/json", "Authorization": f"Bearer {page.key}"}

    def apply(body='{"running": 25}', drop=None, **changed):
        headers = {name: value for name, value in {**own, **changed}.items() if name != drop}
        return page.ask("POST", "/dashboard/limit", body, **headers)[0].status

    assert limit_of(page) == 12
    for status, asked in [
        (401, {"drop": "Authorization"}), (401, {"Authorization": f"Bearer {d.token()}"}),
        (403, {"drop": "Origin"}), (403, {"Origin": "https://evil.example"}), (403, {"Origin": "null"}), (403, {"Origin": f"http://localhost:{d.port}"}),
        (403, {"Host": f"evil.example:{d.port}", "Origin": f"http://evil.example:{d.port}"}),
        (415, {"drop": "Content-Type"}), (415, {"Content-Type": "application/x-www-form-urlencoded"}), (415, {"Content-Type": "text/plain"}),
        *[(400, {"body": body}) for body in (
            '{"running": 3}', '{"running": 41}', '{"running": "20"}', '{"running": 20.5}', '{"running": 20.0}', '{"running": 2e1}',
            '{"running": 20, "room": 50}', '{"running": 20, "running": 30}', '{"running": null}', '{}', '[20]', "20", "", "running=20")],
    ]:
        assert apply(**asked) == status, (status, asked.keys(), asked.get("body"))
    assert limit_of(page) == 12 and not d.events("limit_changed")

    assert apply() == 200 and limit_of(page) == 25
    assert [(e["old"], e["new"]) for e in d.events("limit_changed")] == [(12, 25)]
    with closing(sqlite3.connect(d.data / "gateway.sqlite", timeout=10)) as db, db:
        db.execute("CREATE TRIGGER full BEFORE UPDATE ON settings_changed BEGIN SELECT RAISE(ABORT, 'disk full'); END")
        db.execute("CREATE TRIGGER full_too BEFORE INSERT ON settings_changed BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    assert apply('{"running": 30}') == 500 and limit_of(page) == 25

    assert d.stop()[0] == 0
    d.start()
    assert limit_of(Page(d)) == 25


def a_lower_limit_cuts_no_call_off(new, fake):
    d = new().write_config(MADE_UP_KEYS, lambda text: with_levels(text, first=1, search=["exa", "octen", "parallel", "keenable"])).start()
    page = Page(d)

    def queue():
        return json.loads(page.data()[1])["queue"]

    with ThreadPoolExecutor(21) as pool:
        calls = [pool.submit(d.call, "web_search", query=f"held {n}") for n in range(20)]
        wait_for("20 running calls", lambda: queue()["running"] == 20)
        status = page.ask("POST", "/dashboard/limit", '{"running": 4}', Origin=f"http://{page.own}",
                          Authorization=f"Bearer {page.key}", **{"Content-Type": "application/json"})[0].status
        calls.append(pool.submit(d.call, "web_search", query="one more"))
        wait_for("the next call in the line", lambda: queue()["waiting_quick"] == 1)
        seen = queue()
        fake.release.set()
        answers = [c.result() for c in calls]
    assert (status, seen["running"], seen["limit"]) == (200, 20, 4), (status, seen)
    assert [a for a in answers if not a.get("results")] == []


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
    d.call("web_fetch", url="https://example.com/zebra-page", find="zebra stripes")
    d.call("web_crawl", url="https://example.com/zebra-page", action="crawl", max_pages=2)
    wait_for("the last quota check", lambda: any(e["provider"] == "keenable" for e in d.events("quota_check")))

    def ledger():
        with closing(sqlite3.connect(d.data / "gateway.sqlite", timeout=10)) as db:
            return {t: db.execute(f"SELECT * FROM {t}").fetchall()
                    for t in ("attempts", "attempt_usage", "jobs", "official_readings", "account_state", "cache_lookups")}

    def recorded():
        with closing(sqlite3.connect(d.data / "telemetry.sqlite", timeout=10)) as db:
            return db.execute("SELECT COUNT(*) FROM spans WHERE name = 'tools/call web_crawl'").fetchone()[0]
    wait_for("the record of the last call", recorded)
    with closing(sqlite3.connect(d.data / "gateway.sqlite", timeout=10)) as db, db:
        db.execute("UPDATE jobs SET error = error || ?", (f" at https://example.com/zebra-page with {MADE_UP_KEYS['exa']}",))
    page = Page(d)
    before = fake.counts(), ledger()
    wait_for("the first report", lambda: json.loads(page.data()[1])["today"])
    texts = [page.data(period)[1] for period in ("today", "7d", "30d")]
    assert (fake.counts(), ledger()) == before

    data = json.loads(texts[0])
    use = {u.pop("provider"): u for u in data["usage"]["providers"]}
    assert use["exa"] == {"calls": 3, "failed": 2, "cost_usd": 0.014, "exact": False, "imported_usd": 0.5}, use["exa"]
    assert (use["octen"]["calls"], use["octen"]["failed"], use["octen"]["imported_usd"]) == (1, 0, 0), use["octen"]
    exa = [(c["result"], c["in_job"]) for c in data["recent"] if c["provider"] == "exa"]
    assert exa == [("RateLimited", False), ("ok", False), ("cut off", False)], exa
    assert "exa" in next(c for c in data["recent"] if c["provider"] == "octen")["fallback_reason"]
    today = data["today"]
    # Three searches, a page and a crawl since the start.
    assert (today["calls"], today["cache_hits"], today["refused"], today["late"]) == (5, 1, 0, 0), today
    level = next(s for s in data["shares"] if (s["operation"], s["level"]) == ("search", "normal"))
    answered = {m["provider"]: m["answered"] for m in level["members"] if m["answered"]}
    assert (answered, level["others"]) == ({"exa": 1, "octen": 1}, 0), level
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
                   .replace('provider = "tavily"\nenabled = true', 'provider = "tavily"\nenabled = false')
                   .replace('expires = "2027-04-01"', 'expires = "2026-12-01"')).start()
    wait_for("the last quota check", lambda: any(e["provider"] == "keenable" for e in d.events("quota_check")))
    now = int(time.time() * 1000)
    with closing(sqlite3.connect(d.data / "gateway.sqlite", timeout=10)) as db, db:
        for account, left in [("serpapi-main", 245), ("brightdata-main", 100)]:
            db.execute("INSERT OR REPLACE INTO official_readings VALUES(?, 'request', ?, NULL, NULL, ?)", (account, left, now))
        db.execute("INSERT OR REPLACE INTO account_state VALUES('exa-main', 'search', 3, ?, 'rate_limited')", (now + 3_600_000,))
        db.execute("INSERT OR REPLACE INTO account_state VALUES('firecrawl-main', 'search', 0, ?, 'auth_invalid')", (2**63 - 1,))

    data = json.loads(Page(d).data()[1])
    total = data["totals"]
    left = {p["provider"]: (p["cap_usd"], p["left_usd"], p["searches_left"]) for p in total["providers"]}
    assert left == {"exa": (10, 9.52, 1360), "octen": (5, 5, 5000), "you": (0, 0, 0), "jina": (0.5, 0.5, 1000),
                    "serpapi": (6.25, 6.125, 245), "brightdata": (6.75, 0.15, 100),
                    "parallel": (4.5, 4.5, 4500), "keenable": (400, 400, 100_000)}, left
    groups = {g["name"]: (g["cap_usd"], g["left_usd"], [a["provider"] for a in g["accounts"]]) for g in total["groups"]}
    assert groups["premium"] == (14.5, 14.02, ["exa", "parallel"]), groups
    assert sum(cap for cap, _, _ in groups.values()) == 433 and sorted(sum((a for _, _, a in groups.values()), [])) == sorted(PROVIDERS), groups
    sums = [total[name] for name in ("cap_usd", "left_usd", "searches_left", "renewing_usd", "once_usd")]
    assert sums == [433, 425.795, 112_205, 427.5, 5.5], sums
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
    wait_for("the last quota check", lambda: any(e["provider"] == "keenable" for e in d.events("quota_check")))
    page, hour = Page(d), 3_600_000

    def refuse(*rows):
        now = int(time.time() * 1000)
        with closing(sqlite3.connect(d.data / "gateway.sqlite", timeout=10)) as db, db:
            for provider, operation, ms in rows:
                db.execute("INSERT OR REPLACE INTO account_state VALUES(?, ?, 0, ?, 'quota_exhausted')", (f"{provider}-main", operation, now + ms))
        total = json.loads(page.data()[1])["totals"]
        return total, {p["provider"]: p["reason"] for p in total["not_counted"]}

    total, off = refuse(("exa", "search", hour), ("octen", "fetch", hour), ("you", "search", -hour),
                        *[("tavily", operation, hour) for operation in ("search", "fetch", "map", "crawl")])
    left = {p["provider"]: (p["cap_usd"], p["left_usd"], p["searches_left"]) for p in total["providers"]}
    assert off == {"tavily": "no quota left", "brightdata": "its own count could not be read"}, (off, left)
    assert left["exa"] == (10, 10, 0) and left["octen"] == (5, 5, 5000) and left["you"] == (10, 10, 2000), left
    assert [total[name] for name in ("cap_usd", "left_usd", "searches_left")] == [443.25, 443.25, 114_100], total

    # A refused search after a good reading, which leaves the other operations alone.
    refuse(("brightdata", "search", hour), *[("brightdata", operation, -hour) for operation in ("fetch", "map", "crawl")])
    assert refuse()[1]["brightdata"] == "no quota left"


def page_texts_that_came_with_a_search_are_not_read_again(new, fake):
    line = "The widget group waits for every one of its widgets before the block ends."

    class WithTexts(Handler):
        def reply(self, status, body, headers=()):
            if self.path == "/exa/search" and status == 200:
                whole, cut = body["results"]
                whole["text"], cut["text"] = line, "a" * 100_000
            super().reply(status, body, headers)

    fake.server.RequestHandlerClass = WithTexts
    d = new().write_config(MADE_UP_KEYS, lambda text: with_levels(text, search=["exa"])).start()
    job = d.call("web_research", question="widget group", queries=["widget group"])
    assert job["status"] == "completed", job
    sources = {s["url"]: s for s in job["result"]["sources"]}
    whole = "https://docs.example.com/3/library/widget-task.html"
    assert sources[whole]["provider"] == "exa" and sources[whole]["quotes"][0]["text"] == line, job
    assert (fake.counts()["/exa/search"], fake.counts()["/tavily/extract"], fake.counts()["/exa/contents"]) == (1, 1, 0), fake.counts()
    page = d.call("web_fetch", url=whole, details=True)
    assert (page["provider"], page["age"], page["cost_usd"], page.get("attempts")) == ("exa", "unknown", 0, None), page
    assert fake.counts()["/tavily/extract"] == 1

    def caches():
        with closing(sqlite3.connect(d.data / "telemetry.sqlite", timeout=10)) as db:
            return [row[0] for row in db.execute("""SELECT json_extract(attributes, '$."gateway.cache"') FROM spans WHERE name = 'tools/call web_fetch'""")]
    wait_for("the record of the page read", caches)
    assert caches() == ["from_search"]


def first_form(text):
    """The settings file of version 1: blocks by provider, lists under [routing], no levels."""
    text = re.sub(r'\[accounts\.([a-z]+)-main\]\nprovider = "[a-z]+"', r"[providers.\1]", text).partition("\n[levels.")[0]
    return text.replace("[routing]\n", '[routing]\nsearch = ["exa", "octen"]\nfetch = ["tavily", "exa"]\n')


def make_version_2(new, path):
    """A database as version 1 of the gateway left it: 30 Firecrawl credits and $2 at Exa spent, and 200 searches left at SerpApi."""
    started = new().write_config(MADE_UP_KEYS).start()
    started.stop()
    source = (ROOT / "packages/store/schema.blood").read_text()
    now = int(time.time() * 1000)
    with closing(sqlite3.connect(started.data / "gateway.sqlite")) as done, closing(sqlite3.connect(path)) as db, db:
        for name in ("INITIAL", "CACHE_LOOKUPS"):
            db.executescript(re.search(rf'const {name}: str = r#"(.*?)"#', source, re.S)[1])
        db.execute(done.execute("SELECT sql FROM sqlite_master WHERE name = 'schema_migrations'").fetchone()[0])
        for row in done.execute("SELECT * FROM schema_migrations WHERE version < 3"):
            db.execute(f"INSERT INTO schema_migrations VALUES({','.join('?' * len(row))})", row)
        for number, (provider, unit, amount) in enumerate([("firecrawl", "credit", 30), ("exa", "micro_usd", 2_000_000)], 1):
            db.execute("INSERT INTO attempts(id, provider, operation, status, created_at_ms, closed_at_ms) VALUES(?, ?, 'search', 'settled', ?, ?)",
                       (number, provider, now, now))
            db.execute("INSERT INTO attempt_usage VALUES(?, ?, ?, ?, 1)", (number, unit, amount, amount))
        db.execute("INSERT INTO official_readings VALUES('serpapi', 'request', 200, NULL, NULL, ?)", (now,))
    path.chmod(0o600)


def version_1_settings_and_data_still_work(new, fake):
    d = new().write_config(MADE_UP_KEYS, first_form)
    assert "[providers.exa]" in (d.config / "gateway.toml").read_text() and "accounts." not in (d.config / "gateway.toml").read_text()
    d.data.mkdir(mode=0o700)
    make_version_2(new, d.data / "gateway.sqlite")
    d.start()
    quota = {name: d.provider(name)["quota"][0] for name in ("firecrawl", "exa", "serpapi")}
    assert {name: (q["used"], q["available"]) for name, q in quota.items()} == {
        "firecrawl": (30, 970), "exa": (2_000_000, 8_000_000), "serpapi": (0, 200)}, quota
    assert d.call("web_search", query="task groups")["results"]


def a_further_account_in_the_settings_takes_over_from_an_empty_one(new, fake):
    d = new()
    usage = d.folder / "usage.jsonl"
    usage.write_text(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "provider": "exa",
                                 "operation": "search", "unit": "usd", "amount": 10}) + "\n")
    d.env["GATEWAY_USAGE_FILE"] = str(usage)
    second = further_account("exa-2", "exa", '{ unit = "usd", period = "month", cap = 1.0, usd_per_unit = 1.0 }')
    d.write_config(MADE_UP_KEYS | {"exa-2": "made-up-second-exa-key"}, lambda text: with_levels(text, search=["exa", "exa-2", "octen"]) + second).start()
    answer = d.call("web_search", query="task groups", details=True)
    assert (answer["provider"], answer["skipped"]) == ("exa", ["exa: no quota left"]), answer
    assert d.used("exa") == 10_000_000 and d.used("exa-2") == 7_000
    assert [p.get("account") for p in d.call("gateway_status")["providers"] if p["provider"] == "exa"] == [None, "exa-2"]


def a_paid_reply_still_blocks_its_account_after_a_restart(new, fake):
    class Paid(Handler):
        def answer(self):
            if self.path != "/keenable/v1/search":
                return super().answer()
            with self.server.lock:
                self.server.seen[self.path] += 1
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            body = json.loads((ROOT / "packages/provider_keenable/fixtures/search.json").read_text())
            self.reply(200, {**body, "usage": {"sku": "search.pro", "credits": 1, "paid": True}})

        do_GET = do_POST = do_DELETE = answer

    fake.server.RequestHandlerClass = Paid
    d = new().write_config(MADE_UP_KEYS, lambda text: with_levels(text, search=["keenable", "exa"])).start()
    assert d.call("web_search", query="first")["provider"] == "keenable"
    assert [e["account"] for e in d.events("stopped_after_charge")] == ["keenable-main"]
    now = int(time.time() * 1000)
    with closing(sqlite3.connect(d.data / "gateway.sqlite", timeout=10)) as db, db:
        db.execute("INSERT INTO account_state VALUES('exa-main', 'search', 0, ?, 'quota_exhausted')", (now + 3_600_000,))
        db.execute("INSERT INTO settings_changed VALUES('paid_until.brightdata-main', ?, ?)", (str(now + 3_600_000), now))
    assert d.stop()[0] == 0
    d.start()
    answer = d.call("web_search", query="second", details=True)
    assert (answer["provider"], answer["skipped"]) == ("exa", ["keenable: stopped after a charged call"]), answer
    assert fake.counts()["/keenable/v1/search"] == 1
    # A good reading turns Bright Data on, but not over such a block.
    wait_for("Bright Data's own count", lambda: d.provider("brightdata")["quota"][0]["official_remaining"])
    wait_for("the second quota check", lambda: sum(e["provider"] == "keenable" for e in d.events("quota_check")) == 2)
    blocked = {p["provider"]: p for p in json.loads(Page(d).data()[1])["totals"]["not_counted"]}
    for name in ("brightdata", "keenable"):
        assert d.provider(name)["reason"] == blocked[name]["reason"] == "stopped after a charged call", blocked
        assert blocked[name]["until_ms"] > now, blocked


CHECKS = [
    version_1_settings_and_data_still_work, a_further_account_in_the_settings_takes_over_from_an_empty_one,
    a_paid_reply_still_blocks_its_account_after_a_restart,
    kill_during_a_crawl, stop_during_a_crawl, one_broken_provider_block_turns_off_only_that_provider,
    the_dashboard_changes_only_the_number_of_calls_at_once, a_lower_limit_cuts_no_call_off,
    the_dashboard_answers_only_its_own_page, the_dashboard_matches_the_ledger_and_holds_no_secret,
    the_total_quota_counts_only_what_can_be_used, the_total_quota_leaves_out_what_the_router_refuses,
    page_texts_that_came_with_a_search_are_not_read_again,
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
