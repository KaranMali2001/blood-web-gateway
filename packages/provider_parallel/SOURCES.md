# Sources

All read on 1 Jan 2027.

- <https://docs.parallel.ai/api-reference/search/web.md>, <https://docs.parallel.ai/api-reference/extract/extract.md>: fields
- <https://docs.parallel.ai/search/modes.md>, <https://docs.parallel.ai/extract/modes.md>: modes, page error types
- <https://docs.parallel.ai/search/best-practices.md>: query and objective lengths
- <https://docs.parallel.ai/search/advanced-search-settings.md>: countries, 20 results at most
- <https://docs.parallel.ai/extract/advanced-extract-settings.md>: page age; an older copy comes back unless `disable_cache_fallback` is true
- <https://docs.parallel.ai/extract/extract-migration-guide.md>: excerpts cannot be switched off
- <https://docs.parallel.ai/resources/source-policy.md>: domain filters, `after_date`
- <https://docs.parallel.ai/getting-started/pricing.md>: $1 per 1,000 searches or pages in the cheap modes, and $0.001 for each result above 10
- <https://parallel.ai/pricing>: $5 free each month for an account with a card
- <https://docs.parallel.ai/getting-started/rate-limits.md>
- <https://docs.parallel.ai/resources/warnings-and-errors.md>, <https://docs.parallel.ai/resources/faqs.md>: no wording for a used-up quota on 429; spend limits never block a call

Seen live on 1 Jan 2027, not in the docs: `max_chars_per_result: 1` cuts the excerpts to one character, a page read with full text is still billed as one `sku_extract_excerpts`, and a page that answers 404 comes back with error type `http_error` and an empty `usage`.
