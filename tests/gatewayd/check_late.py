#!/usr/bin/env python3
"""Checks of results that arrive after the answer, through the real daemon and fake providers. Use: check_late.py BINARY [NAME ...]"""
import json
import sqlite3
import sys
import threading
import time
from contextlib import closing

import check_bridge
from check_bridge import META, content
from check_load import even, error_of, queue_of, size_of, timed
from daemon_client import MADE_UP_KEYS, Page, wait_for, with_levels

TASKS = {"extensions": {"io.modelcontextprotocol/tasks": {}}}
UNKNOWN = "0" * 32


def post(d, method, routing_name, capabilities=TASKS, **params):
    """One request over HTTP. Returns the status and the reply."""
    headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2026-07-28", "Mcp-Method": method}
    if routing_name is not None:
        headers["Mcp-Name"] = routing_name
    meta = {**META, "io.modelcontextprotocol/clientCapabilities": capabilities}
    status, text = d.post("/mcp", {"jsonrpc": "2.0", "id": 1, "method": method, "params": {**params, "_meta": meta}}, headers)
    return status, json.loads(text)


def search(d, query, capabilities=TASKS, **more):
    return post(d, "tools/call", "web_search", capabilities, name="web_search", arguments={"query": query, **more})[1]["result"]


def get(client, task):
    return client.ask("tasks/get", taskId=task)


def ended(client, task, seconds=30):
    def look():
        found = get(client, task)["result"]
        return found if found["status"] != "working" else None
    return wait_for("the end of a task", look, seconds)


def searches(fake):
    return sum(n for path, n in fake.counts().items() if path.endswith("search"))


def limited(new, running, room=100):
    return new().write_config(MADE_UP_KEYS, lambda text: with_levels(
        text.replace("running = 20 ", f"running = {running} ").replace("room = 100 ", f"room = {room} "), first=1, search=["exa", "octen", "parallel", "keenable"])).start()


def a_slow_call_becomes_a_task_with_the_normal_result(new, connect, fake):
    d = new().start()
    quick = search(d, "quick")
    assert quick["resultType"] == "complete" and json.loads(quick["content"][0]["text"])["results"], quick
    threading.Timer(8, fake.release.set).start()
    task, seconds = timed(lambda: search(d, "held one", details=True))
    assert task["resultType"] == "task" and task["status"] == "working" and 4.9 < seconds < 6, (seconds, task)
    assert task["pollIntervalMs"] == 1000 and task["ttlMs"] is None, task
    bridge = connect(d, capabilities=TASKS)
    done = ended(bridge, task["taskId"])
    assert done["status"] == "completed" and 3_600_000 + 7_500 < done["ttlMs"] < 3_600_000 + 11_000, done
    plain = search(d, "held one", {}, details=True)
    assert set(done["result"]) == set(plain) - {"resultType", "_meta"}, (set(done["result"]), set(plain))
    late, normal = json.loads(done["result"]["content"][0]["text"]), json.loads(plain["content"][0]["text"])
    assert late["results"] == normal["results"] and set(normal) - set(late) == {"from_cache"} and late["attempts"], (late, normal)
    assert d.stop()[0] == 0
    with closing(sqlite3.connect(d.data / "telemetry.sqlite")) as db:
        late = [json.loads(row[0])["gateway.late"] for row in db.execute("SELECT attributes FROM spans WHERE parent_id IS NULL ORDER BY start_ms")]
    assert late.count(True) == 1 and len(late) == 3, late


def a_client_without_tasks_or_a_gateway_with_them_off_waits(new, connect, fake):
    d, off = new().start(), new().write_config(MADE_UP_KEYS, lambda text: with_levels(text.replace("late_after_ms = 5000", "late_after_ms = 0"))).start()
    shown = [post(x, "server/discover", None)[1]["result"]["capabilities"].get("extensions") for x in (d, off)]
    assert shown == [TASKS["extensions"], None], shown
    assert post(off, "tasks/get", None, taskId=UNKNOWN)[1]["error"]["code"] == -32601
    old = connect(d, modern=False)
    hello = old.ask("initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo={"name": "check", "version": "1"})
    assert hello["result"]["capabilities"]["extensions"] == TASKS["extensions"], hello
    threading.Timer(7, fake.release.set).start()
    answers = [None] * 3
    asks = [lambda: search(d, "held a", {}), lambda: search(off, "held b"), lambda: old.tool("web_search", query="held c")()["result"]]

    def run(n):
        answers[n] = timed(asks[n])
    threads = [threading.Thread(target=run, args=(n,)) for n in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for answer, seconds in answers:
        assert json.loads(answer["content"][0]["text"])["results"] and seconds > 5.5, (seconds, answer)


def ten_calls_with_four_places_all_complete(new, connect, fake):
    d = limited(new, 4)
    bridge = connect(d, capabilities=TASKS)
    started = time.monotonic()
    first = [(ask()["result"], time.monotonic() - started) for ask in [bridge.tool("web_search", query=f"pause {n}") for n in range(10)]]
    normal = [r for r, _ in first if r["resultType"] == "complete"]
    tasks = [r["taskId"] for r, _ in first if r["resultType"] == "task"]
    assert (len(normal), len(tasks)) == (8, 2) and max(s for _, s in first) < 6, [(r["resultType"], s) for r, s in first]
    results = [json.loads(r["content"][0]["text"]) for r in normal + [ended(bridge, t)["result"] for t in tasks]]
    assert all(r["results"] for r in results) and searches(fake) == 10, results


def a_cancelled_waiting_call_reaches_no_provider(new, connect, fake):
    d = limited(new, 4)
    page, bridge = Page(d), connect(d, capabilities=TASKS)
    held = [bridge.tool("web_search", query=f"held {n}") for n in range(4)]
    wait_for("four running calls", lambda: searches(fake) == 4)
    waiting = bridge.tool("web_search", query="held waiting")()["result"]["taskId"]
    running = [ask()["result"]["taskId"] for ask in held]
    for task in (waiting, running[0]):
        assert bridge.ask("tasks/cancel", taskId=task)["result"]["resultType"] == "complete"
        assert get(bridge, task)["result"]["status"] == "cancelled"
    queue = wait_for("an empty line", lambda: (q := queue_of(page))["waiting_quick"] == 0 and q)
    assert queue["running"] == 4, queue
    fake.release.set()
    assert all(ended(bridge, t)["status"] == "completed" for t in running[1:])
    wait_for("free places", lambda: queue_of(page)["running"] == 0)
    assert searches(fake) == 4 and get(bridge, running[0])["result"]["status"] == "cancelled"
    assert d.stop()[0] == 0
    with closing(sqlite3.connect(d.data / "gateway.sqlite", timeout=10)) as db:
        states = dict(db.execute("SELECT status, count(*) FROM attempts GROUP BY status"))
    assert states == {"settled": 4}, states


def a_cancelled_joined_call_gives_its_room_back(new, connect, fake):
    d = limited(new, 4, room=4)
    bridge = connect(d, capabilities=TASKS)
    first = bridge.tool("web_search", query="held same")
    wait_for("the shared call", lambda: searches(fake) == 1)
    joined = bridge.tool("web_search", query="held same")
    others = [bridge.tool("web_search", query=f"held {n}") for n in range(2)]
    first, joined, *others = [ask()["result"]["taskId"] for ask in (first, joined, *others)]
    assert error_of(bridge.tool("web_search", query="one too many")())["code"] == "busy"
    bridge.ask("tasks/cancel", taskId=joined)
    wait_for("room for one more", lambda: content(bridge.tool("web_search", query="quick")()).get("results"), 3)
    assert get(bridge, first)["result"]["status"] == "working"
    fake.release.set()
    assert all(ended(bridge, t)["status"] == "completed" for t in (first, *others)) and searches(fake) == 4


def only_the_id_opens_a_task_and_a_restart_forgets_it(new, connect, fake):
    d = new().start()
    first = connect(d, capabilities=TASKS)
    task = first.tool("web_search", query="held one")()["result"]["taskId"]
    second = connect(d, capabilities=TASKS)
    assert get(second, task)["result"]["status"] == "working" and second.ask("tasks/update", taskId=task, inputResponses={})["result"]
    unknown = get(second, UNKNOWN)["error"]
    assert unknown["code"] == -32602, unknown
    assert post(d, "tasks/get", "web_search", taskId=task)[0] == 400
    assert post(d, "tasks/get", task, {}, taskId=task)[1]["error"]["code"] == -32021
    for method in ["tasks/list", "subscriptions/listen", "made/up"]:
        reply = post(d, method, None, notifications={})[1]
        assert reply["error"]["code"] == -32601, (method, reply)
    d.kill()
    d.start()
    (lost, seconds) = timed(lambda: get(first, task)["error"])
    assert lost == unknown and seconds < 2, (lost, seconds)
    old = connect(d).handshake()
    d.kill()
    d.start()
    assert "error" in get(old, task)


def research_arrives_late_and_can_be_cancelled(new, connect, fake):
    d = new().start()
    page, bridge = Page(d), connect(d, capabilities=TASKS)
    made, seconds = timed(bridge.tool("web_research", question="one", queries=["held one"], max_pages=1))
    task = made["result"]
    assert task["resultType"] == "task" and 4.9 < seconds < 6.5, (seconds, made)
    job_id = task["taskId"]
    assert job_id.startswith("job_") and job_id in task["statusMessage"], task
    assert get(bridge, task["taskId"])["result"]["statusMessage"] == task["statusMessage"]
    unwanted = bridge.tool("web_research", question="two", queries=["held two"], max_pages=1)()["result"]
    other = unwanted["taskId"]
    with closing(sqlite3.connect(d.data / "gateway.sqlite", timeout=10, isolation_level=None)) as db:
        db.execute("BEGIN IMMEDIATE")
        refused = bridge.ask("tasks/cancel", taskId=other)
        db.execute("ROLLBACK")
    assert refused["error"]["code"] == -32603 and get(bridge, other)["result"]["status"] == "working", refused
    bridge.ask("tasks/cancel", taskId=other)
    assert content(bridge.tool("web_job", job_id=other, action="status")())["cancel_requested"]
    fake.release.set()
    wait_for("the end of the job", lambda: content(bridge.tool("web_job", job_id=job_id, action="status")())["status"] == "completed")
    # Too late, so the task keeps its result.
    bridge.ask("tasks/cancel", taskId=job_id)
    done = ended(bridge, task["taskId"])
    job = content({"result": done["result"]})
    assert (job["job_id"], job["status"]) == (job_id, "completed") and job["result"], job
    same = content(bridge.tool("web_job", job_id=job_id, action="result")())
    assert same["result"] == job["result"], same
    assert get(bridge, unwanted["taskId"])["result"]["status"] == "cancelled"
    assert queue_of(page)["running"] == 0


def a_research_task_outlives_a_restart(new, connect, fake):
    d = new().start()
    bridge = connect(d, capabilities=TASKS)

    def research(name, **more):
        return bridge.tool("web_research", question=name, queries=[f"held {name} one", f"held {name} two"], max_pages=1, **more)
    asked = [research("kept", idempotency_key="k"), research("kept", idempotency_key="k"), research("early"), research("unwanted")]
    kept, same, early, unwanted = [ask()["result"]["taskId"] for ask in asked]
    assert kept == same and len({kept, early, unwanted}) == 3, (kept, same, early, unwanted)

    def over_http(method, task, **more):
        return post(d, method, task, taskId=task, **more)[1]

    def states(*tasks):
        found = [(over_http("tasks/get", t)["result"]["status"], get(bridge, t)["result"]["status"]) for t in tasks]
        assert all(a == b for a, b in found), found
        return [a for a, _ in found]
    bridge.ask("tasks/cancel", taskId=early)
    assert states(kept, early, unwanted) == ["working", "cancelled", "working"]
    assert d.stop()[0] == 0
    d.start()
    assert states(kept, early, unwanted) == ["working", "cancelled", "working"]
    assert over_http("tasks/update", kept, inputResponses={})["result"]
    assert over_http("tasks/cancel", unwanted)["result"] and states(unwanted) == ["cancelled"]
    assert over_http("tasks/cancel", "job_unknown")["error"] == get(bridge, UNKNOWN)["error"]
    fake.release.set()
    done = ended(bridge, kept)
    job = content(done)
    assert (done["status"], job["job_id"], job["status"]) == ("completed", kept, "completed") and job["result"]["sources"], done
    assert over_http("tasks/get", kept)["result"]["result"] == done["result"]
    assert content(bridge.tool("web_job", job_id=kept, action="result")()) == job

    def stopped():
        return [content(bridge.tool("web_job", job_id=t, action="status")())["status"] for t in (early, unwanted)] == ["cancelled"] * 2
    wait_for("the end of the cancelled jobs", stopped)
    assert states(early, unwanted) == ["cancelled"] * 2


def a_hundred_late_calls_all_arrive_and_still_count_as_open(new, connect, fake):
    d = even(new)
    bridge, other = connect(d, capabilities=TASKS), connect(d, capabilities=TASKS)
    print(f"     idle: daemon {size_of(d.process)}")
    asked = [bridge.tool("web_search", query=f"held {n}") for n in range(100)]
    wait_for("the running calls", lambda: searches(fake) == 20)
    print(f"     100 calls in their first 5 seconds: daemon {size_of(d.process)}")
    tasks = [ask()["result"] for ask in asked]
    assert all(t["resultType"] == "task" for t in tasks), [t for t in tasks if t["resultType"] != "task"][:2]
    slowest = max(timed(lambda: get(other, t["taskId"]))[1] for t in tasks)
    print(f"     100 late calls: daemon {size_of(d.process)}, bridge {size_of(bridge.process)}, slowest tasks/get {slowest * 1000:.0f} ms")
    assert slowest < 1 and error_of(other.tool("web_search", query="one too many")())["code"] == "busy"
    fake.release.set()
    found = [ended(other, t["taskId"]) for t in tasks]
    assert all(content({"result": f["result"]}).get("results") for f in found), found[:2]
    print(f"     100 kept results: daemon {size_of(d.process)}")


def a_stop_promises_nothing_and_ends_in_time(new, connect, fake):
    d = limited(new, 4)
    bridge = connect(d, capabilities=TASKS)
    tasks = [ask()["result"] for ask in [bridge.tool("web_search", query=f"held {n}") for n in range(6)]]
    assert all(t["resultType"] == "task" for t in tasks), tasks
    fresh = bridge.tool("web_search", query="held fresh")
    research = bridge.tool("web_research", question="one", queries=["held job"], max_pages=1)
    time.sleep(1)
    code, seconds = d.stop()
    print(f"     a stop with 4 running and 2 waiting late calls took {seconds:.1f} s")
    assert code == 0 and seconds < 15, (code, seconds)
    assert error_of(fresh())["code"] == "busy"
    assert content(research())["job_id"].startswith("job_")
    with closing(sqlite3.connect(d.data / "gateway.sqlite", timeout=10)) as db:
        states = dict(db.execute("SELECT status, count(*) FROM attempts GROUP BY status"))
    print(f"     attempts after the stop: {states}")
    d.start()
    assert all(get(bridge, t["taskId"])["error"]["code"] == -32602 for t in tasks)
    with closing(sqlite3.connect(d.data / "gateway.sqlite", timeout=10)) as db:
        assert "reserved" not in dict(db.execute("SELECT status, count(*) FROM attempts WHERE job_id IS NULL GROUP BY status"))


CHECKS = [
    a_slow_call_becomes_a_task_with_the_normal_result, a_client_without_tasks_or_a_gateway_with_them_off_waits,
    ten_calls_with_four_places_all_complete, a_cancelled_waiting_call_reaches_no_provider,
    a_cancelled_joined_call_gives_its_room_back,
    only_the_id_opens_a_task_and_a_restart_forgets_it, research_arrives_late_and_can_be_cancelled,
    a_research_task_outlives_a_restart,
    a_hundred_late_calls_all_arrive_and_still_count_as_open, a_stop_promises_nothing_and_ends_in_time,
]

if __name__ == "__main__":
    sys.exit(check_bridge.main(sys.argv[1], sys.argv[2:], CHECKS, lambda fake: fake))
