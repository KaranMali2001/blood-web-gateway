# Blood Web Gateway

A local MCP server that gives coding agents such as Claude Code and Codex web search, page reading, research and crawling. It shares the work among the free plans of eleven providers and stops at the limit you set for each. It needs an Apple Silicon Mac, the Blood compiler and a key from at least one provider. To start, [install the compiler](#install-the-blood-compiler) and then [the gateway](#install-the-gateway).

![The dashboard, with made-up numbers: quota left in total and for each provider, calls and cost](docs/images/dashboard.png)

*The picture is from an earlier version, with nine providers.*

When a provider fails, is busy or runs out of quota, the gateway asks another one. Results are cached for a short time, and equal calls at the same moment share one provider call. Research and crawls run in the background. After a restart they go on, but a step that may already have been paid is not repeated.

## Before you install

- It runs only on Apple Silicon Macs with macOS 15 or newer.
- It is written in [Blood](https://github.com/anomalyco/blood), whose authors call it [early pre-alpha](https://github.com/anomalyco/blood/releases/tag/v0.0.29). Its TLS, which carries your provider keys, is unaudited and not meant for production. Use keys that you can replace, and accounts without a payment card where you can.
- You need the Xcode Command Line Tools (`xcode-select --install`) and a key from at least one provider.

## Install the Blood compiler

You need exactly version 0.0.29 (a 132 MB download):

```sh
mkdir -p ~/.local/share/blood-toolchain/0.0.29
curl -fL -o /tmp/blood-0.0.29-macos-arm64.tar.gz https://github.com/anomalyco/blood/releases/download/v0.0.29/blood-0.0.29-macos-arm64.tar.gz
echo "f9d08c66232ecf20ac9b57653e9556fd1f21e956e72cae2ba7cf829e303e7e86  /tmp/blood-0.0.29-macos-arm64.tar.gz" | shasum -a 256 -c
```

If the last line says `OK`, unpack it:

```sh
tar -xzf /tmp/blood-0.0.29-macos-arm64.tar.gz -C ~/.local/share/blood-toolchain/0.0.29
```

## Install the gateway

```sh
git clone https://github.com/KaranMali2001/blood-web-gateway.git
cd blood-web-gateway
cp .env.example .env
```

Put your keys in `.env` and leave the other lines empty. Free plans as of 2 Jan 2027:

| Provider | Free plan |
|---|---|
| [Exa](https://dashboard.exa.ai/api-keys) | $10 a month |
| [Octen](https://octen.ai/platform) | $5 once |
| [Tavily](https://app.tavily.com) | 1,000 credits a month |
| [Brave](https://api-dashboard.search.brave.com/app/keys) | $5 a month, needs a credit card |
| [You.com](https://you.com/platform) | $10 once, and $90 more when you verify the account; each ends after 90 days |
| [Jina](https://jina.ai/reader/) | 10 million tokens once, non-commercial use |
| [SerpApi](https://serpapi.com/manage-api-key) | 250 searches a month |
| [Bright Data](https://brightdata.com/cp/start) | 5,000 requests a month, needs a [SERP API zone](https://docs.brightdata.com/products/serp-api/quickstart) named `gateway_serp` |
| [Firecrawl](https://www.firecrawl.dev/app/api-keys) | 1,000 credits a month |
| [Parallel](https://platform.parallel.ai) | $5 a month, needs a credit card that pays for use above it |
| [Keenable](https://keenable.ai/console) | 100,000 requests a month |

Then build it and start it:

```sh
bash scripts/install.sh --load
```

The program goes to `~/.local/bin/gatewayd` and starts at every login. To see the steps first, add `--dry-run`. To update, run `git pull` and the same command again. Add `--import-keys` if you changed `.env`.

## Connect your agent

Claude Code:

```sh
claude mcp add --transport http --scope user blood-web-gateway http://127.0.0.1:43127/mcp \
  --header "Authorization: Bearer $(cat ~/.config/blood-web-gateway/token)"
```

Codex:

```sh
codex mcp add blood-web-gateway -- ~/.local/bin/gatewayd stdio
```

Other clients can run `gatewayd stdio` with its full path, or use the address and header above.

## Tools

| Tool | What it does |
|---|---|
| `web_search` | Finds links, with short excerpts |
| `web_fetch` | Reads one page as clean text |
| `web_research` | Runs several searches and returns quotes with their sources |
| `web_crawl` | Lists the addresses of a site, or reads its pages |
| `web_job` | Gets or cancels a long research or crawl |
| `gateway_status` | Shows what works and how much quota is left |

Your agent picks the tools and the gateway picks the provider. You can ask for a `premium` search, a fresh result, or a cost limit for a call. To find a passage in a long page, `web_fetch` takes `find`. Replies are short; `details: true` adds the attempts, the cost and cache data. [catalog.blood](apps/gatewayd/catalog.blood) lists every option.

To see quota, cost and recent calls in your browser, run `~/.local/bin/gatewayd dashboard`. There you can also change how many calls run at once.

## Who answers a call

- An account is one key with its own limits. You can add a second account of a provider in the settings, if that provider allows it.
- A level is a list of accounts, each with a share of the calls. Searches have a `normal` and a `premium` level. When no premium account can answer, the normal level does, and the reply says so.
- An account that uses its monthly quota too fast gets a smaller share. Backups are asked only when no account of the level can answer.
- 20 calls run at once and 80 more can wait. Callers take turns. A call that finds no place within 15 seconds gets the error `busy` and a time to try again.

## Late results

A client that supports MCP tasks gets a task after 5 seconds and fetches the result when it is ready. Other clients wait for the answer. Research and crawl tasks go on after a restart of the gateway; for a search or a page read, ask again.

Claude Code may not offer task support in every setup. Two settings in `~/.claude/settings.json` turned it on in a test with a small MCP server. They belong to Claude Code, can change with any update and may affect its other work, so it is your choice whether to set them:

```json
{ "env": { "CLAUDE_CODE_ENTRYPOINT": "sdk-ts", "CLAUDE_AUTO_BACKGROUND_TASKS": "1" } }
```

## Settings

Edit `~/.config/blood-web-gateway/gateway.toml`. The [example file](config/gateway.example.toml) explains each setting. Check these first, because the gateway relies on them to stay within your free plans:

- For You.com, Jina and Octen, enter the credit you have left, and the date your You.com credit ends.
- For SerpApi, Firecrawl and Keenable, set `day` to the day your plan renews.

The caps in the file follow the free plans, and some are lower on purpose. Change them if your plan is different. The gateway stops an account at its cap. Paid use is off, and no setting turns it on. Settings files of version 1 keep working, but they also keep their old limits: `max_attempts` and `workers` still apply, and Parallel, Keenable and the credits kept for crawls are only used after you copy their lines from the example file.

Then restart the gateway, and check the result with `gateway_status`, because a misspelled setting outside `[accounts.*]` is ignored:

```sh
launchctl kickstart -k gui/$(id -u)/local.blood-web-gateway
```

The gateway can't see every provider's balance. If you also use a key elsewhere, set a limit in that provider's dashboard too.

## Your data

Your queries and page addresses go to the providers that are asked, under your own accounts and their terms. Nothing is sent to this project. Keys, settings, history and cache stay on your Mac, in `~/.config/blood-web-gateway/` and `~/.local/share/blood-web-gateway/`. Research and crawl results stay until you delete the second folder.

The gateway also keeps measurements in `telemetry.sqlite` in that second folder, for 90 days: the tool, a made-up id for the calling client, the accounts tried, times, cost, size and kind of error of each call. It stores no queries, page addresses, page text or keys there, and it sends the file nowhere.

Before you update from version 1, copy the second folder if you may want to go back. The new version changes the database, and version 1 can't use it after that.

To empty the cache, run `~/.local/bin/gatewayd cache clear --all`.

## Uninstall

```sh
bash scripts/uninstall.sh                # keeps settings, keys and data
bash scripts/uninstall.sh --delete-data  # deletes them too
```

Then remove `blood-web-gateway` from your agent, with `claude mcp remove --scope user blood-web-gateway` or `codex mcp remove blood-web-gateway`.

## More

[How it works](docs/architecture.md) · [Contributing and tests](CONTRIBUTING.md) · [Reporting a security problem](SECURITY.md)

[MIT licence](LICENSE), by Karan Mali. Not connected with any of the providers.
