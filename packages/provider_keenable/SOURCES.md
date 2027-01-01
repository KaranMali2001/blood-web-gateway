# Sources

All read on 1 Jan 2027.

- <https://docs.keenable.ai/api-reference/search.md>: fields, limits, reply, `published_after` drops pages without a date
- <https://docs.keenable.ai/guides/search-operators.md>: `words site:a.com OR site:b.com`; the `site` field is not combined with `site:` in the query
- <https://docs.keenable.ai/api-reference/fetch-post.md>: fields, `max_age_hours`, `stale`, a failed page inside a 200
- <https://docs.keenable.ai/errors.md>: codes and the error body
- <https://docs.keenable.ai/api-reference/billing>: prices and balance, in beta
- <https://docs.keenable.ai/credits>: `usage`; the allowance renews each month on the day the organization was activated
- <https://docs.keenable.ai/rate-limits>: 10 requests a second per organization, which searches and page reads share, so each gets 5 here
- <https://docs.keenable.ai/pricing>: 100,000 free requests a month, then $4 per 1,000; failed calls are free

The balance is the unused free allowance plus any prepaid money, so bought credit would raise `official_quota`. Each reply's `paid` says which one was used.

The fixtures are shortened from the examples in these docs, because `live_check` does not show raw replies. Live calls on 1 Jan 2027 were read correctly: a search, one with one site, one with two sites, an indexed page and a live page.
