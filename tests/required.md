# Tests that must pass

`tests/run_all.sh` checks that each row is proven by the tests named in `tests/rows.tsv`.

| Area | Test | Expected |
|---|---|---|
| TLS | Expired, wrong-host and self-signed certificates | Rejected |
| Routing | Exa preferred and working | Exa used, no fallback |
| Routing | Exa returns 429 | Next provider used, reason shown |
| Routing | Exa returns 401 | Exa disabled, next provider used |
| Routing | `only` and Exa fails | Error, no fallback |
| Routing | `only` with a fallback list | Rejected |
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
| Cache | Fallback result saved, then `only: exa` | Not used |
| Jobs | Restart during a Tavily crawl | Marked `unknown`, not repeated |
| Fetch | `localhost`, private IP, `file:`, URL with a password | Rejected, no provider called |
| Fetch | Signed link | Rejected unless allowed |
| Fetch | 200,000-character page | Pages join back together exactly |
| Secrets | Every provider error path | No key in logs, database or reply |
| MCP | Conformance tool, over HTTP and STDIO | Passes |
| MCP | Missing or wrong token | 401 |
| Startup | One missing key | Only that provider is off |
