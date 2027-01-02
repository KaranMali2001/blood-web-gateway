# Sources

Official docs, read on 1 Jan 2027:

- <https://docs.firecrawl.dev/api-reference/v2-openapi.json>
- <https://docs.firecrawl.dev/api-reference/errors.md>
- <https://docs.firecrawl.dev/api-reference/introduction.md>
- <https://docs.firecrawl.dev/billing.md>
- <https://docs.firecrawl.dev/rate-limits.md>
- <https://docs.firecrawl.dev/features/search.md>
- <https://docs.firecrawl.dev/features/scrape.md>
- <https://docs.firecrawl.dev/features/map.md>
- <https://docs.firecrawl.dev/features/crawl.md>

Seen live on 1 Jan 2027:

- A search for 10 results used 2 credits. `tbs: qdr:w` returned results.
- A crawl's `next` passed the host check and was followed. The crawl stayed `scraping` for three polls after its pages had arrived.
- Cancelling a crawl at once succeeded.

Fixtures are written from the docs samples, not copied from live replies.

Read again on 1 Jan 2027:

- <https://docs.firecrawl.dev/features/fast-scraping.md>: `metadata.cacheState` is `hit` or `miss`, and a page is never older than `maxAge`.
- <https://docs.firecrawl.dev/api-reference/endpoint/search.md> contradicts itself: its text calls `includeDomains` and `excludeDomains` mutually exclusive, its schema and features/search.md allow both. The adapter never sends both.
- billing.md: a search costs 2 credits for every 10 results, rounded up, so asking for 10 instead of 5 is free.

Read again on 2 Jan 2027:

- <https://docs.firecrawl.dev/billing.md>, "When credits are charged": a page that answers 401, 403 or 429 costs 0 credits, any other answer 1 credit and its options, and no document 0. Nothing says that `metadata.creditsUsed` is always there, and no such reply was seen live. So the adapter takes `creditsUsed` from every reply that has it, and counts 1 credit, the price of a page, for a refused page without it.
