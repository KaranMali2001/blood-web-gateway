#!/usr/bin/env python3
"""Checks of the joined gateway, with the real binary and fake providers. Use: join_smoke.py BINARY [NAME ...]"""
import json
import re
import sys
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from daemon_client import MADE_UP_KEYS, PROVIDERS, Daemon, wait_for
from fake_providers import FakeProviders

LONGEST_STOP_S = 15


def one_missing_key_turns_off_only_that_provider(new, fake):
    keys = {p: k for p, k in MADE_UP_KEYS.items() if p != "brave"}
    d = new().write_config(keys).start()
    wait_for("Bright Data's own count", lambda: d.provider("brightdata")["on"])
    states = {p["provider"]: p for p in d.call("gateway_status")["providers"]}
    assert [name for name in PROVIDERS if not states[name]["on"]] == ["brave"]
    assert "no key" in states["brave"]["reason"]
    assert states["brightdata"]["quota"][0]["official_remaining"] == 4800


def no_secrets_file(new, fake):
    d = new().write_config().start()
    error = d.call("web_search", query="anything")["error"]
    assert error["code"] == "all_providers_failed" and len(error["skipped"]) == 9
    assert all("secrets.json" in why for why in error["skipped"])
    assert not fake.counts()


def bad_starts_are_refused(new, fake):
    d = new()
    d.config.mkdir(mode=0o700)
    assert d.exit_code() == 2 and "config/gateway.example.toml" in d.log_path.read_text()
    d = new().write_config(edit=lambda text: text.replace("workers = 16", "workers = 0"))
    assert d.exit_code() == 2 and "workers" in d.log_path.read_text()
    d = new().write_config(MADE_UP_KEYS)
    d.data.mkdir(mode=0o700)
    (d.data / "gateway.sqlite").write_bytes(b"not a database" * 100)
    (d.data / "gateway.sqlite").chmod(0o600)
    assert d.exit_code() == 1 and "database cannot be opened" in d.log_path.read_text()
    assert (d.data / "gateway.sqlite").read_bytes() == b"not a database" * 100


def test_mode_never_meets_real_folders_or_hosts(new, fake):
    d = new().write_config(MADE_UP_KEYS)
    for url in ["https://127.0.0.1:9", "http://example.com:80", "http://127.0.0.1", "http://127.0.0.1:9@example.com:80"]:
        d.env["GATEWAY_TEST_BASE_URL"] = url
        assert d.exit_code() == 2, url
    d.env["GATEWAY_TEST_BASE_URL"] = fake.url
    for name in ["GATEWAY_CONFIG_DIR", "GATEWAY_DATA_DIR"]:
        saved = d.env.pop(name)
        assert d.exit_code() == 2, name
        d.env[name] = saved


def links_are_checked(new, fake):
    d = new().write_config(MADE_UP_KEYS).start()
    for url in ["http://localhost/", "file:///etc/hosts", "http://a:b@example.com/", "http://192.168.1.1/"]:
        assert d.call("web_fetch", url=url)["error"]["code"] == "invalid_input", url
    signed = "https://example.com/a?X-Amz-Signature=abc"
    assert d.call("web_fetch", url=signed)["error"]["code"] == "invalid_input"
    assert d.call("web_fetch", url=signed, allow_sensitive_url=True)["provider"] == "tavily"


def search_then_cache_then_clear(new, fake):
    d = new().write_config(MADE_UP_KEYS).start()
    first = d.call("web_search", query="task groups")
    assert (first["provider"], first["from_cache"], first["cost_usd"]) == ("exa", False, 0.007)
    assert first["results"][0]["url"] == "https://docs.example.com/3/library/widget-task.html"
    second = d.call("web_search", query="task groups")
    assert (second["from_cache"], second["attempts"], second["cost_usd"]) == (True, [], 0)
    assert fake.counts()["/exa/search"] == 1 and d.used("exa") == 7_000
    assert json.loads(d.post("/admin/cache/clear", {"all": True})[1]) == {"cleared": 1}
    assert d.call("web_search", query="task groups")["from_cache"] is False
    assert fake.counts()["/exa/search"] == 2


def fallback_after_429(new, fake):
    d = new().write_config(MADE_UP_KEYS).start()
    answer = d.call("web_search", query="fail429")
    assert answer["provider"] == "octen" and answer["fallback_used"]
    assert [(a["provider"], a["error"]) for a in answer["attempts"]] == [("exa", "RateLimited"), ("octen", None)]
    assert d.used("exa") == 0


def slow_search(d, query="slow"):
    """Returns once Exa has the call and the ledger holds its estimate."""
    def ask():
        try:
            d.call("web_search", query=query)
        except (OSError, AssertionError, ValueError, KeyError):
            pass
    threading.Thread(target=ask, daemon=True).start()
    wait_for("the reservation", lambda: d.used("exa") > 0)


def kill_between_reserve_and_settle(new, fake):
    d = new().write_config(MADE_UP_KEYS).start()
    slow_search(d)
    wait_for("the provider call", lambda: fake.counts()["/exa/search"])
    held = d.used("exa")
    d.kill()
    d.start()
    quota = d.provider("exa")["quota"][0]
    assert quota["used"] == held and quota["estimated"]


def in_background(d, tool, **arguments):
    """The returned list gets the answer, or stays empty when the gateway ends first."""
    answers = []
    def ask():
        try:
            answers.append(d.call(tool, **arguments))
        except (OSError, AssertionError, ValueError, KeyError):
            pass
    threading.Thread(target=ask, daemon=True).start()
    return answers


def stop_during_a_provider_call(new, fake):
    d = new().write_config(MADE_UP_KEYS).start()
    wait_for("the last quota check", lambda: any(e["provider"] == "firecrawl" for e in d.events("quota_check")))
    slow_search(d)
    research = {"question": "task groups", "queries": ["pause first", "pause second"], "max_pages": 1, "idempotency_key": "k"}
    in_background(d, "web_research", **research)
    wait_for("the job's first search", lambda: fake.counts()["/exa/search"] == 2)
    falling_back = in_background(d, "web_search", query="pause fail429")
    wait_for("the third search", lambda: fake.counts()["/exa/search"] == 3)
    held, before = d.used("exa"), fake.counts()
    code, seconds = d.stop()
    print(f"     stop during a provider call took {seconds:.1f} s")
    assert code == 0 and seconds < LONGEST_STOP_S
    assert len(d.events("stopped")) == 1
    assert fake.counts() == before, fake.counts() - before
    assert "octen: the gateway is stopping" in falling_back[0]["error"]["skipped"], falling_back
    d.start()
    assert 0 < d.used("exa") <= held
    job = d.call("web_research", **research)
    assert job["status"] == "completed", job


def a_killed_paid_call_counts_toward_the_job_limit(new, fake):
    d = new().write_config(MADE_UP_KEYS, edit=lambda text: re.sub(r"(?m)^search = .*$", 'search = ["exa"]', text)).start()
    research = {"question": "task groups", "queries": ["pause first"], "max_cost_usd": 0.008, "idempotency_key": "k"}
    in_background(d, "web_research", **research)
    wait_for("the search", lambda: fake.counts()["/exa/search"])
    d.kill()
    d.start()
    job = d.call("web_research", **research)
    assert fake.counts()["/exa/search"] == 1 and d.used("exa") == 7_000
    assert job["status"] == "failed" and "max_cost_usd" in job["error"], job
    assert (job["result"]["cost_usd"], job["result"]["cost_exact"]) == (0.007, False), job


def a_limit_in_the_wrong_unit_turns_off_only_that_provider(new, fake):
    d = new().write_config(MADE_UP_KEYS, edit=lambda text: text.replace('unit = "token"', 'unit = "credit"')).start()
    wait_for("Bright Data's own count", lambda: d.provider("brightdata")["on"])
    states = {p["provider"]: p for p in d.call("gateway_status")["providers"]}
    assert [name for name in PROVIDERS if not states[name]["on"]] == ["jina"]
    assert "credit" in states["jina"]["reason"], states["jina"]
    skipped = d.call("web_search", query="q", provider="jina", mode="only")["error"]["skipped"]
    assert len(skipped) == 1 and states["jina"]["reason"] in skipped[0], skipped


def kill_during_a_job(new, fake):
    d = new().write_config(MADE_UP_KEYS).start()
    def ask():
        try:
            d.call("web_research", question="task groups", queries=["first", "slow second"], max_pages=1, idempotency_key="k")
        except OSError:
            pass
    threading.Thread(target=ask, daemon=True).start()
    wait_for("the second search", lambda: fake.counts()["/exa/search"] == 2)
    d.kill()
    d.start()
    job = d.call("web_research", question="task groups", queries=["first", "slow second"], max_pages=1, idempotency_key="k")
    assert job["status"] == "completed", job["status"]
    assert job["result"]["sources"][0]["quotes"]
    assert fake.counts()["/exa/search"] == 3


def a_restart_does_not_count_usage_twice(new, fake):
    d = new()
    usage = d.folder / "usage.jsonl"
    line = {"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "provider": "exa", "operation": "search", "unit": "usd", "amount": 0.5}
    usage.write_text(json.dumps(line) + "\nnot json\n")
    d.env["GATEWAY_USAGE_FILE"] = str(usage)
    d.write_config(MADE_UP_KEYS).start()
    assert d.used("exa") == 500_000
    assert d.events("usage_import")[0]["loaded"] == 1
    assert d.stop()[0] == 0
    d.start()
    assert d.used("exa") == 500_000
    d.stop()
    with usage.open("a") as file:
        file.write(json.dumps({**line, "amount": 0.25}) + "\n")
    d.start()
    assert d.used("exa") == 750_000 and d.provider("exa")["on"]
    d.stop()
    with usage.open("a") as file:
        file.write(json.dumps({**line, "amount": 9.25}) + "\n")
    d.start()
    exa = d.provider("exa")
    assert (exa["on"], exa["reason"]) == (False, "no quota left"), exa["reason"]
    d.stop()
    usage.write_bytes(b"\xff\xfe")
    assert d.exit_code() == 1


def no_key_or_token_in_logs_database_or_replies(new, fake):
    d = new().write_config(MADE_UP_KEYS).start()
    for name in PROVIDERS:
        d.call("web_search", query=f"fail429 {name}", provider=name, mode="only")
        d.call("web_fetch", url=f"https://example.com/{name}", provider=name, mode="only")
    d.call("web_crawl", url="https://example.com/", max_pages=2)
    # Jina's adapter knows only its own key, so the gateway must hide this one.
    echoed = d.call("web_search", query=f"before {MADE_UP_KEYS['exa']} after", provider="jina", mode="only")
    assert "before <REDACTED> after" in json.dumps(echoed).replace("%20", " ").replace("+", " ")
    d.call("gateway_status", refresh=True)
    d.stop()
    assert sum(fake.counts().values()) > 15
    assert d.places_with({**MADE_UP_KEYS, "token": d.token()}) == []


def one_slow_call_does_not_delay_ten_fast_ones(new, fake):
    d = new().write_config(MADE_UP_KEYS).start()
    slow_search(d)
    def timed(n):
        started = time.monotonic()
        assert d.call("web_search", query=f"fast {n}")["results"]
        return time.monotonic() - started
    with ThreadPoolExecutor(10) as pool:
        assert max(pool.map(timed, range(10))) < 2


CHECKS = [
    kill_during_a_job, stop_during_a_provider_call, one_missing_key_turns_off_only_that_provider, no_secrets_file,
    bad_starts_are_refused, test_mode_never_meets_real_folders_or_hosts, links_are_checked, search_then_cache_then_clear,
    fallback_after_429, kill_between_reserve_and_settle, a_restart_does_not_count_usage_twice,
    a_killed_paid_call_counts_toward_the_job_limit, a_limit_in_the_wrong_unit_turns_off_only_that_provider,
    no_key_or_token_in_logs_database_or_replies, one_slow_call_does_not_delay_ten_fast_ones,
]


def run(check, binary):
    started = []
    with tempfile.TemporaryDirectory(dir="/tmp") as root, FakeProviders() as fake:
        def new():
            folder = Path(root).resolve() / str(len(started))
            folder.mkdir(mode=0o700)
            started.append(Daemon(binary, folder, fake.url))
            return started[-1]
        try:
            check(new, fake)
            return None
        except Exception:
            return traceback.format_exc()
        finally:
            for d in started:
                d.kill()


def main(binary, names):
    checks = [c for c in CHECKS if not names or c.__name__ in names]
    bad = 0
    with ThreadPoolExecutor(4) as pool:
        for check, problem in zip(checks, pool.map(lambda c: run(c, binary), checks)):
            print(f"FAIL {check.__name__}\n{problem}" if problem else f"ok   {check.__name__}", flush=True)
            bad += bool(problem)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2:]))
