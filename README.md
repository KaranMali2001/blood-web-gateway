# Blood Web Gateway

A local MCP server that gives coding agents such as Claude Code and Codex web search, page reading, research and crawling. It spreads the work over the free plans of nine providers and stops at the limit you set for each.

![The dashboard, with made-up numbers: quota left in total and for each provider, calls and cost](docs/images/dashboard.png)

When a provider fails or runs out of quota, the gateway asks the next one. Results are cached for a short time, so the same search isn't paid for twice. Long research and crawls run in the background and continue after a restart.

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

Put your keys in `.env` and leave the other lines empty. Free plans as of 1 Jan 2027:

| Provider | Free plan |
|---|---|
| [Exa](https://dashboard.exa.ai/api-keys) | $10 a month |
| [Octen](https://octen.ai/platform) | $5 once |
| [Tavily](https://app.tavily.com) | 1,000 credits a month |
| [Brave](https://api-dashboard.search.brave.com/app/keys) | $5 a month, needs a credit card |
| [You.com](https://you.com/platform) | $10 once, for 90 days |
| [Jina](https://jina.ai/reader/) | 10 million tokens once, non-commercial use |
| [SerpApi](https://serpapi.com/manage-api-key) | 250 searches a month |
| [Bright Data](https://brightdata.com/cp/start) | 5,000 requests a month, needs a [SERP API zone](https://docs.brightdata.com/products/serp-api/quickstart) named `gateway_serp` |
| [Firecrawl](https://www.firecrawl.dev/app/api-keys) | 1,000 credits a month |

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

Your agent picks the tools itself. You can ask it to use a certain provider, skip the cache or set a cost limit for a call. [catalog.blood](apps/gatewayd/catalog.blood) lists every option.

To see quota, cost and recent calls in your browser, run `~/.local/bin/gatewayd dashboard`.

## Settings

Edit `~/.config/blood-web-gateway/gateway.toml`. The [example file](config/gateway.example.toml) explains each setting. Check these first, because the gateway relies on them to stay within your free plans:

- For You.com, Jina and Octen, enter the credit you have left, and the date your You.com credit ends.
- For SerpApi and Firecrawl, set `day` to the day your plan renews.

Then restart the gateway, and check the result with `gateway_status`, because misspelled settings are ignored without a warning:

```sh
launchctl kickstart -k gui/$(id -u)/local.blood-web-gateway
```

The gateway can't see every provider's balance. If you also use a key elsewhere, set a limit in that provider's dashboard too.

## Your data

Your queries and page addresses go to the providers that are asked, under your own accounts and their terms. Nothing is sent to this project. Keys, settings, history and cache stay on your Mac, in `~/.config/blood-web-gateway/` and `~/.local/share/blood-web-gateway/`. Research and crawl results stay until you delete the second folder.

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
