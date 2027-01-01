# Provider docs used by compare_search.py (read 1 Jan 2027)

- Exa: https://exa.ai/docs/reference/search.md, .../get-contents.md, .../rate-limits.md (10 QPS search, free)
- Octen: https://docs.octen.ai/api-reference/search.md, https://docs.octen.ai/overview/pricing.md ($1 per 1,000, 10 QPS)
- Tavily: https://docs.tavily.com/documentation/api-reference/endpoint/search.md, .../extract.md, /documentation/rate-limits.md (100/min), /documentation/api-credits.md
- Brave: https://api-dashboard.search.brave.com/api-reference/web/search/get/index.html.md, /documentation/pricing, /documentation/guides/rate-limiting
- You.com: https://you.com/docs/guides/search/quickstart.md, /guides/extract/quickstart.md, /rate-limits.md, /administration/billing.md
- Jina: https://jina.ai/reader/ (s.jina.ai 100/min, r.jina.ai 500/min, 10,000 tokens minimum per search)
- SerpApi: https://serpapi.com/search-api, https://serpapi.com/pricing (free: 250 a month, 50 an hour)
- Bright Data: https://docs.brightdata.com/api-reference/rest-api/serp/serp-api.md, /api-reference/account-management-api/Get_free_tier_credits.md, /general/account/billing-and-pricing/free-tier.md, /general/usage-monitoring/serp-rate-limit.md
- Firecrawl: https://docs.firecrawl.dev/api-reference/endpoint/search.md, .../scrape.md, /rate-limits.md (free: scrape 10/min, search 10/min, 2 browsers)
- MCP transport: https://modelcontextprotocol.io/specification/2025-06-18/basic/transports.md

The gateway's `web_search` reply shape is assumed: `structuredContent.results[]` (or the same as JSON text) with `title`, `url`, `snippet`.

Added for the provider test (V18), read 1 Jan 2027. The requests copy the adapters in `packages/provider_*`, whose `SOURCES.md` list their docs.

- Parallel: https://docs.parallel.ai/getting-started/pricing.md, https://docs.parallel.ai/search/modes.md (`fast` $1 per 1,000, 10 results included)
- Keenable: https://docs.keenable.ai/pricing (100,000 free requests a month)
- Exa: https://exa.ai/docs/admin/pricing.md (`lite` $4, `auto` $7 per 1,000)
- You.com: https://you.com/docs/openapi/web-search.json (`extraction.extraction_mode: highlights`), https://you.com/docs/administration/billing.md
- Brave: `extra_snippets` on the web search reference page, https://api-dashboard.search.brave.com/documentation/pricing/index.html.md
- Octen: `result_type: dynamic` on the search reference page
- Bright Data: https://docs.brightdata.com/products/serp-api/features.md (`x-unblock-resolve-links`, about 37 to 42 s more at 10; `brd_json=parsed_light`)
- Tavily: https://docs.tavily.com/documentation/api-reference/endpoint/usage.md, /documentation/rate-limits.md (`/usage`: 10 readings in 10 minutes)
