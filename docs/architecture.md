# Architecture

How the gateway is built, and the rules it follows. Numbers in brackets are defaults; those marked "setting" can be changed in `gateway.toml`.

## Overview

```text
Claude Code            Codex and others
     |                        |
     |  MCP over HTTP         |  gatewayd stdio (passes STDIO on)
     +-----------+------------+
                 v
   gatewayd serve, 127.0.0.1:43127/mcp, token needed
                 |
   six tools -> URL checks -> cache -> router -> ledger
                 |                       |
   jobs (research, crawl)          nine adapters
                 |                       |
   gateway.sqlite, pages/          HTTPS with your keys
                                         v
                                 nine hosted providers
```

- One program, `gatewayd`. `serve` is the daemon, `stdio` passes an MCP client's calls on to it, `dashboard` opens the dashboard and `cache clear` empties the cache.
- `launchd` starts it at login and again after a crash. A lock file stops a second copy.
- The gateway has no search index and no browser of its own. Providers do the searching and open the pages.

## Parts

| Folder | What it does |
|---|---|
| `apps/gatewayd` | The daemon: HTTP, MCP tools, sign-in, dashboard, start and stop |
| `packages/core` | Shared types and the interfaces (`Providers`, `Store`, `Router`, `Jobs`, `UrlGuard`), with fakes for tests |
| `packages/router` | Provider order, fallback, rest periods, cache keys, merging of results |
| `packages/store` | SQLite: ledger, cache, jobs, provider states |
| `packages/jobs` | Research and crawl jobs |
| `packages/safety` | Settings, keys, URL checks, removing keys from text |
| `packages/provider_kit` | What all adapters share: sending, error kinds, dates, domain filters |
| `packages/provider_*` | One adapter for each provider |
| `packages/registry` | Connects each provider's name to its adapter |
| `apps/live_check` | Calls one real provider by hand |
| `evals` | Compares providers on a set of questions |
| `tests` | The full test run, the MCP conformance tool and the TLS check |

Only one task talks to the database, and the workers send it requests. No database transaction is open while a provider is called.

## The path of one search

1. The daemon checks the address (`Host` and `Origin`), the token and the arguments. Sixteen calls run at once (setting); one more gets the error `busy`.
2. The router looks in the cache, unless `force_refresh` is set.
3. If the same call is already running, both share one provider call.
4. The router goes through the providers in order: the named one first, then the list from the settings.
5. It skips a provider that is turned off, resting, out of quota, above `max_cost_usd`, or unable to apply a wanted filter. At most 4 calls run at each provider at once.
6. The ledger reserves the expected cost. Then the adapter sends the call (15 s for an attempt, 45 s for the whole call; settings).
7. The ledger row is closed with the real cost. A failure or an empty result leads to the next provider, up to 3 attempts (setting).
8. The result is saved in the cache and returned with the provider, every attempt, every skipped provider and the cost.

`web_fetch` works the same way. Before step 2 it checks the address, and it checks the final address that the provider reports.

### Modes

- No `provider`: the order from the settings.
- `mode: prefer`: the named provider first, then the others or your `fallback_providers`.
- `mode: only`: the named provider or an error.
- `fallback_policy`: `on_error` (default), `none`, `on_low_quality` (also goes on after too few results) or `always_compare` (asks two providers and joins the results by address).

### Failures

| What happened | What the router does next |
|---|---|
| Rate limit | Leaves this operation of the provider alone for as long as the provider says, or 60 s |
| No quota left | Leaves this operation alone until the next period or a restart |
| Key rejected | Leaves the whole provider alone until a restart |
| Could not connect | Waits half a second and tries once more, then goes on |
| Timeout, server error, unreadable reply | Goes on without a retry, because the provider may have charged |
| Request refused or not accepted | Goes on |

After 5 failures in a row an operation rests for 60 s. Then one test call decides whether it is used again.

## Ledger

Every provider attempt is one row in `attempts`.

1. In one transaction, check the limits and add a `reserved` row with the expected cost. Two calls can't both take the last credit.
2. Make the call.
3. Close the row:

| What happened | Row becomes | Charged |
|---|---|---|
| Worked, and the provider reported the cost | `settled` | Reported cost |
| Worked, without a reported cost | `settled`, marked as not exact | Expected cost |
| Not sent, or could not connect | `released` | Nothing |
| Rate limit, no quota, rejected key, refused or bad request | `settled`, or `unknown` when it may have been charged | Nothing, or the expected cost |
| Timeout after sending, server error, unreadable reply | `unknown` | Expected cost |

4. At the start of the daemon, every row that is still `reserved` becomes `unknown` and keeps its expected cost.

Used quota is always the sum of these rows, so there is no separate counter that could be wrong.

**What is left** is the lower of two numbers:

- your cap, minus everything in the ledger for this period;
- the provider's last reported balance, minus everything that was still running or closed since it was read.

The first protects you when the provider's number is late, the second when the key is used elsewhere. Balances are read at the start, every hour while tools are used, and by `gateway_status` with `refresh` (at most once a minute).

**Limits** have a unit (dollars, credits, requests or tokens), a cap, a price and a period: `month` (from the 1st, UTC), `month_day` (from your own day) or `once` (with an optional end date). A provider without a limit is never used. Neither is one whose limit is in a unit that its calls don't use. Bright Data does not stop by itself at zero, so it is used only after its balance could be read.

## Jobs

```text
queued -> running -> completed | partial | failed | cancelled
```

`web_research` and `web_crawl` always create a job. The call waits up to 40 s for it, then returns the `job_id` for `web_job`.

- Two jobs run at once. Each has limits on time (5 minutes for a run), pages and cost. A job that reaches one ends as `partial` with what it found.
- A worker holds a lease of 60 s and renews it every 20 s. A worker that lost its lease can't write any more.
- Each finished search, page or batch of pages is saved as a step. After a restart the job goes on from there. A job that was stopped twice is closed with its saved work.
- The same `idempotency_key` returns the same job.

**Research** runs 1 to 5 searches and reads 1 to 10 pages. It picks pages that several searches found and prefers different sites. It returns quotes with their sources and never writes an answer.

**Crawl** always has a page limit (100 at most) and stays on the site. Firecrawl is asked first: its crawl ID is saved, so a restart continues the same crawl and a cancel stops it there. Tavily does the whole crawl in one call. If that call was cut off, it is not sent again, because it may have been charged.

## Cache

| Content | Used for (settings) |
|---|---|
| Searches with a `freshness` of 7 days or less, or words such as "latest", "news" or "price" | 10 minutes |
| Other searches | 1 hour |
| Pages | 6 hours |

- The key covers everything that can change the result: query or address, provider, mode, fallback, count, country, language, freshness, domains and format.
- Errors, empty results and incomplete pages are not saved.
- An old entry is never returned, also not when every provider fails. It is deleted from the disk when a new result replaces it, when the cache goes above its size (1 GiB, setting), or by `gatewayd cache clear`.
- Entries above 64 KiB are files in `pages/`; the rest is in `gateway.sqlite`.
- Some providers return their own saved copy. `force_refresh` and `max_age_minutes` are passed on where a provider has such an option. Otherwise the reply says that it may be a saved copy.

## Safety

**Keys**

- They are in `secrets.json`, which only your user can read, and never in the settings, the database or the log. A rejected or missing key turns off only its own provider.
- Every key is removed from log lines and replies. Tests check this for every provider's error path.

**Access**

- The daemon listens only on `127.0.0.1`. MCP calls need the token from `~/.config/blood-web-gateway/token`.
- The dashboard has its own sign-in: a link that works once and for one minute, then a session that can only read. Requests from another `Host` or `Origin` are refused.
- The daemon refuses to start when other users can open its folders.

**Addresses**

The providers open the pages, not your Mac, so a page can't reach your local network through the gateway. The risk is that a private link is sent to a provider. These are refused before sending:

- anything except `http` and `https`, and addresses with a user name or password;
- `localhost`, private and reserved IP addresses, and names such as `.local` and `.internal`;
- addresses that look signed or carry a token, unless `allow_sensitive_url` is set.

**Page text** is data, never instructions. Replies say so, and the text of a fetched page is between two markers with a random number, so that a page can't fake the end.

**TLS** comes from Blood's `tls.awslc` package. Blood calls it unaudited. `tests/tls` checks with local servers that expired, wrong-host, self-signed and unknown-issuer certificates are refused.
