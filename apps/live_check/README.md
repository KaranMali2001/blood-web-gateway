# live_check

Calls one provider with your real keys, so a call can use up your quota. Run it from the repository's folder, which holds `.env`, or name that folder with `--root DIR` before the provider:

```sh
scripts/b build live_check.main -o "$PWD/live_check.bin"
./live_check.bin <provider> <operation> [<query-or-url>] [options]
rm live_check.bin
```

`scripts/b run live_check.main -- <arguments>` also works, but holds one of the four compile slots until the call ends.

```sh
./live_check.bin exa search "rust async" --country IN --language hi --days 7 --include a.com --exclude b.com --count 10
./live_check.bin tavily fetch https://example.com --max-age 3600
./live_check.bin tavily map https://example.com --pages 3 --depth 1
./live_check.bin firecrawl crawl https://example.com --pages 3 --depth 1
./live_check.bin firecrawl crawl https://example.com --pages 3 --depth 1 --cancel
./live_check.bin tavily crawl-once https://example.com --pages 3 --depth 1
./live_check.bin tavily quota
./live_check.bin exa quota --account exa-2
```

- Bright Data needs a SERP zone named `gateway_serp` in your account.
- Providers: exa, octen, tavily, brave, you, jina, serpapi, brightdata, firecrawl, parallel, keenable.
- `--force-refresh` and `--max-age SECONDS` work for search and fetch, and so does `--mode NAME`, the provider's own variant. Repeat `--include` or `--exclude` for more domains.
- `--account ID` uses another key of the provider: `exa-2` is `EXA_2_API_KEY` in `.env`. Left out, it is `<provider>-main`, which is `EXA_API_KEY`.
- Defaults: 3 results, 3 pages, depth 2. More than 10 results, 3 pages or depth 2 is refused.
- A search is sent with `patient: false`; `--patient` allows the slower options.
- `crawl --cancel` starts the crawl and cancels it at once. Without a reported cost, the estimate is logged.
- `crawl` checks every 5 seconds and cancels after 90. Don't stop it by hand: the crawl would keep running and its cost would not be logged.
- Every call sent adds a line to `evals/usage.jsonl` in that folder. A crawl's cost is on its last line.
- Keys are redacted from every line. Raw replies and the text of HTTP errors are never shown.
- Exit codes: 0 worked, 1 provider error or a crawl cancelled without `--cancel`, 2 wrong arguments (nothing sent) or the usage file could not be written.
