#!/usr/bin/env python3
"""Compare sharp-search, the nine providers and optionally the gateway.

  compare_search.py run [--gateway TOKEN_FILE] [--gateway-url URL] [--only a,b]
                               30 searches and 20 page fetches, write runs/<id>/
  compare_search.py score <run>      relevance (needs judgements.json) and fetch measures
  compare_search.py check-run <run|latest>
  compare_search.py selftest         no network

--gateway adds the finished gateway as a provider (MCP over HTTP, default
http://127.0.0.1:43127/mcp). TOKEN_FILE holds its bearer token.
"""
import fcntl, json, math, random, re, statistics as st, subprocess, sys, tempfile, threading, time
import urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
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
    "firecrawl": ("credit", 1000, True, None),
}
HOURLY = {"serpapi": 50}
ESTIMATE = {
    ("exa", "search"): 0.008, ("exa", "fetch"): 0.001, ("octen", "search"): 0.001,
    ("tavily", "search"): 1, ("tavily", "fetch"): 1, ("brave", "search"): 1,
    ("you", "search"): 0.005, ("you", "fetch"): 0.0009, ("jina", "search"): 10000, ("jina", "fetch"): 50000,
    ("serpapi", "search"): 1, ("brightdata", "search"): 1, ("firecrawl", "search"): 2, ("firecrawl", "fetch"): 1,
}
# seconds between call starts, calls in flight
PACE = {"exa": (0.15, 3), "octen": (0.15, 3), "tavily": (0.65, 3), "brave": (0.1, 3), "you": (0.15, 3),
        "jina": (0.65, 3), "serpapi": (0.5, 3), "brightdata": (0.2, 4), "firecrawl": (6.2, 1), "gateway": (0, 3)}
SEARCHERS = ["sharp-search", "exa", "octen", "tavily", "brave", "you", "jina", "serpapi", "brightdata",
             "firecrawl", "gateway"]
FETCHERS = ["tavily", "exa", "you", "firecrawl", "jina"]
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


def page(text, title=None):
    return {"title": title or "", "text": text or ""}


def parse_exa_search(d, h):
    return ([row(r.get("title"), r["url"], " ... ".join(r.get("highlights") or [])) for r in d["results"]],
            (d.get("costDollars") or {}).get("total", ESTIMATE["exa", "search"]))


def parse_exa_fetch(d, h):
    bad = [s for s in d.get("statuses") or [] if s.get("status") == "error"]
    cost = (d.get("costDollars") or {}).get("total", ESTIMATE["exa", "fetch"])
    if bad or not d.get("results"):
        raise Rejected(f"exa: {(bad[0].get('error') or {}).get('tag') if bad else 'no result'}", cost)
    r = d["results"][0]
    return page(r.get("text"), r.get("title")), cost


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
    return ([row(r.get("title"), r["url"], " ".join(r.get("snippets") or []) or r.get("description"))
             for r in d["results"].get("web", [])], you_cost(h, "search"))


def parse_you_fetch(d, h):
    text = ((d.get("contents") or {}).get("full_page") or {}).get("markdown")
    return page(text, d.get("title")), you_cost(h, "fetch")


def parse_jina_search(d, h):
    tokens = ((d.get("meta") or {}).get("usage") or {}).get("tokens") or ESTIMATE["jina", "search"]
    return [row(r.get("title"), r["url"], r.get("description") or r.get("content")) for r in d["data"]], tokens


def parse_jina_fetch(d, h):
    data = d["data"]
    tokens = (data.get("usage") or (d.get("meta") or {}).get("usage") or {}).get("tokens")
    return page(data.get("content"), data.get("title")), tokens or ESTIMATE["jina", "fetch"]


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
    return page(data.get("markdown"), meta.get("title")), cost


def search_request(p, q, key):
    if p == "exa":
        return ("https://api.exa.ai/search", {"x-api-key": key},
                {"query": q, "type": "auto", "numResults": N, "contents": {"highlights": True}})
    if p == "octen":
        return "https://api.octen.ai/search", bearer(key), {"query": q, "count": N}
    if p == "tavily":
        return ("https://api.tavily.com/search", bearer(key),
                {"query": q, "search_depth": "basic", "max_results": N, "include_usage": True})
    if p == "brave":
        return ("https://api.search.brave.com/res/v1/web/search?" + urlencode({"q": q, "count": N}),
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
    return "https://api.firecrawl.dev/v2/search", bearer(key), {"query": q, "limit": N}


def fetch_request(p, url, key):
    if p == "exa":
        return "https://api.exa.ai/contents", {"x-api-key": key}, {"urls": [url], "text": True}
    if p == "tavily":
        return "https://api.tavily.com/extract", bearer(key), {"urls": [url], "include_usage": True}
    if p == "you":
        return ("https://ydc-index.io/v1/extract", {"X-API-Key": key},
                {"url": url, "full_page": {"extraction_formats": ["markdown"]}})
    if p == "jina":
        return "https://r.jina.ai/" + url, {**bearer(key), "Accept": "application/json"}, None
    return "https://api.firecrawl.dev/v2/scrape", bearer(key), {"url": url, "formats": ["markdown"]}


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

    def reserve(self, provider, op):
        with self.lock:
            limit = SEARCH_BUDGET if op == "search" else FETCH_BUDGET
            if self.calls.get((provider, op), 0) >= limit:
                raise Refused(f"run budget of {limit} {op} calls reached")
            estimate = 0
            if provider in LIMITS:
                unit, cap, monthly, _ = LIMITS[provider]
                estimate = ESTIMATE[provider, op]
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


def call(budget, provider, op, i, fn):
    """fn() returns (value, amount in the provider's unit)."""
    unit, price = (LIMITS[provider][0], LIMITS[provider][3]) if provider in LIMITS else (None, 0 if provider == "sharp-search" else None)
    value, amount, err, ms = None, 0, None, 0
    try:
        estimate = budget.reserve(provider, op)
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
        budget.record(provider, op, estimate, amount)
    out = {"provider": provider, "ms": ms, "error": redact(err) if err else None,
           "cost": None if price is None else amount * price, "amount": amount, "unit": unit}
    if op == "search":
        return out | {"q": i, "results": (value or [])[:N]}
    return out | {"page": i} | (value or page(""))


def api_call(provider, op, arg, key):
    url, headers, body = (search_request if op == "search" else fetch_request)(provider, arg, key)
    text, h = http(url, headers, body, timeout=60 if op == "fetch" else 30)
    return PARSERS[provider, op](json.loads(text), h)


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
        out = HERE / "runs" / time.strftime("%Y%m%d-%H%M%S")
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
    for name in SEARCHERS:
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
            self.assertEqual(len(lines), 9 * SEARCH_BUDGET + 5 * FETCH_BUDGET)
            d = json.loads((self.dir / "raw.json").read_text())
            d["rows"].pop()
            dump(self.dir / "raw.json", d)
            self.assertTrue(check_run(self.dir))

    result = unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.loadTestsFromTestCase(Tests))
    sys.exit(not result.wasSuccessful())


def find_run(name):
    if name == "latest":
        found = sorted(p.name for p in (HERE / "runs").iterdir() if p.is_dir())
        name = found[-1] if found else name
    return HERE / "runs" / name


if __name__ == "__main__":
    cmd, args = (sys.argv[1] if sys.argv[1:] else ""), sys.argv[2:]
    if cmd == "run":
        run(args)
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
