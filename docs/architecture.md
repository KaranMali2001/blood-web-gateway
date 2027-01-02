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
six tools -> URL checks -> cache -> queue -> router -> ledger
                 |                       |
   jobs (research, crawl)         eleven adapters
                 |                       |
   gateway.sqlite, pages/,         HTTPS with your keys
   telemetry.sqlite                      v
                                eleven hosted providers
```

- One program, `gatewayd`. `serve` is the daemon, `stdio` passes an MCP client's calls on to it, `dashboard` opens the dashboard and `cache clear` empties the cache.
- `launchd` starts it at login and again after a crash. A lock file stops a second copy.
- The gateway has no search index and no browser of its own. Providers do the searching and open the pages.

## Parts

| Folder | What it does |
|---|---|
| `apps/gatewayd` | The daemon: HTTP, MCP tools, sign-in, dashboard, start and stop |
| `packages/core` | Shared types and the interfaces (`Providers`, `Store`, `Router`, `Jobs`, `UrlGuard`), with fakes for tests |
| `packages/router` | The path of a call: tries accounts, rest periods, cache keys |
| `packages/picker` | Shares: whose turn it is |
| `packages/places` | The queue: places for running calls, and who gets the next one |
| `packages/store` | SQLite: ledger, cache, jobs, provider states |
| `packages/telemetry` | Measurements of calls, in their own file |
| `packages/jobs` | Research and crawl jobs |
| `packages/safety` | Settings, keys, URL checks, removing keys from text |
| `packages/provider_kit` | What all adapters share: sending, error kinds, dates, domain filters |
| `packages/provider_*` | One adapter for each provider |
| `packages/registry` | Connects each provider's name to its adapter |
| `apps/live_check` | Calls one real provider by hand |
| `evals` | Compares providers on a set of questions |
| `tests` | Tests of the whole program, the MCP conformance tool and the TLS check |
| `packages/*/tests`, `apps/*/tests` | Tests of one package, with their sample data |

Only one task talks to the database, and the workers send it requests. No database transaction is open while a provider is called.

## The path of one search

1. The daemon checks the address (`Host` and `Origin`), the token and the arguments.
2. The router looks in the cache, unless `force_refresh` is set.
3. If an equal call is already running, both share one provider call. Its cost is counted once.
4. The call takes a place in the queue, or waits for one.
5. The router picks an account from the asked level by its share. It skips an account that is turned off, resting, out of quota, above `max_cost_usd`, or unable to apply a wanted filter.
6. The ledger reserves the expected cost. Then the adapter sends the call (15 s for an attempt, 45 s for the whole call; settings).
7. The ledger row is closed with the real cost. After a failure or an empty result the next account is tried, up to `max_attempts` (setting; without it, every account).
8. The result is saved in the cache and returned with the provider, the age of a result where it is known, and every wish that could not be applied. `details: true` adds the attempts, skipped accounts, cost and cache data. An error always lists the attempts and skipped accounts.

`web_fetch` works the same way. Before step 2 it checks the address, and it checks the final address that the provider reports. With `find` it returns only the passages that contain a text, with their headings and places in the page. A later part of a page (`offset`) is read from the saved copy.

### Accounts, levels and shares

An account is one key with its own limits, rest periods and ledger rows. One provider can have several accounts. `exa-main` is the first Exa account.

A level says which accounts answer. These are the defaults (setting). The number is the account's share:

| Level | Members | Backups, in order |
|---|---|---|
| `search.normal` | You.com 55, Octen 25, Keenable 10, Brave 5, Tavily 5 | Firecrawl, Bright Data, Jina, SerpApi |
| `search.premium` | Parallel (fast) 65, Exa (lite) 35 | The normal level |
| `fetch.normal` | You.com 50, Jina 30, Keenable 20 | Firecrawl, Exa, Parallel, Tavily |
| `fetch.browser` | Firecrawl | none |
| `crawl.normal` | Firecrawl | Tavily |

- The caller picks `level: normal` or `premium` for a search. It can't pick a provider. When premium falls back to the normal level, the reply has `level: normal`.
- A share gets smaller when the account uses its quota faster than its month passes. Credit that was given once keeps its full share until it is used up or expires. Shares are worked out again every 15 minutes.
- Each adapter says how many calls its provider takes at once and in a second, minute or hour. When an account is at that limit, the next member is used at once. When all members are, the call waits up to 5 s for one of them, and then the backups are asked.
- `keep_for_crawl` keeps part of an account's quota for crawls. Searches and page reads can't use it. The default keeps 300 Firecrawl credits.

### Queue

- 20 calls run at once (setting, 4 to 40; the dashboard can change it, and its number then replaces the setting). 100 can be running and waiting together (setting). One more gets the error `busy`.
- A call waits up to 15 s for a place (setting). Then it gets `busy` with a time to try again.
- Callers take turns, so one agent with many calls doesn't hold up another.
- Searches and page reads wait in one line, steps of research and crawls in another. While both wait, the second line gets one of every five places.

### Late results

A client can say in its request that it supports MCP tasks. When its call isn't done after 5 s (setting, 0 turns it off), it gets a task id and asks for the result later. Such a call may wait 60 s for its place (setting). Other clients wait for the answer. Finished results are kept in memory for 60 minutes.

A task of `web_research` or `web_crawl` has the id of its job. Its state and result are also in the database, so the same id still works after a restart and after the 60 minutes, and `web_job` takes it too. Searches and page reads have no job. Their tasks are lost at a restart. A task that was asked to cancel stays cancelled, even if its job was just finishing.

### Failures

| What happened | What the router does next |
|---|---|
| Rate limit | Leaves this operation of the account alone for as long as the provider says, or 5 s |
| No quota left | Leaves this operation alone until the next period or a restart |
| Key rejected | Leaves the whole account alone until a restart |
| Could not connect | Waits half a second and tries once more, then goes on |
| Timeout, server error, unreadable reply | Goes on without a retry, because the provider may have charged |
| The provider's mode, such as Exa's `lite`, can't take the request | Tries once more without the mode |
| Request refused or not accepted | Goes on |
| The reply says that the call was charged beyond the free plan | Leaves the whole account alone until the next period, also after a restart |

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

The first protects you when the provider's number is late, the second when the key is used elsewhere. Balances are read at the start, every 15 minutes for accounts that were used, and by `gateway_status` with `refresh` (at most once a minute).

**Limits** have a unit (dollars, credits, requests or tokens), a cap, a price and a period: `month` (from the 1st, UTC), `month_day` (from your own day) or `once` (with an optional end date). An account without a limit is never used. Neither is one whose limit is in a unit that its calls don't use. Bright Data does not stop by itself at zero, so it is used only after its balance could be read.

Paid use is off. `allow_paid = true` only gives a warning, and every cap stays on.

The database has version 4. Databases of earlier versions are changed at the first start, and the numbers are kept. The daemon refuses a database that a later version wrote.

## Jobs

```text
queued -> running -> completed | partial | failed | cancelled
```

`web_research` and `web_crawl` always create a job. The call waits up to 40 s for it, then returns the `job_id` for `web_job`.

- Two jobs run at once. Each has limits on time (5 minutes for a run), pages and cost. A job that reaches one ends as `partial` with what it found.
- A worker holds a lease of 60 s and renews it every 20 s. A worker that lost its lease can't write any more.
- Each finished search, page or batch of pages is saved as a step. After a restart the job goes on from there. A search or page read that the restart cut off is left out, because it may have been paid. A job that was stopped twice is closed with its saved work.
- The same `idempotency_key` returns the same job.

**Research** runs 1 to 5 searches and reads 1 to 10 pages. It picks pages that several searches found and prefers different sites. Addresses that differ only in `www.`, `http` or a last slash count as one page, here and in the results of a search. It returns quotes with their sources and never writes an answer.

**Crawl** always has a page limit (100 at most) and stays on the site. Firecrawl is asked first: its crawl ID is saved, so a restart continues the same crawl and a cancel stops it there. Tavily does the whole crawl in one call. If that call or a list of addresses (`map`) was cut off, it is not sent again, because it may have been charged.

## Cache

| Content | Used for (settings) |
|---|---|
| Searches with a `freshness` of 7 days or less, or words such as "latest", "news" or "price" | 10 minutes |
| Other searches | 1 hour |
| Pages | 6 hours |

- The key covers everything that can change the result: query or address, level, count, country, language, freshness, domains and format.
- A premium result can answer a normal search. A normal result never answers a premium one.
- Exa gives page text with a search at no extra cost. The gateway saves complete texts and uses them for later page reads. With Exa's `lite` mode it asks for them only in background jobs. Their age is unknown, so they don't answer a read that asks for an age.
- Errors, empty results and incomplete pages are not saved.
- An old entry is never returned, also not when every provider fails. It is deleted from the disk when a new result replaces it, when the cache goes above its size (1 GiB, setting), or by `gatewayd cache clear`.
- Entries above 64 KiB are files in `pages/`; the rest is in `gateway.sqlite`.
- Some providers return their own saved copy. `force_refresh` and `max_age_minutes` are passed on where a provider has such an option. Otherwise the reply says that it may be a saved copy. For a page read the gateway also checks the age of each reply and goes on to the next provider when it is too old or unknown. If no page is young enough, `force_refresh` fails, and `max_age_minutes` gives the best page found with its age.

## Telemetry

Each call and each attempt is measured in `telemetry.sqlite`, in the data folder. Only your user can read it. Rows are deleted after 90 days, and the file is sent nowhere.

- For a call: time, tool, level, an id of the calling client, waiting time, cache hit, size of the reply and kind of error.
- For an attempt: account, operation, why it was picked or skipped, cost, HTTP status and age of the page.
- Every minute: waiting calls. Every 15 minutes, when the shares are worked out again: quota left.

Queries, addresses, page text and keys are not stored there. Records are written in the background. When the list of waiting records is full, new ones are dropped and counted. When the file can't be opened, calls go on without it.

## Safety

**Keys**

- They are in `secrets.json`, which only your user can read, and never in the settings, the database or the log. A rejected or missing key turns off only its own account.
- Every key is removed from log lines and replies. Tests check this for every provider's error path.

**Access**

- The daemon listens only on `127.0.0.1`. MCP calls need the token from `~/.config/blood-web-gateway/token`.
- The dashboard has its own sign-in: a link that works once and for one minute, then a session that ends with the daemon or after 30 days. It can read the numbers and change how many calls run at once, nothing else. Requests from another `Host` or `Origin` are refused.
- The daemon refuses to start when other users can open its folders.

**Addresses**

The providers open the pages, not your Mac, so a page can't reach your local network through the gateway. The risk is that a private link is sent to a provider. These are refused before sending:

- anything except `http` and `https`, and addresses with a user name or password;
- `localhost`, private and reserved IP addresses, and names such as `.local` and `.internal`;
- addresses that look signed or carry a token, unless `allow_sensitive_url` is set.

**Page text** is data, never instructions. Replies say so, and the text of a fetched page is between two markers with a random number, so that a page can't fake the end.

**TLS** comes from Blood's `tls.awslc` package. Blood calls it unaudited. `tests/tls` checks with local servers that expired, wrong-host, self-signed and unknown-issuer certificates are refused.
