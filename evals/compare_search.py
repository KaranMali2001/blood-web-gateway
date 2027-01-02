#!/usr/bin/env python3
"""Compare sharp-search, the nine providers and optionally the gateway.

  compare_search.py run [--gateway TOKEN_FILE] [--gateway-url URL] [--only a,b]
                               30 searches and 20 page fetches, write runs/<id>/
  compare_search.py score <run>      relevance (needs judgements.json) and fetch measures
  compare_search.py check-run <run|latest>
  compare_search.py selftest         no network
  compare_search.py provider-test [--plan]
                               the V18 runs, at most $0.50 of dollar-priced free credit;
                               writes judge files, skips what the run folder already has
  compare_search.py tavily-later <run>
                               the Tavily balance reading ten minutes after run 7

--gateway adds the finished gateway as a provider (MCP over HTTP, default
http://127.0.0.1:43127/mcp). TOKEN_FILE holds its bearer token.
"""
import fcntl, ipaddress, json, math, random, re, socket, statistics as st, subprocess, sys, tempfile, threading, time
import urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
from import_keys import env_lines

N = 10
IMAGE = "ghcr.io/belluxx/sharp-search-mcp"
GATEWAY_URL = "http://127.0.0.1:43127/mcp"
SEARCH_BUDGET, FETCH_BUDGET = 30, 20
BRIGHTDATA_MIN_CREDITS = 500

# unit, cap, cap resets monthly, USD per unit (None: no confirmed price)
LIMITS = {
    "exa": ("usd", 10, True, 1), "octen": ("usd", 5, False, 1), "tavily": ("credit", 1000, True, 0.008),
    "brave": ("request", 1000, True, 0.005), "you": ("usd", 10, False, 1), "jina": ("token", 10_000_000, False, None),
    "serpapi": ("request", 250, True, None), "brightdata": ("request", 4500, True, 0.0015),
    "firecrawl": ("credit", 1000, True, None), "parallel": ("usd", 5, True, 1),
    "keenable": ("request", 100_000, True, 0.004),
}
HOURLY = {"serpapi": 50}
ESTIMATE = {
    ("exa", "search"): 0.008, ("exa", "fetch"): 0.001, ("octen", "search"): 0.001,
    ("tavily", "search"): 1, ("tavily", "fetch"): 1, ("brave", "search"): 1,
    ("you", "search"): 0.005, ("you", "fetch"): 0.0009, ("jina", "search"): 10000, ("jina", "fetch"): 50000,
    ("serpapi", "search"): 1, ("brightdata", "search"): 1, ("firecrawl", "search"): 2, ("firecrawl", "fetch"): 1,
    ("parallel", "search"): 0.001, ("parallel", "fetch"): 0.001, ("keenable", "search"): 1, ("keenable", "fetch"): 1,
}
# a provider's own setting under its own row name; the ledger and the caps stay with the provider
VARIANTS = {"exa_lite": "exa", "octen_dynamic": "octen"}
# seconds between call starts, calls in flight
PACE = {"exa": (0.15, 3), "octen": (0.15, 3), "tavily": (0.65, 3), "brave": (0.1, 3), "you": (0.15, 3),
        "jina": (0.65, 3), "serpapi": (0.5, 3), "brightdata": (0.2, 4), "firecrawl": (6.2, 1), "parallel": (0.15, 3),
        "keenable": (0.15, 3), "gateway": (0, 3)}
SEARCHERS = ["sharp-search", "exa", "octen", "tavily", "brave", "you", "jina", "serpapi", "brightdata",
             "firecrawl", "parallel", "keenable", "gateway"]
FETCHERS = ["tavily", "exa", "you", "firecrawl", "jina", "parallel", "keenable"]
BOILERPLATE = re.compile(r"cookie|subscribe|sign in|sign up|log ?in|privacy policy|terms of (use|service)|"
                         r"all rights reserved|skip to|table of contents|share (this|on)|newsletter|follow us", re.I)
SECRETS = set()


def main_checkout():
    r = subprocess.run(["git", "-C", str(HERE), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                       capture_output=True, text=True)
    return Path(r.stdout.strip()).parent if r.returncode == 0 else HERE.parent


def mask(text):
    for s in sorted(SECRETS, key=len, reverse=True):
        text = text.replace(s, "[key]").replace(quote(s, safe=""), "[key]")
    return text


def redact(text):
    return re.sub(r"(?i)(api_key=|bearer )[^&\s\"'\[]+", r"\1[key]", mask(text))


def load_keys(path):
    keys = {}
    for _, provider, key in env_lines(path.read_text(encoding="utf-8-sig")):
        if provider and key:
            keys[provider] = key
            SECRETS.add(key)
    return keys


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


OPENER = urllib.request.build_opener(NoRedirect)
LOOPBACK = urllib.request.build_opener(NoRedirect, urllib.request.ProxyHandler({}))


def http(url, headers=None, body=None, timeout=30, opener=OPENER):
    req = urllib.request.Request(url, None if body is None else json.dumps(body).encode(),
                                 {"User-Agent": "search-compare/1.0",
                                  **({} if body is None else {"Content-Type": "application/json"}), **(headers or {})})
    with opener.open(req, timeout=timeout) as r:
        return r.read().decode(errors="replace"), r.headers


def bearer(key):
    return {"Authorization": f"Bearer {key}"}


def row(title, url, snippet):
    return {"title": title or "", "url": url, "snippet": snippet or ""}


def page(text, title=None, age=None):
    return {"title": title or "", "text": text or ""} | ({"age": age} if age else {})


def parse_exa_search(d, h):
    return ([row(r.get("title"), r["url"], " ... ".join(r.get("highlights") or [])) for r in d["results"]],
            (d.get("costDollars") or {}).get("total", ESTIMATE["exa", "search"]))


def parse_exa_fetch(d, h):
    bad = [s for s in d.get("statuses") or [] if s.get("status") == "error"]
    cost = (d.get("costDollars") or {}).get("total", ESTIMATE["exa", "fetch"])
    if bad or not d.get("results"):
        raise Rejected(f"exa: {(bad[0].get('error') or {}).get('tag') if bad else 'no result'}", cost)
    r = d["results"][0]
    return page(r.get("text"), r.get("title"), ((d.get("statuses") or [{}])[0]).get("source")), cost


def parse_octen_search(d, h):
    if d.get("code") != 0:
        raise Rejected(f"octen code {d.get('code')}: {d.get('msg')}", 0)
    return [row(r.get("title"), r["url"], r.get("highlight")) for r in d["data"]["results"]], 0.001


def parse_tavily_search(d, h):
    return ([row(r.get("title"), r["url"], r.get("content")) for r in d["results"]],
            (d.get("usage") or {}).get("credits", 1))


def parse_tavily_fetch(d, h):
    if not d.get("results"):
        failed = d.get("failed_results") or [{}]
        raise Rejected(f"tavily: {failed[0].get('error', 'no result')}", 0)
    r = d["results"][0]
    return page(r.get("raw_content"), r.get("title")), max((d.get("usage") or {}).get("credits") or 0, 1)


def parse_brave_search(d, h):
    return ([row(r.get("title"), r["url"], " ".join([r.get("description") or "", *(r.get("extra_snippets") or [])]))
             for r in (d.get("web") or {}).get("results", [])], 1)


def you_cost(h, op):
    try:
        return float(json.loads(h["x-ydc-usage"])["estimated_cost_usd"])
    except (KeyError, TypeError, ValueError):
        return ESTIMATE["you", op]


def parse_you_search(d, h):
    return ([row(r.get("title"), r["url"], " ".join((r.get("contents") or {}).get("highlights")
                                                    or r.get("snippets") or []) or r.get("description"))
             for r in d["results"].get("web", [])], you_cost(h, "search"))


def parse_you_fetch(d, h):
    text = ((d.get("contents") or {}).get("full_page") or {}).get("markdown")
    return page(text, d.get("title"), "live"), you_cost(h, "fetch")


def parse_jina_search(d, h):
    tokens = ((d.get("meta") or {}).get("usage") or {}).get("tokens") or ESTIMATE["jina", "search"]
    return [row(r.get("title"), r["url"], r.get("description") or r.get("content")) for r in d["data"]], tokens


def parse_jina_fetch(d, h):
    data = d["data"]
    tokens = (data.get("usage") or (d.get("meta") or {}).get("usage") or {}).get("tokens")
    tokens = tokens or ESTIMATE["jina", "fetch"]
    failed = re.search(r"^Target URL returned error (\d+)", data.get("warning") or "", re.M)
    if (data.get("httpStatus") or 200) >= 400 or failed:
        raise Rejected(f"jina: target returned {failed[1] if failed else data['httpStatus']}", tokens)
    return page(data.get("content"), data.get("title")), tokens


def parse_serpapi_search(d, h):
    if d.get("error"):
        if "hasn't returned any results" in d["error"]:
            return [], 1
        raise Rejected(f"serpapi: {d['error']}", 1)
    return [row(r.get("title"), r["link"], r.get("snippet")) for r in d.get("organic_results", []) if r.get("link")], 1


def parse_brightdata_search(d, h):
    rows = [row(r.get("title"), r.get("link"), r.get("description")) for r in d.get("organic", [])]
    return [r for r in rows if r["url"] and "google.com/goto" not in r["url"]], 1


def parse_firecrawl_search(d, h):
    if not d.get("success"):
        raise Rejected(f"firecrawl: {d.get('error')}", 0)
    return ([row(r.get("title"), r["url"], r.get("description")) for r in (d.get("data") or {}).get("web", [])],
            d.get("creditsUsed", 2))


def parse_firecrawl_fetch(d, h):
    data = d.get("data") or {}
    meta = data.get("metadata") or {}
    cost = meta.get("creditsUsed", 1)
    if not d.get("success") or (meta.get("statusCode") or 200) >= 400:
        raise Rejected(f"firecrawl: {d.get('error') or meta.get('error') or meta.get('statusCode')}", cost)
    age = " ".join(filter(None, [meta.get("cacheState"), meta.get("cachedAt")]))
    return page(data.get("markdown"), meta.get("title"), age or None), cost


def parse_parallel_search(d, h):
    return ([row(r.get("title"), r["url"], " ".join(r.get("excerpts") or [])) for r in d["results"]],
            0.001 + 0.001 * max(len(d["results"]) - N, 0))


def parse_parallel_fetch(d, h):
    billed = 0.001 if d.get("usage") else 0
    if d.get("errors") or not d.get("results"):
        e = (d.get("errors") or [{}])[0]
        raise Rejected(f"parallel: {e.get('error_type', 'no result')} {e.get('http_status_code') or ''}", billed)
    r = d["results"][0]
    return page(r.get("full_content"), r.get("title")), billed


def parse_keenable_search(d, h):
    return ([row(r.get("title"), r["url"], r.get("snippet")) for r in d["results"]],
            (d.get("usage") or {}).get("credits", 1))


def parse_keenable_fetch(d, h):
    r = d["results"][0]
    if r.get("error"):
        raise Rejected(f"keenable: {r['error'].get('code') or r['error'].get('status')}", 0)
    spent = r.get("usage") or {}
    age = "live" if spent.get("sku") == "fetch.live" else "stale copy" if r.get("stale") else "cached, age unknown"
    return page(r.get("content"), r.get("title"), age), spent.get("credits", 1)


def search_request(p, q, key):
    if p in ("exa", "exa_lite"):
        return ("https://api.exa.ai/search", {"x-api-key": key},
                {"query": q, "type": "lite" if p == "exa_lite" else "auto", "numResults": N,
                 "contents": {"highlights": True}})
    if p == "octen":
        return "https://api.octen.ai/search", bearer(key), {"query": q, "count": N}
    if p == "octen_dynamic":
        return "https://api.octen.ai/search", bearer(key), {"query": q, "count": N, "result_type": "dynamic"}
    if p == "tavily":
        return ("https://api.tavily.com/search", bearer(key),
                {"query": q, "search_depth": "basic", "max_results": N, "include_usage": True})
    if p == "brave":
        params = {"q": q, "count": N, "text_decorations": "false", "result_filter": "web"}
        return ("https://api.search.brave.com/res/v1/web/search?" + urlencode(params),
                {"X-Subscription-Token": key, "Accept": "application/json"}, None)
    if p == "you":
        return "https://ydc-index.io/v1/search", {"X-API-Key": key}, {"query": q, "count": N}
    if p == "jina":
        return ("https://s.jina.ai/?" + urlencode({"q": q}),
                {**bearer(key), "Accept": "application/json", "X-Respond-With": "no-content"}, None)
    if p == "serpapi":
        return "https://serpapi.com/search.json?" + urlencode({"engine": "google", "q": q, "api_key": key}), {}, None
    if p == "brightdata":
        url = "https://www.google.com/search?" + urlencode({"q": q, "brd_json": 1})
        return "https://ub.api.brightdata.com/request", bearer(key), {"zone": "gateway_serp", "url": url, "format": "raw"}
    if p == "parallel":
        return ("https://api.parallel.ai/v1/search", {"x-api-key": key},
                {"search_queries": [q[:200]], "mode": "fast", "advanced_settings": {"max_results": N}})
    if p == "keenable":
        return ("https://api.keenable.ai/v1/search", {"X-API-Key": key},
                {"query": q, "mode": "pro", "max_results": N, "snippet_max_length": 1000, "disable_cards": True})
    return "https://api.firecrawl.dev/v2/search", bearer(key), {"query": q, "limit": N}


def fetch_request(p, url, key):
    if p == "exa":
        return "https://api.exa.ai/contents", {"x-api-key": key}, {"urls": [url], "text": True}
    if p == "tavily":
        return ("https://api.tavily.com/extract", bearer(key),
                {"urls": [url], "extract_depth": "basic", "format": "markdown", "include_usage": True})
    if p == "you":
        return ("https://ydc-index.io/v1/extract", {"X-API-Key": key},
                {"url": url, "full_page": {"extraction_formats": ["markdown"]}, "extraction_source": "fetch",
                 "parse_effort": "lite", "timeout": 45})
    if p == "jina":
        return ("https://r.jina.ai/",
                {**bearer(key), "Accept": "application/json", "X-Max-Tokens": "100000", "X-Retain-Images": "none"},
                {"url": url})
    if p == "parallel":
        return ("https://api.parallel.ai/v1/extract", {"x-api-key": key},
                {"urls": [url], "mode": "fast", "advanced_settings": {
                    "full_content": True, "excerpt_settings": {"max_chars_per_result": 1}}})
    if p == "keenable":
        return ("https://api.keenable.ai/v1/fetch", {"X-API-Key": key},
                {"urls": [url], "content": {"max_chars": 2_000_000}})
    return ("https://api.firecrawl.dev/v2/scrape", bearer(key),
            {"url": url, "formats": ["markdown"], "onlyMainContent": True, "maxAge": 21_600_000,
             "timeout": 45_000, "parsers": [{"type": "pdf", "maxPages": 10}]})


PARSERS = {(p, op): globals()[f"parse_{p}_{op}"] for p, op in ESTIMATE}


class Rejected(Exception):
    def __init__(self, message, amount):
        super().__init__(message)
        self.amount = amount


class Refused(Exception):
    pass


class Budget:
    """Refuses a call before it is made; every call that is made gets one usage line."""

    def __init__(self, usage_path, now=None):
        self.path = usage_path
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.lock = threading.Lock()
        self.calls, self.pending = {}, {}

    def history(self, provider):
        if not self.path.exists():
            return []
        lines = (json.loads(l) for l in self.path.read_text().splitlines() if l.strip())
        return [l for l in lines if l["provider"] == provider]

    def limit(self, provider, op):
        return SEARCH_BUDGET if op == "search" else FETCH_BUDGET

    def reserve(self, provider, op, estimate=None):
        with self.lock:
            limit = self.limit(provider, op)
            if self.calls.get((provider, op), 0) >= limit:
                raise Refused(f"run budget of {limit} {op} calls reached")
            if provider not in LIMITS:
                estimate = 0
            else:
                unit, cap, monthly, _ = LIMITS[provider]
                estimate = ESTIMATE[provider, op] if estimate is None else estimate
                now, past = self.now(), self.history(provider)
                used = sum(l["amount"] for l in past
                           if l["unit"] == unit and (not monthly or l["time"][:7] == now.strftime("%Y-%m")))
                if used + self.pending.get(provider, 0) + estimate > cap + 1e-9:
                    raise Refused(f"cap of {cap} {unit} reached")
                if provider in HOURLY:
                    since = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
                    recent = sum(l["amount"] for l in past if l["time"] >= since)
                    if recent + self.pending.get(provider, 0) + estimate > HOURLY[provider]:
                        raise Refused(f"{HOURLY[provider]} calls an hour reached")
            self.calls[provider, op] = self.calls.get((provider, op), 0) + 1
            self.pending[provider] = self.pending.get(provider, 0) + estimate
            return estimate

    def record(self, provider, op, estimate, amount):
        if provider not in LIMITS:
            return
        with self.lock:
            self.pending[provider] -= estimate
            line = {"time": self.now().strftime("%Y-%m-%dT%H:%M:%SZ"), "provider": provider, "operation": op,
                    "unit": LIMITS[provider][0], "amount": round(amount, 6)}
            self.append(line)

    def append(self, line):
        with self.path.open("a") as f:
            f.write(json.dumps(line) + "\n")


class Pace:
    def __init__(self, interval, in_flight):
        self.interval, self.slots = interval, threading.Semaphore(in_flight)
        self.lock, self.next = threading.Lock(), 0.0

    def __enter__(self):
        self.slots.acquire()
        with self.lock:
            wait = self.next - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self.next = time.monotonic() + self.interval

    def __exit__(self, *a):
        self.slots.release()


def call(budget, provider, op, i, fn, estimate=None):
    """fn() returns (value, amount in the provider's unit)."""
    base = VARIANTS.get(provider, provider)
    unit, price = (LIMITS[base][0], LIMITS[base][3]) if base in LIMITS else (None, 0 if base == "sharp-search" else None)
    value, amount, err, ms = None, 0, None, 0
    try:
        estimate = budget.reserve(base, op, estimate)
    except Refused as e:
        err = f"budget: {e}"
    else:
        t = time.time()
        try:
            value, amount = fn()
        except Rejected as e:
            amount, err = e.amount, str(e)
        except urllib.error.HTTPError as e:
            # 4xx means refused before billing; anything else may have been billed.
            amount = 0 if 400 <= e.code < 500 else estimate
            err = f"HTTP {e.code}: {redact(e.read().decode(errors='replace'))[:200]}"
        except Exception as e:
            amount, err = estimate, f"{type(e).__name__}: {e}"
        ms = round((time.time() - t) * 1000)
        budget.record(base, op, estimate, amount)
    out = {"provider": provider, "ms": ms, "error": redact(err) if err else None,
           "cost": None if price is None else amount * price, "amount": amount, "unit": unit}
    if op == "search":
        return out | {"q": i, "results": (value or [])[:N]}
    return out | {"page": i} | (value or page(""))


def api_call(provider, op, arg, key, timeout=None):
    url, headers, body = (search_request if op == "search" else fetch_request)(provider, arg, key)
    text, h = http(url, headers, body, timeout=timeout or (60 if op == "fetch" else 30))
    return PARSERS[VARIANTS.get(provider, provider), op](json.loads(text), h)


def brightdata_credits(key):
    try:
        d = json.loads(http("https://api.brightdata.com/trials/free_tier", bearer(key))[0])
        return d["left_credits"] if d["is_enabled"] else 0
    except Exception:
        return None


def brightdata_skip(key):
    left = brightdata_credits(key)
    if left is None:
        return "free tier credits could not be read"
    if left < BRIGHTDATA_MIN_CREDITS:
        return f"only {left} free credits left"


class Mcp:
    def result_of(self, msg):
        if "error" in msg:
            raise RuntimeError(str(msg["error"])[:200])
        return msg["result"]

    def start(self):
        res = self.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                       "clientInfo": {"name": "compare", "version": "0"}})
        self.notify("notifications/initialized")
        return res

    def tool(self, name, arguments):
        res = self.call("tools/call", {"name": name, "arguments": arguments})
        if res.get("isError"):
            raise RuntimeError(res["content"][0]["text"][:200])
        return res


class Sharp(Mcp):
    def __init__(self):
        self.p = subprocess.Popen(["docker", "run", "-i", "--rm", "--read-only", "--tmpfs", "/tmp", "--cap-drop", "ALL",
                                   "--security-opt", "no-new-privileges", "--memory", "512m", IMAGE],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.id = 0
        self.start()
        # The container starts its search backend after the handshake; don't time that.
        self.search("warm up")

    def send(self, msg):
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
        self.p.stdin.flush()

    def notify(self, method):
        self.send({"method": method})

    def call(self, method, params):
        self.id += 1
        self.send({"id": self.id, "method": method, "params": params})
        for line in self.p.stdout:
            if line.startswith("{"):
                d = json.loads(line)
                if d.get("id") == self.id:
                    return self.result_of(d)
        raise RuntimeError("sharp-search exited")

    def search(self, q):
        return parse_sharp(self.tool("search", {"query": q, "limit": N})["content"][0]["text"])

    def close(self):
        self.p.stdin.close()
        self.p.wait(timeout=20)


def parse_sharp(text):
    found = []
    for block in re.split(r"\n\n(?=\d+\. )", text):
        lines = [l.strip() for l in block.strip().split("\n")]
        if len(lines) > 1 and lines[1].startswith("http"):
            found.append(row(re.sub(r"^\d+\. ", "", lines[0]), lines[1], " ".join(lines[2:])))
    return found


class Gateway(Mcp):
    def __init__(self, url, token):
        if urlsplit(url).hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("the gateway URL must be loopback")
        self.url, self.id, self.lock = url, 0, threading.Lock()
        SECRETS.add(token)
        self.headers = {**bearer(token), "Accept": "application/json, text/event-stream"}
        self.headers["MCP-Protocol-Version"] = self.start()["protocolVersion"]

    def post(self, msg):
        text, h = http(self.url, self.headers, {"jsonrpc": "2.0", **msg}, timeout=60, opener=LOOPBACK)
        if h.get("Mcp-Session-Id"):
            self.headers["Mcp-Session-Id"] = h["Mcp-Session-Id"]
        return text, h

    def notify(self, method):
        self.post({"method": method})

    def call(self, method, params):
        with self.lock:
            self.id += 1
            rid = self.id
        text, h = self.post({"id": rid, "method": method, "params": params})
        if "text/event-stream" in (h.get("Content-Type") or ""):
            events = (json.loads(l[5:]) for l in text.splitlines() if l.startswith("data:") and l[5:].strip())
            return self.result_of(next(m for m in events if m.get("id") == rid))
        return self.result_of(json.loads(text))

    def search(self, q):
        return parse_gateway(self.tool("web_search", {"query": q, "num_results": N}))


def parse_gateway(res):
    d = res.get("structuredContent") or json.loads(res["content"][0]["text"])
    return [row(r.get("title"), r["url"], r.get("snippet")) for r in d["results"]]


def load_queries():
    rows = [l.split("\t") for l in (HERE / "queries.tsv").read_text().splitlines() if l.strip()]
    return [{"cat": r[0], "query": r[1], "expect": [d for d in r[2].split(",") if d] if len(r) > 2 else []} for r in rows]


def load_pages():
    rows = [l.split("\t") for l in (HERE / "fetch_pages.tsv").read_text().splitlines() if l.strip()]
    return [{"kind": r[0], "url": r[1], "keys": r[2:]} for r in rows]


def canon(url):
    u = urlsplit(url)
    return (u.hostname or "").removeprefix("www.") + u.path.rstrip("/") + (f"?{u.query}" if u.query else "")


def on_domain(url, domains):
    host = urlsplit(url).hostname or ""
    return any(host == d or host.endswith("." + d) for d in domains)


def plain(text):
    text = re.sub(r"!?\[((?:[^\[\]]|\[[^\]]*\])*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\\(\W)", r"\1", text)
    text = re.sub(r"\[\d+\]|<[^<>\n]{1,40}>|[*_`]", "", text)
    text = text.translate(str.maketrans("‘’“”", "''\"\""))
    return " ".join(re.sub(r"[^\w]+", " ", text.lower()).split())


def keys_found(text, keys):
    body = f" {plain(text)} "
    return sum(plain(k) in body for k in keys) / len(keys) if keys else 0


def junk_ratio(text):
    """Share of characters on lines that look like navigation or boilerplate."""
    junk = total = 0
    code = False
    for line in (l.strip() for l in text.splitlines()):
        if line.startswith("```"):
            code = not code
            continue
        if not line:
            continue
        total += len(line)
        if code or line.startswith(("#", "|")):
            continue
        outside = re.sub(r"!?\[[^\]]*\]\([^)]*\)|https?://\S+|[-*+>|\d.\s]", "", line)
        bare = plain(line)
        if (not outside or (len(bare.split()) < 4 and not line.endswith((".", ":", "?", "!")))
                or (len(line) < 200 and BOILERPLATE.search(line))):
            junk += len(line)
    return junk / total if total else 0


def fetch_ok(r):
    return not r["error"] and len(r["text"]) >= 200


def dump(path, data):
    path.write_text(mask(json.dumps(data, ensure_ascii=False, indent=1)))


def build_pool(queries, rows):
    rng, pool = random.Random(1), []
    for i, q in enumerate(queries):
        seen = {}
        for r in rows:
            if r["q"] == i:
                for x in r["results"]:
                    seen.setdefault(canon(x["url"]), x)
        items = list(seen.items())
        rng.shuffle(items)
        pool.append({"q": i, "query": q["query"],
                     "results": [{"id": f"{i}-{n}", "title": x["title"][:150], "url": x["url"], "snippet": x["snippet"][:400]}
                                 for n, (_, x) in enumerate(items)]})
    return pool


def execute(out, queries, pages, searchers, fetchers, budget, search_fn, fetch_fn, sharp=None):
    """One thread per provider and operation; each provider's calls share its pace."""
    paces = {}
    for p, (interval, in_flight) in PACE.items():
        paces[p] = {"search": Pace(interval, in_flight)}
        # Firecrawl limits each endpoint per minute but shares two browsers across them.
        paces[p]["fetch"] = Pace(interval, in_flight) if p == "firecrawl" else paces[p]["search"]

    def many(provider, op, items, fn):
        def one(i):
            with paces[provider][op]:
                return call(budget, provider, op, i, lambda: fn(provider, items[i]))
        with ThreadPoolExecutor(PACE[provider][1]) as ex:
            return list(ex.map(one, range(len(items))))

    def sharp_part(part):
        try:
            s = sharp()
        except Exception as e:
            message = f"sharp-search did not start: {type(e).__name__}: {e}"

            def fail():
                raise Rejected(message, 0)
            return [call(budget, "sharp-search", "search", i, fail) for i in part]
        try:
            return [call(budget, "sharp-search", "search", i, lambda: (s.search(queries[i]["query"]), 0)) for i in part]
        finally:
            s.close()

    qs, urls = [q["query"] for q in queries], [p["url"] for p in pages]
    with ThreadPoolExecutor(32) as ex:
        searches = [ex.submit(many, p, "search", qs, search_fn) for p in searchers if p != "sharp-search"]
        if "sharp-search" in searchers:
            searches += [ex.submit(sharp_part, range(len(qs))[k::2]) for k in (0, 1)]
        fetches = [ex.submit(many, p, "fetch", urls, fetch_fn) for p in fetchers]
        rows = [r for j in searches for r in j.result()]
        fetched = [r for j in fetches for r in j.result()]
    dump(out / "raw.json", {"queries": queries, "rows": rows, "meta": {"search": searchers, "fetch": fetchers}})
    dump(out / "pool.json", build_pool(queries, rows))
    dump(out / "fetch.json", {"pages": pages, "rows": fetched})


def run(args):
    opts = {"--gateway": None, "--gateway-url": GATEWAY_URL, "--only": None}
    while args:
        if args[0] not in opts or len(args) < 2:
            sys.exit(__doc__)
        opts[args[0]], args = args[1], args[2:]
    root = main_checkout()
    keys = load_keys(root / ".env")
    wanted = opts["--only"].split(",") if opts["--only"] else SEARCHERS
    if unknown := set(wanted) - set(SEARCHERS):
        sys.exit(f"unknown providers: {', '.join(sorted(unknown))}")
    searchers = [p for p in SEARCHERS if p in wanted and (p != "gateway" or opts["--gateway"])]
    skipped = {p: "no key in .env" for p in searchers if p in LIMITS and p not in keys}
    if "brightdata" in searchers and "brightdata" not in skipped:
        if reason := brightdata_skip(keys["brightdata"]):
            skipped["brightdata"] = reason
    gateway = None
    if "gateway" in searchers:
        try:
            gateway = Gateway(opts["--gateway-url"], Path(opts["--gateway"]).read_text().strip())
        except Exception as e:
            sys.exit(redact(f"gateway: {type(e).__name__}: {e}"))
    for name, reason in skipped.items():
        print(f"skipping {name}: {reason}")
    searchers = [p for p in searchers if p not in skipped]
    fetchers = [p for p in FETCHERS if p in searchers]

    usage = root / "evals" / "usage.jsonl"
    with usage.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("another comparison run is in progress")
        out = runs_dir() / time.strftime("%Y%m%d-%H%M%S")
        out.mkdir(parents=True)
        started = time.time()
        execute(out, load_queries(), load_pages(), searchers, fetchers, Budget(usage),
                lambda p, q: (gateway.search(q), 0) if p == "gateway" else api_call(p, "search", q, keys[p]),
                lambda p, u: api_call(p, "fetch", u, keys[p]), Sharp)
    meta = json.loads((out / "raw.json").read_text())
    meta["meta"]["skipped"] = skipped
    dump(out / "raw.json", meta)
    print(f"{out} in {round(time.time() - started)} s")
    report(out)


def total(rows):
    if any(r["cost"] is None for r in rows):
        return "no price"
    return round(sum(r["cost"] for r in rows), 3)


def percentiles(rows):
    ms = sorted(r["ms"] for r in rows) or [0]
    return {"p50_ms": round(st.median(ms)), "p95_ms": ms[min(len(ms) - 1, int(len(ms) * .95))]}


def show(name, line, rows):
    print(f"\n{name}\n  " + "\n  ".join(f"{k}: {v}" for k, v in line.items()))
    for e in sorted({r["error"] for r in rows if r["error"]}):
        print("  error:", e[:200])


def dcg(gains):
    return sum((2 ** v - 1) / math.log2(k + 2) for k, v in enumerate(gains))


def report(out):
    data = json.loads((out / "raw.json").read_text())
    queries, rows = data["queries"], data["rows"]
    judged = {}
    if (out / "judgements.json").exists():
        scores = json.loads((out / "judgements.json").read_text())
        for p in json.loads((out / "pool.json").read_text()):
            for x in p["results"]:
                if x["id"] in scores:
                    judged[p["q"], canon(x["url"])] = scores[x["id"]]
    print(f"{out.name}: {len(queries)} queries, top {N}, {len(judged)} judged results")
    for name in [*SEARCHERS, *VARIANTS]:
        mine = [r for r in rows if r["provider"] == name]
        if not mine:
            continue
        ok = [r for r in mine if not r["error"]]
        exp = [r for r in mine if queries[r["q"]]["expect"]]
        ranks = [next((k + 1 for k, x in enumerate(r["results"]) if on_domain(x["url"], queries[r["q"]]["expect"])), 0) for r in exp]
        line = {"errors": len(mine) - len(ok), "empty": sum(not r["results"] for r in ok),
                "avg_results": round(st.mean(len(r["results"]) for r in mine), 1),
                "official@3": f"{sum(0 < k <= 3 for k in ranks)}/{len(exp)}", "official@10": f"{sum(k > 0 for k in ranks)}/{len(exp)}",
                **percentiles(ok),
                "avg_chars": round(st.mean(sum(len(x["snippet"]) for x in r["results"]) for r in mine)),
                "usd": total(mine)}
        if mine[0].get("unit"):
            line["used"] = f"{round(sum(r['amount'] for r in mine), 4)} {mine[0]['unit']}"
        if judged:
            nd, p5, by = [], [], {}
            for r in mine:
                g, used = [], set()
                for x in r["results"]:
                    c = canon(x["url"])
                    g.append(0 if c in used else judged.get((r["q"], c), 0))
                    used.add(c)
                ideal = dcg(sorted((v for (q, _), v in judged.items() if q == r["q"]), reverse=True)[:N])
                if ideal:
                    nd.append(dcg(g) / ideal)
                    by.setdefault(queries[r["q"]]["cat"], []).append(nd[-1])
                p5.append(sum(v >= 2 for v in g[:5]) / 5)
            line |= {"nDCG@10": round(st.mean(nd), 3), "P@5": round(st.mean(p5), 3),
                     "nDCG by type": {k: round(st.mean(v), 2) for k, v in by.items()}}
        show(name, line, mine)
    if (out / "fetch.json").exists():
        report_fetch(json.loads((out / "fetch.json").read_text()))


def fetch_scores(pages, mine):
    ok = [r for r in mine if fetch_ok(r)]
    # Failed pages count as no key sentences; length, junk and time describe successful pages only.
    return {"success": f"{len(ok)}/{len(mine)}",
            "key_sentences": round(st.mean(keys_found(r["text"], pages[r["page"]]["keys"]) if fetch_ok(r) else 0
                                           for r in mine), 3),
            "avg_chars": round(st.mean(len(r["text"]) for r in ok)) if ok else 0,
            "junk_ratio": round(st.mean(junk_ratio(r["text"]) for r in ok), 3) if ok else None,
            **percentiles(ok), "usd": total(mine)}


def report_fetch(data):
    pages, rows = data["pages"], data["rows"]
    print(f"\npage fetch: {len(pages)} pages")
    for name in FETCHERS:
        mine = [r for r in rows if r["provider"] == name]
        if not mine:
            continue
        line = fetch_scores(pages, mine)
        line["used"] = f"{round(sum(r['amount'] for r in mine), 4)} {mine[0]['unit']}"
        line["key_sentences by page type"] = {
            k: round(st.mean(keys_found(r["text"], pages[r["page"]]["keys"]) for r in mine if pages[r["page"]]["kind"] == k), 2)
            for k in dict.fromkeys(p["kind"] for p in pages)}
        show(name, line, mine)


def check_run(out):
    problems = []
    try:
        data = json.loads((out / "raw.json").read_text())
        pool = json.loads((out / "pool.json").read_text())
    except (OSError, ValueError) as e:
        return [f"cannot read the run: {e}"]
    queries, rows = data["queries"], data["rows"]
    meta = data.get("meta")
    searchers = meta["search"] if meta else sorted({r["provider"] for r in rows})

    def complete(rows, provider, key, count, what):
        mine = [r for r in rows if r["provider"] == provider]
        if sorted(r[key] for r in mine) != list(range(count)):
            problems.append(f"{provider}: {len(mine)} {what} rows, expected one for each of {count}")
        if refused := sum((r["error"] or "").startswith("budget:") for r in mine):
            problems.append(f"{provider}: {refused} {what} calls refused by budget")
        if mine and all(r["error"] for r in mine):
            problems.append(f"{provider}: every {what} call failed: {mine[0]['error'][:120]}")

    if not queries or not searchers:
        problems.append("no queries or no providers")
    for p in searchers:
        complete(rows, p, "q", len(queries), "search")
    if [p["q"] for p in pool] != list(range(len(queries))):
        problems.append("pool.json does not cover every query")
    ids = [x["id"] for p in pool for x in p["results"]]
    if len(ids) != len(set(ids)):
        problems.append("pool.json has duplicate ids")
    # Runs from before page fetching have no meta and no fetch.json.
    if meta:
        try:
            fetch = json.loads((out / "fetch.json").read_text())
        except (OSError, ValueError) as e:
            return problems + [f"cannot read fetch.json: {e}"]
        for p in meta["fetch"]:
            complete(fetch["rows"], p, "page", len(fetch["pages"]), "fetch")
    return problems


# --- provider test (V18) ---

RECORDED = "20270101-061839"
USD_CAP = 0.50
SETUPS = ["parallel", "exa_lite", "octen_dynamic", "keenable", "brave", "you"]
PAGE_READERS = ["you", "keenable", "jina", "firecrawl", "parallel", "exa"]
# step, provider, operation, calls, most one call can cost in the provider's unit
PLAN = [
    ("1 search", "parallel", "search", 30, 0.001), ("1 search", "exa", "search", 30, 0.004),
    ("1 search", "octen", "search", 30, 0.001), ("1 search", "keenable", "search", 30, 1),
    ("1 search", "brave", "search", 30, 1), ("1 search", "you", "search", 30, 0.005),
    ("2 pages", "you", "fetch", 20, 0.0009), ("2 pages", "keenable", "fetch", 20, 1),
    ("2 pages", "jina", "fetch", 20, 100_000), ("2 pages", "firecrawl", "fetch", 20, 1),
    ("2 pages", "parallel", "fetch", 20, 0.001), ("2 pages", "exa", "fetch", 20, 0.001),
    # the higher amounts allow for page text being billed on top, which is what run 3 finds out
    ("3 Exa text, 10 results", "exa", "search", 1, 0.017), ("3 Exa text, 20 results", "exa", "search", 1, 0.037),
    ("5 extra snippets", "brave", "search", 1, 1), ("5 highlights", "you", "search", 1, 0.005),
    ("6 links and light", "brightdata", "search", 4, 1),
    ("7 page reads", "tavily", "fetch", 5, 0.2),
]


def plan_text():
    lines, usd, other = [], 0, {}
    for step, p, op, n, each in PLAN:
        unit, price = LIMITS[p][0], LIMITS[p][3]
        lines.append(f"  run {step:24} {p:10} {op:6} x{n:<3} up to {round(n * each, 4)} {unit}")
        if unit == "usd":
            usd += n * each
        else:
            other[p, unit, price] = other.get((p, unit, price), 0) + n * each
    lines.append(f"dollar-priced credit: at most ${usd:.3f} of ${USD_CAP:.2f}")
    lines.append("free allowances, counted in their own units: " + ", ".join(
        f"{p} {round(n, 1)} {unit}" + (f" (list ${n * price:.3f})" if price else "") for (p, unit, price), n in other.items()))
    return "\n".join(lines), usd


class TaskBudget(Budget):
    """Stops at the dollar cap and at the planned number of calls, over every start of the task."""

    def __init__(self, usage_path, now=None, cap=USD_CAP):
        super().__init__(usage_path, now)
        self.cap, self.usd_pending, self.open, self.gate = cap, 0, {}, threading.RLock()
        self.planned = {}
        for _, p, op, n, _ in PLAN:
            self.planned[p, op] = self.planned.get((p, op), 0) + n

    def mine(self):
        if not self.path.exists():
            return []
        lines = (json.loads(l) for l in self.path.read_text().splitlines() if l.strip())
        return [l for l in lines if l.get("task") == "V18"]

    def limit(self, provider, op):
        done = sum(l["provider"] == provider and l["operation"] == op for l in self.mine())
        left = self.planned.get((provider, op), 0) - done - self.open.get((provider, op), 0)
        return self.calls.get((provider, op), 0) + max(left, 0)

    def reserve(self, provider, op, estimate=None):
        usd = LIMITS[provider][0] == "usd"
        estimate = ESTIMATE[provider, op] if estimate is None else estimate
        with self.gate:
            if usd and sum(l["amount"] for l in self.mine() if l["unit"] == "usd") + self.usd_pending + estimate > self.cap + 1e-9:
                raise Refused(f"task cap of ${self.cap} reached")
            estimate = super().reserve(provider, op, estimate)
            self.usd_pending += estimate if usd else 0
            self.open[provider, op] = self.open.get((provider, op), 0) + 1
            return estimate

    def record(self, provider, op, estimate, amount):
        with self.gate:
            super().record(provider, op, estimate, amount)
            if LIMITS[provider][0] == "usd":
                self.usd_pending -= estimate
            self.open[provider, op] -= 1

    def append(self, line):
        super().append(line | {"task": "V18"})

    def balance_read(self, provider, op):
        with self.gate:
            self.append({"time": self.now().strftime("%Y-%m-%dT%H:%M:%SZ"), "provider": provider, "operation": op,
                         "unit": "request", "amount": 0})


def paced(budget, name, op, count, fn):
    """fn(i) returns (value, amount); the calls keep the provider's pace."""
    interval, in_flight = PACE[VARIANTS.get(name, name)]
    pace = Pace(interval, in_flight)

    def one(i):
        with pace:
            return call(budget, name, op, i, lambda: fn(i))
    with ThreadPoolExecutor(in_flight) as ex:
        return list(ex.map(one, range(count)))


def add_to_pool(queries, pool, rows):
    """New (query, page) pairs only, shuffled, with ids that say nothing about the provider."""
    rng, new = random.Random(18), []
    for i, q in enumerate(queries):
        known = {canon(x["url"]) for p in pool if p["q"] == i for x in p["results"]}
        seen = {}
        for r in rows:
            if r["q"] == i:
                for x in r["results"]:
                    if canon(x["url"]) not in known:
                        seen.setdefault(canon(x["url"]), []).append(x)
        # a random provider's snippet, so that none is judged on its wording every time
        items = [rng.choice(found) for found in seen.values()]
        rng.shuffle(items)
        new.append({"q": i, "query": q["query"],
                    "results": [{"id": f"{i}-n{n}", "title": x["title"][:150], "url": x["url"],
                                 "snippet": x["snippet"][:400]} for n, x in enumerate(items)]})
    merged = [{**p, "results": p["results"] + n["results"]} for p, n in zip(pool, new)]
    return merged, new


def write_judge_files(out, new):
    dump(out / "judge_in.json", new)
    for k in range(3):
        text = ""
        for q in new[k::3]:
            text += f"\n### QUERY: {q['query']}\n"
            for x in q["results"]:
                text += f"[{x['id']}] {x['title']} | {x['url'][:200]}\n    {' '.join(x['snippet'].split())}\n"
        (out / f"judge_part{k + 1}.txt").write_text(mask(text))


def run_searches(out, budget, keys):
    old = runs_dir() / RECORDED
    recorded = json.loads((old / "raw.json").read_text())
    queries = load_queries()
    if recorded["queries"] != queries:
        sys.exit("queries.tsv differs from the recorded run")
    with ThreadPoolExecutor(len(SETUPS)) as ex:
        jobs = [ex.submit(paced, budget, name, "search", len(queries),
                          lambda i, name=name: api_call(name, "search", queries[i]["query"],
                                                        keys[VARIANTS.get(name, name)])) for name in SETUPS]
        rows = [r for j in jobs for r in j.result()]
    before = sorted({r["provider"] for r in recorded["rows"]})
    dump(out / "raw.json", {"queries": queries, "rows": recorded["rows"] + rows,
                            "meta": {"search": before + SETUPS, "fetch": PAGE_READERS, "recorded": RECORDED}})
    pool, new = add_to_pool(queries, json.loads((old / "pool.json").read_text()), rows)
    dump(out / "pool.json", pool)
    write_judge_files(out, new)
    (out / "judgements.json").write_text((old / "judgements.json").read_text())


def run_pages(out, budget, keys):
    pages = load_pages()
    with ThreadPoolExecutor(len(PAGE_READERS)) as ex:
        jobs = [ex.submit(paced, budget, name, "fetch", len(pages),
                          lambda i, name=name: api_call(name, "fetch", pages[i]["url"], keys[name], timeout=45))
                for name in PAGE_READERS]
        rows = [r for j in jobs for r in j.result()]
    dump(out / "fetch.json", {"pages": pages, "rows": rows})


def public(url):
    u = urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        return False
    try:
        return all(ipaddress.ip_address(a[4][0]).is_global for a in socket.getaddrinfo(u.hostname, None))
    except (OSError, ValueError):
        return False


class PublicRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, newurl) if public(newurl) else None


class Visible(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hidden, self.parts = 0, []

    def handle_starttag(self, tag, attrs):
        self.hidden += tag in ("script", "style", "noscript", "template")

    def handle_endtag(self, tag):
        self.hidden -= tag in ("script", "style", "noscript", "template") and self.hidden > 0

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def live_page(url):
    """The page as it is now, read directly, with no provider and no key."""
    if not public(url):
        return None
    try:
        opener = urllib.request.build_opener(PublicRedirect)
        with opener.open(urllib.request.Request(url, headers={"User-Agent": "search-compare/1.0"}), timeout=20) as r:
            if "html" not in (r.headers.get("Content-Type") or ""):
                return None
            body = r.read(3_000_000).decode(errors="replace")
    except Exception:
        return None
    seen = Visible()
    seen.feed(body)
    return " ".join(seen.parts)


def sentences(text):
    text = plain_links(text)
    return [s for s in (plain(x) for x in re.split(r"\n|(?<=[.!?]) ", text)) if len(s) >= 60]


def plain_links(text):
    return re.sub(r"!?\[((?:[^\[\]]|\[[^\]]*\])*)\]\([^)]*\)", r"\1", text)


def share_in(found, text):
    body = re.sub(" ", "", plain(text))
    return round(sum(s.replace(" ", "") in body for s in found) / len(found), 3) if found else None


def run_exa_text(out, budget, keys):
    queries = load_queries()
    query = next(q["query"] for q in queries if q["cat"] == "fresh")
    replies, rows = {}, []
    for count, most in [(10, 0.017), (20, 0.037)]:
        def fn():
            text, _ = http("https://api.exa.ai/search", {"x-api-key": keys["exa"]},
                           {"query": query, "type": "auto", "numResults": count,
                            "contents": {"highlights": True, "text": True}}, timeout=45)
            d = json.loads(text)
            replies[count] = d
            return None, (d.get("costDollars") or {}).get("total", most)
        r = call(budget, "exa", "search", count, fn, estimate=most)
        d = replies.get(count) or {}
        rows.append({"asked": count, "got": len(d.get("results") or []), "costDollars": d.get("costDollars"),
                     "with_text": sum(bool(x.get("text")) for x in d.get("results") or []),
                     "ms": r["ms"], "error": r["error"]})
    dump(out / "exa_text.json", {"query": query, "calls": rows,
                                 "results": (replies.get(20) or replies.get(10) or {}).get("results") or []})
    compare_live(out)


def compare_live(out):
    d = json.loads((out / "exa_text.json").read_text())
    rows, hosts = [], set()
    for x in d["results"]:
        host = urlsplit(x["url"]).hostname
        if len(rows) == 5:
            break
        if host in hosts or len(x.get("text") or "") < 500:
            continue
        live = live_page(x["url"])
        if live is None or len(live) < 500:
            continue
        hosts.add(host)
        rows.append({"url": x["url"], "published": x.get("publishedDate"), "copy_chars": len(x["text"]),
                     "live_chars": len(live), "copy_sentences_in_live": share_in(sentences(x["text"]), live),
                     "live_sentences_in_copy": share_in(sentences(live), plain_links(x["text"])),
                     "copy": x["text"][:60_000], "live": live[:60_000]})
    dump(out / "live_compare.json", rows)


def run_extras(out, budget, keys):
    query = load_queries()[0]["query"]
    seen = {}

    def brave():
        url, headers, _ = search_request("brave", query, keys["brave"])
        d = json.loads(http(url + "&extra_snippets=true", headers)[0])
        results = (d.get("web") or {}).get("results", [])
        seen["brave"] = {"results": len(results), "with_extra_snippets": sum(bool(r.get("extra_snippets")) for r in results),
                         "extra_chars": sum(len(x) for r in results for x in r.get("extra_snippets") or [])}
        return None, 1

    def you():
        url, headers, body = search_request("you", query, keys["you"])
        text, h = http(url, headers, {**body, "extraction": {"extraction_mode": "highlights"}})
        results = json.loads(text)["results"].get("web", [])
        parts = [(r.get("contents") or {}).get("highlights") or [] for r in results]
        seen["you"] = {"results": len(results), "with_highlights": sum(bool(x) for x in parts),
                       "highlight_chars": sum(len(x) for part in parts for x in part), "usd": you_cost(h, "search")}
        return None, seen["you"]["usd"]

    errors = {name: call(budget, name, "search", 0, fn)["error"] for name, fn in [("brave", brave), ("you", you)]}
    dump(out / "extras.json", {"query": query, "errors": errors, **seen})


def run_brightdata(out, budget, keys):
    key = keys["brightdata"]
    if reason := brightdata_skip(key):
        dump(out / "brightdata.json", {"skipped": reason})
        return
    budget.balance_read("brightdata", "free_tier")
    before = brightdata_credits(key)
    firsts = {}
    for q in load_queries():
        firsts.setdefault(q["cat"], q["query"])
    picked = list(firsts.values())[:3]
    rows = []
    for mode, query in [("links", q) for q in picked] + [("light", picked[0])]:
        def fn():
            params = {"q": query, "brd_json": "parsed_light" if mode == "light" else 1}
            body = {"zone": "gateway_serp", "url": "https://www.google.com/search?" + urlencode(params), "format": "raw"}
            host = "ub.api.brightdata.com"
            if mode == "links":
                body["headers"], host = {"x-unblock-resolve-links": "10"}, "api.brightdata.com"
            text, h = http(f"https://{host}/request", bearer(key), body, timeout=90)
            status = h.get("x-brd-status-code")
            if status and not status.startswith("2"):
                raise Rejected(f"brightdata {status} {h.get('x-brd-error-code') or h.get('x-brd-err-code')}", 0)
            organic = json.loads(text).get("organic", [])
            links = [o.get("link") or "" for o in organic]
            entry.update(organic=len(links), goto=sum("google.com/goto" in l for l in links),
                         direct=sum(bool(l) and "google.com/goto" not in l for l in links),
                         links=links)
            return None, 1
        entry = {"mode": mode, "query": query}
        r = call(budget, "brightdata", "search", len(rows), fn)
        rows.append(entry | {"ms": r["ms"], "error": r["error"]})
    budget.balance_read("brightdata", "free_tier")
    dump(out / "brightdata.json", {"free_credits_before": before, "free_credits_after": brightdata_credits(key), "calls": rows})


def tavily_usage(budget, key):
    budget.balance_read("tavily", "usage")
    try:
        d = json.loads(http("https://api.tavily.com/usage", bearer(key))[0])
    except Exception as e:
        return {"time": time.time(), "error": redact(f"{type(e).__name__}: {e}")}
    return {"time": time.time(), "key_usage": d["key"].get("usage"), "key_extract_usage": d["key"].get("extract_usage"),
            "plan_usage": d["account"].get("plan_usage"), "plan_extract_usage": d["account"].get("extract_usage")}


def run_tavily(out, budget, keys):
    pages = load_pages()[:5]
    before = tavily_usage(budget, keys["tavily"])
    if "error" in before:
        dump(out / "tavily.json", {"before": before})
        return
    rows = []
    for i, p in enumerate(pages):
        def fn():
            url, headers, body = fetch_request("tavily", p["url"], keys["tavily"])
            d = json.loads(http(url, headers, body, timeout=45)[0])
            entry["reported_credits"] = (d.get("usage") or {}).get("credits")
            entry["read"] = len(d.get("results") or [])
            return None, 0.2 if entry["read"] else 0
        entry = {"url": p["url"]}
        r = call(budget, "tavily", "fetch", i, fn)
        rows.append(entry | {"ms": r["ms"], "error": r["error"]})
    dump(out / "tavily.json", {"before": before, "reads": rows, "after": tavily_usage(budget, keys["tavily"])})


def tavily_later(out):
    root = main_checkout()
    d = json.loads((out / "tavily.json").read_text())
    waited = time.time() - d["after"]["time"]
    if waited < 600:
        sys.exit(f"too early: {round(600 - waited)} s left")
    d["later"] = tavily_usage(TaskBudget(root / "evals" / "usage.jsonl"), load_keys(root / ".env")["tavily"])
    dump(out / "tavily.json", d)
    for when in ("before", "after", "later"):
        print(when, {k: v for k, v in d[when].items() if k != "time"})


def provider_test(args):
    text, usd = plan_text()
    print(text)
    if usd > USD_CAP:
        sys.exit("the estimate is over the cap; no call made")
    if args == ["--plan"]:
        return
    if args:
        sys.exit(__doc__)
    root = main_checkout()
    keys = load_keys(root / ".env")
    if missing := {p for _, p, _, _, _ in PLAN} - set(keys):
        sys.exit(f"no key for {', '.join(sorted(missing))}")
    usage = root / "evals" / "usage.jsonl"
    with usage.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("another comparison run is in progress")
        found = sorted(runs_dir().glob("*/v18"))
        out = found[-1].parent if found else runs_dir() / time.strftime("%Y%m%d-%H%M%S")
        out.mkdir(parents=True, exist_ok=True)
        (out / "v18").touch()
        budget = TaskBudget(usage)
        # Tavily first: its balance is read again ten minutes later
        for name, step in [("tavily", run_tavily), ("raw", run_searches), ("fetch", run_pages),
                           ("exa_text", run_exa_text), ("extras", run_extras), ("brightdata", run_brightdata)]:
            if (out / f"{name}.json").exists():
                print(f"{name}: already done")
                continue
            step(out, budget, keys)
            print(f"{name}: done", flush=True)
    spent = {}
    for l in budget.mine():
        spent[l["provider"], l["unit"]] = spent.get((l["provider"], l["unit"]), 0) + l["amount"]
    print("used:", ", ".join(f"{p} {round(a, 4)} {u}" for (p, u), a in sorted(spent.items()) if a))
    print(out)


def selftest():
    import io, unittest
    from email.message import Message
    fixtures = HERE / "fixtures"

    def saved(name):
        return json.loads((fixtures / f"{name}.json").read_text())

    class Tests(unittest.TestCase):
        def setUp(self):
            self.tmp = tempfile.TemporaryDirectory()
            self.dir = Path(self.tmp.name)
            self.usage = self.dir / "usage.jsonl"
            self.addCleanup(self.tmp.cleanup)
            self.addCleanup(SECRETS.clear)

        def line(self, provider, amount, unit, time="2027-01-01T00:00:00Z"):
            with self.usage.open("a") as f:
                f.write(json.dumps({"time": time, "provider": provider, "operation": "search",
                                    "unit": unit, "amount": amount}) + "\n")

        def budget(self):
            return Budget(self.usage, lambda: datetime(2027, 1, 15, 12, tzinfo=timezone.utc))

        def test_parsers(self):
            for (p, op), parse in PARSERS.items():
                with self.subTest(p=p, op=op):
                    f = saved(f"{p}_{op}")
                    value, amount = parse(f["body"], f.get("headers", {}))
                    self.assertGreater(amount, 0)
                    if op == "search":
                        self.assertTrue(value)
                        for r in value:
                            self.assertTrue(r["url"].startswith("http") and r["title"])
                        self.assertTrue(any(r["snippet"] for r in value))
                    else:
                        self.assertGreater(len(value["text"]), 50)

        def test_provider_errors(self):
            self.assertEqual(parse_serpapi_search({"error": "Google hasn't returned any results for this query."}, {}), ([], 1))
            for fn, body in [(parse_octen_search, {"code": 403, "msg": "no"}),
                             (parse_exa_fetch, {"statuses": [{"status": "error", "error": {"tag": "CRAWL"}}], "results": []}),
                             (parse_tavily_fetch, {"results": [], "failed_results": [{"error": "x"}]}),
                             (parse_firecrawl_fetch, {"success": True, "data": {"metadata": {"statusCode": 404}}})]:
                with self.assertRaises(Rejected):
                    fn(body, {})
            goto = {"organic": [{"title": "a", "link": "https://www.google.com/goto?url=x"}]}
            self.assertEqual(parse_brightdata_search(goto, {})[0], [])

        def test_sharp_and_gateway_replies(self):
            self.assertEqual(parse_sharp("1. One\n   https://a.com\n   text\n\n2. Two\n   https://b.com")[1]["url"],
                             "https://b.com")
            sent = []

            def fake(url, headers=None, body=None, timeout=30, opener=None):
                sent.append((dict(headers), body))
                h = Message()
                h["Mcp-Session-Id"] = "s1"
                if body["method"] == "notifications/initialized":
                    return "", h
                if body["method"] == "initialize":
                    result = {"protocolVersion": "2025-06-18"}
                else:
                    result = {"structuredContent": {"results": [{"title": "t", "url": "https://a.com", "snippet": "s"}]}}
                reply = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result})
                if body["method"] == "tools/call":
                    h["Content-Type"] = "text/event-stream"
                    reply = f"event: message\ndata: {reply}\n\n"
                return reply, h

            real = globals()["http"]
            globals()["http"] = fake
            try:
                self.assertEqual(Gateway(GATEWAY_URL, "tok-123456").search("q"), [row("t", "https://a.com", "s")])
                with self.assertRaises(ValueError):
                    Gateway("http://example.com/mcp", "tok-123456")
            finally:
                globals()["http"] = real
            self.assertEqual(sent[-1][0]["Mcp-Session-Id"], "s1")
            self.assertEqual(sent[-1][0]["Authorization"], "Bearer tok-123456")
            self.assertEqual(sent[-1][1]["params"]["name"], "web_search")

        def test_scoring(self):
            self.assertAlmostEqual(dcg([3, 0, 1]), 7 + 0 + 0.5)
            text = "## Title\nThe **quick** [brown](https://x.y/a) fox, jumps.[3]\n"
            self.assertEqual(keys_found(text, ["The quick brown fox jumps", "not there"]), 0.5)
            self.assertEqual(junk_ratio("A real sentence that says something useful."), 0)
            self.assertEqual(junk_ratio("- [Home](https://a.com)\nSign in"), 1)
            self.assertEqual(junk_ratio("```\nx\n```\n| a | b |"), 0)
            pages = [{"kind": "docs", "url": "u", "keys": ["alpha beta"]}] * 2
            good = {"page": 0, "error": None, "text": "alpha beta. " * 30, "ms": 10, "cost": 0.5}
            bad = {"page": 1, "error": "x", "text": "", "ms": 99, "cost": 0}
            s = fetch_scores(pages, [good, bad])
            self.assertEqual((s["success"], s["key_sentences"], s["p50_ms"], s["usd"]), ("1/2", 0.5, 10, 0.5))

        def test_run_budget(self):
            b, made = self.budget(), []
            for i in range(SEARCH_BUDGET + 5):
                r = call(b, "brave", "search", i, lambda: (made.append(1) or [], 1))
            self.assertEqual(len(made), SEARCH_BUDGET)
            self.assertTrue(r["error"].startswith("budget:"))
            self.assertEqual(len(self.usage.read_text().splitlines()), SEARCH_BUDGET)
            for i in range(FETCH_BUDGET):
                b.reserve("exa", "fetch")
            with self.assertRaises(Refused):
                b.reserve("exa", "fetch")

        def test_caps(self):
            self.line("brave", 999, "request")
            self.line("serpapi", 250, "request", "2026-12-31T00:00:00Z")
            self.line("you", 9.997, "usd", "2026-10-01T00:00:00Z")
            b = self.budget()
            b.reserve("brave", "search")
            with self.assertRaises(Refused):
                b.reserve("brave", "search")
            b.reserve("serpapi", "search")
            with self.assertRaises(Refused):
                b.reserve("you", "search")
            self.line("serpapi", 49, "request", "2027-01-15T11:30:00Z")
            with self.assertRaises(Refused):
                b.reserve("serpapi", "search")

        def test_failed_pages(self):
            for fn, body in [(parse_jina_fetch, {"data": {"warning": "Target URL returned error 404: Not Found"}}),
                             (parse_parallel_fetch, {"errors": [{"error_type": "http_error"}], "usage": []}),
                             (parse_keenable_fetch, {"results": [{"error": {"code": "not_found"}}]})]:
                with self.subTest(fn=fn.__name__), self.assertRaises(Rejected):
                    fn(body, {})

        def test_task_cap_holds_over_restarts(self):
            self.line("exa", 100, "usd")
            def spend(amount):
                return call(TaskBudget(self.usage, cap=0.01), "exa_lite", "search", 0,
                            lambda: ([], amount), estimate=amount)["error"]
            self.usage.unlink()
            self.assertIsNone(spend(0.007))
            self.assertIn("task cap", spend(0.004))
            lines = [json.loads(l) for l in self.usage.read_text().splitlines()]
            self.assertEqual([(l["provider"], l["task"]) for l in lines], [("exa", "V18")])

        def test_task_makes_only_the_planned_calls(self):
            made = []
            for _ in range(2):
                b = TaskBudget(self.usage)
                for i in range(4):
                    r = call(b, "tavily", "fetch", i, lambda: (made.append(1), 0.2))
            self.assertEqual(len(made), 5)
            self.assertTrue(r["error"].startswith("budget:"))
            self.assertLessEqual(plan_text()[1], USD_CAP)

        def test_judge_pool_hides_known_results_and_providers(self):
            queries = [{"query": "q"}]
            pool = [{"q": 0, "query": "q", "results": [row("t", "https://a.com/", "s") | {"id": "0-0"}]}]
            rows = [{"provider": p, "q": 0, "results": [row("t", "https://www.a.com", "s"), row("u", "https://b.com", p)]}
                    for p in ("parallel", "keenable")]
            merged, new = add_to_pool(queries, pool, rows)
            self.assertEqual([x["id"] for x in merged[0]["results"]], ["0-0", "0-n0"])
            self.assertEqual([sorted(x) for x in new[0]["results"]], [["id", "snippet", "title", "url"]])

        def test_brightdata_guard(self):
            real = globals()["brightdata_credits"]
            try:
                for left, skipped in [(None, True), (499, True), (500, False)]:
                    globals()["brightdata_credits"] = lambda key: left
                    self.assertEqual(bool(brightdata_skip("k")), skipped)
            finally:
                globals()["brightdata_credits"] = real

        def test_every_key_is_secret(self):
            env = self.dir / ".env"
            env.write_text("# x\nEXA_API_KEY=made-up-exa\nexport JINA_API_KEY='made-up-jina'\nBRAVE_API_KEY=\nOTHER=x\n")
            self.assertEqual(load_keys(env), {"exa": "made-up-exa", "jina": "made-up-jina"})
            self.assertEqual(SECRETS, {"made-up-exa", "made-up-jina"})

        def test_redaction(self):
            SECRETS.add("sk/secret+1")
            url = search_request("serpapi", "q", "sk/secret+1")[0]
            for text in [url, "echo sk/secret+1", "Bearer other-token", "?api_key=unknown&x=1"]:
                clean = redact(text)
                for leak in ["sk/secret+1", "sk%2Fsecret%2B1", "other-token", "unknown"]:
                    self.assertNotIn(leak, clean)

            def fail():
                raise urllib.error.HTTPError(url, 401, "no", Message(), io.BytesIO(b"bad key sk/secret+1"))
            r = call(self.budget(), "serpapi", "search", 0, fail)
            self.assertNotIn("secret", r["error"])
            self.assertEqual(r["amount"], 0)
            dump(self.dir / "x.json", {"a": "sk/secret+1"})
            self.assertNotIn("secret", (self.dir / "x.json").read_text())

        def test_fixtures_are_clean(self):
            for f in fixtures.glob("*.json"):
                self.assertNotRegex(f.read_text(), r"[\w.+-]+@[\w-]+\.[a-z]{2,}|api_key|Bearer [A-Za-z0-9]{8}|\bsk-|fc-[0-9a-f]{8}", f.name)

        def test_full_run_and_check(self):
            queries, pages = load_queries(), load_pages()
            self.assertEqual((len(queries), len(pages)), (SEARCH_BUDGET, FETCH_BUDGET))
            global PACE
            real, PACE = PACE, {p: (0, n) for p, (_, n) in PACE.items()}

            class FakeSharp:
                def search(self, q):
                    return [row("t", "https://a.com", "s")]

                def close(self):
                    pass
            try:
                execute(self.dir, queries, pages, SEARCHERS, FETCHERS, self.budget(),
                        lambda p, q: ([row("t", "https://a.com", "s")], ESTIMATE.get((p, "search"), 0)),
                        lambda p, u: (page("text " * 100), ESTIMATE[p, "fetch"]), FakeSharp)
            finally:
                PACE = real
            self.assertEqual(check_run(self.dir), [])
            lines = [json.loads(l) for l in self.usage.read_text().splitlines()]
            self.assertEqual(len(lines), 11 * SEARCH_BUDGET + 7 * FETCH_BUDGET)
            d = json.loads((self.dir / "raw.json").read_text())
            d["rows"].pop()
            dump(self.dir / "raw.json", d)
            self.assertTrue(check_run(self.dir))

    result = unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.loadTestsFromTestCase(Tests))
    sys.exit(not result.wasSuccessful())


def runs_dir():
    # ignored by git, so a worktree's runs would be lost with it
    return main_checkout() / "evals" / "runs"


def find_run(name):
    if name == "latest":
        found = sorted(p.name for p in runs_dir().iterdir() if p.is_dir())
        name = found[-1] if found else name
    return runs_dir() / name


if __name__ == "__main__":
    cmd, args = (sys.argv[1] if sys.argv[1:] else ""), sys.argv[2:]
    if cmd == "run":
        run(args)
    elif cmd == "provider-test":
        provider_test(args)
    elif cmd == "tavily-later" and len(args) == 1:
        tavily_later(find_run(args[0]))
    elif cmd == "score" and len(args) == 1:
        report(find_run(args[0]))
    elif cmd == "check-run" and len(args) == 1:
        problems = check_run(find_run(args[0]))
        print("\n".join(problems) or f"{find_run(args[0]).name}: complete")
        sys.exit(bool(problems))
    elif cmd == "selftest" and not args:
        selftest()
    else:
        sys.exit(__doc__)
