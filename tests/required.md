# Tests that must pass

`tests/run_all.sh` checks that each row is proven by the tests named in `tests/rows.tsv`.

| Area | Test | Expected |
|---|---|---|
| TLS | Expired, wrong-host and self-signed certificates | Rejected |
| Routing | Exa returns 429 | Next provider used, reason shown |
| Routing | Exa returns 401 | Exa disabled, next provider used |
| Routing | Exa times out | Estimate charged, no second Exa call |
| Routing | Provider can't filter by domain | Skipped, or filtered and reported |
| Quota | Two calls race for the last credit | One succeeds |
| Quota | Process killed between reserve and settle | Row becomes `unknown`, cost kept |
| Quota | Octen fetch returns 403 "payment required" | Octen search still works |
| Quota | Provider has no known limit | Provider stays off |
| Load | One 15-second call and ten fast ones | Fast ones are not delayed |
| Jobs | Daemon killed during a job | Job continues without repeating finished steps |
| Jobs | Cancel | No new steps start; a running provider crawl is stopped |
| Cache | Same query, then a different country | Hit, then miss |
| Cache | Entry past its time, all providers down | Error, not the old result |
| Cache | `force_refresh`, and each `cache clear` option | New provider call |
| Quota | Official balance is lower than ours | Lower number used |
| Quota | Calls made after the last official reading | Subtracted from it |
| Quota | Bright Data's credit count can't be read | Bright Data is off |
| Errors | Each provider's own error codes | Right kind, right next step |
| Jobs | Restart during a Tavily crawl | Marked `unknown`, not repeated |
| Fetch | `localhost`, private IP, `file:`, URL with a password | Rejected, no provider called |
| Fetch | Signed link | Rejected unless allowed |
| Fetch | 200,000-character page | Pages join back together exactly |
| Secrets | Every provider error path | No key in logs, database or reply |
| MCP | Conformance tool, over HTTP and STDIO | Passes |
| MCP | Missing or wrong token | 401 |
| Startup | One missing key | Only that provider is off |
| Queue | 50 calls at once from 5 callers | All answered, callers take turns |
| Queue | No place within 15 seconds | `busy`, with a time to try again |
| Queue | Research under constant quick calls | Research goes on |
| Routing | An account is at its limit of calls at once | The next one is used at once |
| Routing | An account says how long to wait | It rests that long, then is used again |
| Routing | 200 searches, and an account that uses its quota too fast | Shares are met, and shift with the quota |
| Routing | No premium account can answer | Normal level used, and the reply says so |
| Routing | Equal calls at the same moment | One provider call |
| Quota | 20 or more calls at once | No account above its cap or rate limits |
| Quota | Page reads when 300 Firecrawl credits are left | The credits stay for crawls |
| Accounts | A second account of a provider in the settings | Used without a code change |
| Accounts | Settings and database of version 1 | Keep working, no number lost |
| Accounts | Database of a later version | Refused and left as it was |
| Fetch | A provider returns an old copy | Never given as live, age shown |
| Fetch | Page text that came with a search | Used for a later page read, no second call |
| Fetch | `find` | Returns the passage and its place |
| Jobs | Restart during a research search or a map | Not repeated, because it may have been paid |
| Late results | A slow call, with and without support in the client | Result arrives later, or the call waits |
| Late results | Restart while research runs as a task | Same id gives its state, its result and a cancel |
| Dashboard | Another site tries to change the number of calls at once | Refused |
| Telemetry | Queries, page addresses and keys | Never stored |
| Telemetry | Its file can't be opened, or its list is full | No call fails or waits |
