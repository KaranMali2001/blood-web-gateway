# Sources

All read on 1 Jan 2027.

- <https://docs.octen.ai/api-reference/search.md>, <https://docs.octen.ai/capabilities/web-search.md>: fields and limits
- <https://docs.octen.ai/api-reference/extract.md>: `max_age_seconds` is at least 300
- <https://docs.octen.ai/resources/error-codes.md>: 403 messages and failed pages
- <https://docs.octen.ai/resources/rate-limits.md>: 10 web searches per second on the free plan
- <https://docs.octen.ai/overview/pricing.md>: $1 per 1,000 web searches

Seen live on 1 Jan 2027: a bare domain in `include_domains` also matches its subdomains, and `exclude_domains` seemed to drop them too (not in the docs). Extract returns 403 for an account without a payment method.
