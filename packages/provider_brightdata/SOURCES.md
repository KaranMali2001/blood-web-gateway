# Sources

Official docs, read on 1 Jan 2027:

- <https://docs.brightdata.com/api-reference/rest-api/serp/serp-api.md>
- <https://docs.brightdata.com/products/serp-api/query-parameters/google.md>
- <https://docs.brightdata.com/products/serp-api/parsed-json-results.md>
- <https://docs.brightdata.com/products/serp-api/features.md>
- <https://docs.brightdata.com/products/serp-api/debugging.md>
- <https://docs.brightdata.com/products/web-unlocker/error-codes.md>
- <https://docs.brightdata.com/api-reference/account-management-api/Get_free_tier_credits.md>
- <https://docs.brightdata.com/general/usage-monitoring/serp-rate-limit.md>

Seen live on 1 Jan 2027:

- Plain searches worked (4.5 s and 10.5 s); 6 to 7 links per search were `/goto` links and were dropped. `tbs=qdr:w` returned results.
- `"headers":{"x-unblock-resolve-links":"5"}` fails on `ub.api.brightdata.com` (3 of 3, a wrapped, unbilled 502 within 1.4 s) and works on `api.brightdata.com`, the host in the features.md example: 3.9 s with 3 hits and 5 dropped, 8.2 s with 6 hits and 2 dropped. So patient searches use `api.brightdata.com`.

Fixtures are written from the docs samples, not copied from live replies.

Resolving links (`x-unblock-resolve-links`) took 46.3, 11.5 and 44.4 seconds in the V18 test on 1 Jan 2027, so only patient searches ask for it.

Read again on 1 Jan 2027: `/trials/free_tier` gives no renewal date; the docs say the free credits renew on the first of each month. It needs an Admin or Finance key.
