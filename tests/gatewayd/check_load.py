#!/usr/bin/env python3
"""Checks with many calls at once, through the real bridge and daemon and with fake providers. Use: check_load.py BINARY [NAME ...]"""
import json
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing

import check_bridge
from check_bridge import content
from daemon_client import MADE_UP_KEYS, Page, wait_for, with_levels

ROOM, RUNNING, LONGEST_STOP_S = 100, 20, 15
FAST = ["exa", "octen", "parallel", "keenable"]


def even(new):
    """Four providers that take turns, because one alone takes at most 8 calls at once."""
    return new().write_config(MADE_UP_KEYS, lambda text: with_levels(text, first=1, search=FAST)).start()


def error_of(reply):
    return content(reply).get("error", {})


def timed(ask):
    started = time.monotonic()
    found = ask()
    return found, time.monotonic() - started


def queue_of(page):
    return json.loads(page.data()[1])["queue"]


def size_of(process):
    lines = subprocess.run(["/bin/ps", "-M", "-p", str(process.pid)], capture_output=True, text=True).stdout.splitlines()
    kilobytes = subprocess.run(["/bin/ps", "-o", "rss=", "-p", str(process.pid)], capture_output=True, text=True).stdout
    return f"{len(lines) - 1} threads, {int(kilobytes) / 1024:.0f} MB"


def fifty_searches_from_one_client_are_all_answered(new, connect, fake):
    bridge = connect(even(new))
    replies, seconds = timed(lambda: [r() for r in [bridge.tool("web_search", query=f"brief {n}") for n in range(50)]])
    assert all(content(r).get("results") for r in replies), [error_of(r) for r in replies]
    assert seconds < 6, seconds


def a_full_gateway_refuses_one_call_and_still_answers_the_rest(new, connect, fake):
    d = even(new)
    page, first, second = Page(d), connect(d), connect(d)
    print(f"     idle: daemon {size_of(d.process)}, bridge {size_of(first.process)}")
    open_calls = [first.tool("web_search", query=f"held {n}") for n in range(80)]
    wait_for("80 open calls", lambda: queue_of(page)["running"] + queue_of(page)["waiting_quick"] == 80, 5)
    status, status_s = timed(first.tool("gateway_status"))
    queue, data_s = timed(lambda: queue_of(page))
    assert "result" in status and status_s < 1 and data_s < 1, (status_s, data_s)
    assert (queue["running"], queue["waiting_quick"], queue["limit"], queue["room"]) == (RUNNING, 80 - RUNNING, RUNNING, ROOM), queue
    open_calls += [second.tool("web_search", query=f"held {n}") for n in range(80, ROOM)]
    wait_for("a full room", lambda: queue_of(page)["waiting_quick"] == ROOM - RUNNING, 5)
    refused = error_of(second.tool("web_search", query="one too many")())
    assert refused["code"] == "busy" and refused["retry_after_s"] > 0, refused
    print(f"     {ROOM} calls: daemon {size_of(d.process)}, bridge with 80 {size_of(first.process)}")
    fake.release.set()
    wrong = [e for e in (error_of(ask()) for ask in open_calls) if e]
    assert not wrong, wrong


def a_call_without_a_place_hears_busy_after_15_seconds(new, connect, fake):
    d = new().write_config(MADE_UP_KEYS, lambda text: with_levels(text.replace("running = 20 ", "running = 4 "), first=1, search=FAST)).start()
    page, bridge = Page(d), connect(d)
    holding = [bridge.tool("web_search", query=f"held {n}") for n in range(4)]
    wait_for("4 running calls", lambda: queue_of(page)["running"] == 4, 5)
    reply, seconds = timed(bridge.tool("web_search", query="brief"))
    error = error_of(reply)
    assert error.get("code") == "busy" and error["retry_after_s"] > 0 and 14.9 < seconds < 17, (seconds, error)
    fake.release.set()
    assert all("error" not in content(ask()) for ask in holding)


def a_second_client_does_not_wait_behind_the_first(new, connect, fake):
    d = even(new)
    many, few = connect(d), connect(d)
    for n in range(40):
        many.tool("web_search", query=f"brief {n}")
    wait_for("the first calls", lambda: sum(fake.counts()[p] for p in fake.counts() if p.endswith("search")) >= RUNNING)
    asked = [few.tool("web_search", query=f"brief few {n}") for n in range(2)]
    assert all(content(ask())["results"] for ask in asked)
    assert len(many.lines) < 30, len(many.lines)


def a_stop_wakes_the_waiting_calls_and_leaves_nothing_reserved(new, connect, fake):
    d = even(new)
    page, bridge = Page(d), connect(d)
    asked = [bridge.tool("web_search", query=f"held {n}") for n in range(RUNNING + 30)]
    wait_for("30 waiting calls", lambda: queue_of(page)["waiting_quick"] == 30, 5)
    stopped = []
    stop = threading.Thread(target=lambda: stopped.append(d.stop()))
    started = time.monotonic()
    stop.start()
    wait_for("the answers of the waiting calls", lambda: len(bridge.lines) >= 30, 3)
    woken = [json.loads(line) for line in list(bridge.lines)[:30]]
    assert all(error_of(r)["code"] == "busy" and "restarting" in error_of(r)["message"] for r in woken), woken
    stop.join()
    code, seconds = stopped[0]
    print(f"     a stop with {RUNNING} running and 30 waiting calls took {seconds:.1f} s, the waiting ones were answered first")
    assert code == 0 and seconds < LONGEST_STOP_S and time.monotonic() - started < LONGEST_STOP_S, stopped
    d.start()
    with closing(sqlite3.connect(d.data / "gateway.sqlite", timeout=10)) as db:
        states = dict(db.execute("SELECT status, count(*) FROM attempts GROUP BY status"))
    assert states and "reserved" not in states, states
    assert len(asked) == RUNNING + 30


def research_finishes_under_constant_quick_load(new, connect, fake):
    d = even(new)
    page, bridge, done, waiting = Page(d), connect(d), threading.Event(), []

    def keep_asking(worker):
        n = 0
        while not done.is_set():
            bridge.tool("web_search", query=f"brief {worker} {n}")()
            n += 1
    threads = [threading.Thread(target=keep_asking, args=(n,), daemon=True) for n in range(2 * RUNNING)]
    for t in threads:
        t.start()
    wait_for("a line", lambda: queue_of(page)["waiting_quick"] >= 10)
    research = connect(d).tool("web_research", question="task groups", queries=["brief one", "brief two", "brief three"], max_pages=3)
    answer = threading.Thread(target=lambda: waiting.append(research()))
    answer.start()
    least = RUNNING
    while answer.is_alive():
        least = min(least, queue_of(page)["waiting_quick"])
        time.sleep(0.1)
    done.set()
    for t in threads:
        t.join()
    job = content(waiting[0])
    assert job["status"] == "completed" and job["result"]["sources"], job
    assert least > 0, "the quick line was empty for a moment"


def old_calls_get_a_clear_message_and_no_text_reaches_the_telemetry(new, connect, fake):
    d = even(new)
    bridge = connect(d)
    for field in ["provider", "mode", "fallback_policy", "fallback_providers"]:
        error = error_of(bridge.tool("web_search", query="q", **{field: "exa"})())
        assert (error["code"], error["field"]) == ("invalid_input", field) and "the gateway chooses the provider" in error["message"], error
    bridge.tool("zebra_tool")()
    answer = content(bridge.tool("web_search", query="zebra crossing", level="premium", details=True)())
    assert answer.get("level") == "premium", answer
    bridge.tool("web_search", query="q", country="zebra")()
    bridge.tool("web_search", query="q", zebra=1)()
    bridge.tool("web_fetch", url="https://example.com/zebra", find="zebra stripes")()
    assert d.stop()[0] == 0
    log = d.log_path.read_bytes()
    assert b"web_search" in log and b"zebra" not in log
    saved = b"".join(p.read_bytes() for p in d.data.glob("telemetry.sqlite*"))
    assert b"web_search" in saved and b"invalid_input" in saved and b"zebra" not in saved
    with closing(sqlite3.connect(d.data / "telemetry.sqlite")) as db:
        callers = {json.loads(row[0]).get("gateway.caller") for row in db.execute("SELECT attributes FROM spans WHERE parent_id IS NULL")}
    assert len(callers) == 1 and len(callers.pop()) == 32


CHECKS = [
    a_full_gateway_refuses_one_call_and_still_answers_the_rest, a_stop_wakes_the_waiting_calls_and_leaves_nothing_reserved,
    fifty_searches_from_one_client_are_all_answered, a_call_without_a_place_hears_busy_after_15_seconds,
    a_second_client_does_not_wait_behind_the_first,
    research_finishes_under_constant_quick_load, old_calls_get_a_clear_message_and_no_text_reaches_the_telemetry,
]

if __name__ == "__main__":
    sys.exit(check_bridge.main(sys.argv[1], sys.argv[2:], CHECKS, lambda fake: fake))
