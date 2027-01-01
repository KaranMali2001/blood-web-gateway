# Blood Web Gateway

One local MCP server that gives your coding agents web search, page reading, research and crawling through nine hosted providers. It is for people who use agents such as Claude Code or Codex on a Mac and want to use several free search plans without going over any of them.

![The dashboard, with made-up numbers: quota left in total and for each provider, calls and cost](docs/images/dashboard.png)

## What it does

- **Six tools:** `web_search`, `web_fetch`, `web_research`, `web_crawl`, `web_job` and `gateway_status`.
- **Nine providers:** Exa, Octen, Tavily, Brave, You.com, Jina, SerpApi, Bright Data and Firecrawl. All nine search; some also read pages or crawl. One key is enough to start.
- **Fallback:** when a provider fails or has no quota left, the next one is asked. Every reply names the provider that answered.
- **Quota limits on your Mac:** each call is reserved against a cap before it is sent. The caps in the example settings stay within the free plans.
- **Cache:** the same search or page is not paid for twice within a short time.
- **Background jobs:** long research and crawls go on after the call returns, and continue after a restart.
- **Dashboard:** a read-only page on your Mac with quota, cost, calls and jobs.

## Status

Early software, made for personal use. Know this before you install it:

- It runs only on macOS with Apple Silicon.
- It is written in [Blood](https://github.com/anomalyco/blood), a young language. Its [release notes](https://github.com/anomalyco/blood/releases/tag/v0.0.29) call it early pre-alpha and say that its cryptography and TLS are unaudited and not for production. Your provider keys travel over that TLS. The tests check that expired, wrong-host and self-signed certificates are refused, but that is not an audit.
- So use keys that you can replace, and accounts without a payment method where the provider allows it.

## Requirements

- macOS 15 or newer on Apple Silicon, with the Xcode Command Line Tools (`xcode-select --install`). They bring `git` and `python3`.
- Blood 0.0.29, exactly this version (next section).
- A key from at least one provider.

## Install the Blood compiler

The scripts look for the compiler in `~/.local/share/blood-toolchain/0.0.29/`. The download is 132 MB.

```sh
mkdir -p ~/.local/share/blood-toolchain/0.0.29
curl -fL -o /tmp/blood-0.0.29-macos-arm64.tar.gz https://github.com/anomalyco/blood/releases/download/v0.0.29/blood-0.0.29-macos-arm64.tar.gz
echo "f9d08c66232ecf20ac9b57653e9556fd1f21e956e72cae2ba7cf829e303e7e86  /tmp/blood-0.0.29-macos-arm64.tar.gz" | shasum -a 256 -c
```

Go on only if the last line says `OK`. The checksum is the one in the release's `SHA256SUMS.txt`.

```sh
tar -xzf /tmp/blood-0.0.29-macos-arm64.tar.gz -C ~/.local/share/blood-toolchain/0.0.29
~/.local/share/blood-toolchain/0.0.29/blood --version
```

## Get the code and your keys

```sh
git clone https://github.com/KaranMali2001/blood-web-gateway.git
cd blood-web-gateway
cp .env.example .env
```

Put your keys in `.env`. Leave a line empty for a provider that you don't use: it stays off. The installer then says that it skipped the line. Git ignores `.env`.

| Provider | Get a key | Free allowance (checked 1 Jan 2027) |
|---|---|---|
| Exa | [dashboard.exa.ai](https://dashboard.exa.ai/api-keys) | $10 a month |
| Octen | [octen.ai/platform](https://octen.ai/platform) | $5 once |
| Tavily | [app.tavily.com](https://app.tavily.com) | 1,000 credits a month |
| Brave | [api-dashboard.search.brave.com](https://api-dashboard.search.brave.com/app/keys) | $5 a month; asks for a credit card |
| You.com | [you.com/platform](https://you.com/platform) | $10 once, for 90 days |
| Jina | [jina.ai/reader](https://jina.ai/reader/) | 10 million tokens once, for non-commercial use |
| SerpApi | [serpapi.com](https://serpapi.com/manage-api-key) | 250 searches a month |
| Bright Data | [brightdata.com](https://brightdata.com/cp/start) | 5,000 requests a month |
| Firecrawl | [firecrawl.dev](https://www.firecrawl.dev/app/api-keys) | 1,000 credits a month |

- **Bright Data** also needs a zone: [create a SERP API](https://docs.brightdata.com/products/serp-api/quickstart) named `gateway_serp`, or put the name of yours in the settings.
- **Brave** has your card. The gateway stops at its own cap, but set a limit in Brave's dashboard too.

## Install

See what would happen, then install and start it:

```sh
bash scripts/install.sh --dry-run --load
bash scripts/install.sh --load
```

This builds the program and puts it in `~/.local/bin/gatewayd`. It copies the example settings and your keys to `~/.config/blood-web-gateway/`, and starts a `launchd` service that also starts at login. Without `--load`, everything is put in place but not started.

To update, run `git pull` and the second command again. Your settings and keys are kept. After a change in `.env`, add `--import-keys`.

## Connect your agent

The gateway answers at `http://127.0.0.1:43127/mcp`. It wants the token that it wrote to `~/.config/blood-web-gateway/token` at its first start.

**Claude Code** ([its MCP documentation](https://code.claude.com/docs/en/mcp)). Your token is saved in Claude Code's own settings:

```sh
claude mcp add --transport http --scope user blood-web-gateway http://127.0.0.1:43127/mcp \
  --header "Authorization: Bearer $(cat ~/.config/blood-web-gateway/token)"
claude mcp get blood-web-gateway
```

**Codex** ([its MCP documentation](https://learn.chatgpt.com/docs/extend/mcp?surface=cli)). This uses `gatewayd stdio`, which passes the calls on to the running gateway and reads the token by itself:

```sh
codex mcp add blood-web-gateway -- ~/.local/bin/gatewayd stdio
codex mcp get blood-web-gateway
```

**Any other client:** use the address with the header `Authorization: Bearer TOKEN`, or the command `gatewayd stdio` with its full path.

## Tools

Agents choose the tools by themselves. These are examples of what they send:

| Tool | What it does | Example |
|---|---|---|
| `web_search` | Ranked links with short excerpts | `{"query": "sqlite wal mode", "num_results": 5}` |
| `web_fetch` | One page as clean text, in parts when it is long | `{"url": "https://example.com/"}` |
| `web_research` | Several searches, then quotes with their sources. Your agent writes the answer | `{"question": "How does SQLite WAL mode work?", "depth": "quick"}` |
| `web_crawl` | The addresses of a site (`map`) or the text of its pages (`crawl`) | `{"url": "https://example.com/", "action": "crawl", "max_pages": 3}` |
| `web_job` | Status, result or cancel of a long research or crawl | `{"job_id": "job_...", "action": "result"}` |
| `gateway_status` | What works, what is used and what is left | `{"refresh": true}` |

Useful options:

- `provider` with `mode`: `prefer` tries that provider first, `only` uses no other.
- `force_refresh` skips the cache.
- `max_cost_usd` limits what one call may cost.

Every option is in [catalog.blood](apps/gatewayd/catalog.blood).

## Dashboard

```sh
~/.local/bin/gatewayd dashboard
```

This opens your browser with a one-time sign-in link. With `--print` it only prints the link, which works for one minute.

## Settings

Settings are in `~/.config/blood-web-gateway/gateway.toml`, a copy of [gateway.example.toml](config/gateway.example.toml), which explains each one. Look at these first:

- **You.com, Jina and Octen** give credit once, not every month. Put in the balance that you really have, and the day when the You.com credit ends.
- **SerpApi and Firecrawl** renew on your own day of the month: set `day`.
- **Order:** the lists under `[routing]` say who is asked first.
- **To turn a provider off:** `enabled = false` in its block.

Restart the service after a change:

```sh
launchctl kickstart -k gui/$(id -u)/local.blood-web-gateway
```

A misspelled setting is not noticed, so look at `gateway_status` afterwards.

## Quota and fallback

Before a call is sent, its expected cost is reserved in a local ledger. If that would go over the cap, the provider is skipped. Afterwards the real cost replaces the reservation. When nobody knows whether the provider charged, such as after a timeout, the expected cost stays.

Some providers report their own balance. The gateway reads it at its start and every hour while in use, and trusts the lower number. For the others it can't see what you use outside the gateway.

One call tries at most three times. Rate limits, empty quotas, errors and empty results move it on to the next provider. A provider without a limit in the settings is never used. Going above the free plans happens only if you raise a cap yourself; `allow_paid` has no effect in this version.

[docs/architecture.md](docs/architecture.md) has the exact rules.

## Your data

**On your Mac**, in folders that only your user can open:

- `~/.local/share/blood-web-gateway/`: the ledger, the cache, the jobs and the log.
- `~/.config/blood-web-gateway/`: the settings, the keys and the token.

A cached result is used for 10 minutes to 6 hours, then never again. Its data stays on disk until the cache reaches its size limit (1 GiB) or you clear it. Jobs, with their question and result, stay until you delete the data folder.

**What leaves your Mac:** your queries and the addresses of pages go to the provider that is asked, and with fallback to more than one. Nothing goes to this project. Addresses that are private or carry a token are refused.

**Terms:** you use each provider with your own account, so its terms apply to you, also on storing results. The cache is only on your Mac. To keep none, set `enabled = false` under `[cache]`, restart, and empty it:

```sh
~/.local/bin/gatewayd cache clear --all
```

`--url`, `--domain`, `--query` and `--provider` clear only a part.

## Uninstall

```sh
bash scripts/uninstall.sh                # keeps settings, keys and data
bash scripts/uninstall.sh --delete-data  # deletes them too
claude mcp remove --scope user blood-web-gateway
codex mcp remove blood-web-gateway
```

## Run the tests

```sh
bash tests/run_all.sh --strict
```

They use made-up keys and a fake provider server, so they cost nothing. [CONTRIBUTING.md](CONTRIBUTING.md) lists what they need and how to add a provider. For a security problem, see [SECURITY.md](SECURITY.md); for anything else, open an issue.

## Licence and credits

[MIT](LICENSE), by Karan Mali. Written in [Blood](https://github.com/anomalyco/blood), also MIT, with its HTTP, TLS, MCP and SQLite packages. Not connected with any of the providers.
