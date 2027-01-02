# Sources

All read on 1 Jan 2027.

- <https://exa.ai/docs/exa-spec.yaml>: fields and limits
- <https://exa.ai/docs/reference/search.md>
- <https://exa.ai/docs/search/quickstart.md>: domain filters, cached copies, what `lite` takes and refuses
- <https://exa.ai/docs/changelog>: `lite` since 19 Oct 2026
- <https://exa.ai/docs/contents/quickstart.md>: page statuses. With a page age above 0, a failed fresh read returns the latest cached copy, whatever its age; some domains are only ever read from the cache. So only `crawled` is live
- <https://exa.ai/docs/admin/error-codes.md>: error and status tags
- <https://exa.ai/docs/admin/pricing.md>: $4 per 1,000 `lite` searches, $7 for `auto`, and $0.001 for each result above 10
- <https://exa.ai/docs/admin/billing.md>: free plan and rate limits

Seen live on 1 Jan 2027, not in the docs: a bare domain in `includeDomains` also matches its subdomains, and `excludeDomains` seemed to drop them too. A `lite` search with domain filters, a start date and a country cost $0.004. An `auto` search with both highlights and page text cost $0.007, so the text was free for 3 results.

`tests/fixtures/search_lite.json` is `search.json` with the cost of that live `lite` call: the docs say the reply has the same shape.

## Page text with a search

Read on 2 Jan 2027:

- <https://exa.ai/docs/search/quickstart.md>: `text`, `highlights` or both come at no extra cost, and `lite` takes both with all their options
- <https://exa.ai/docs/reference/search.md>: `text` is "the full content text", and `text.maxCharacters` (up to 1,000,000) is the "maximum character limit for the full page text". Nothing in the reply says that a text was cut, and the docs don't say in so many words that a shorter text is whole
- <https://exa.ai/docs/contents/quickstart.md>: "Text from a long PDF can stop before the last page", so a PDF is never complete. Only its address can show that a result is a PDF

Six live searches with 10 results each on 2 Jan 2027. The text cost nothing extra: `lite` $0.004 and `auto` $0.007, with and without it.

| Question | Type | Without text | With text |
|---|---|---|---|
| 1 | `lite` | 560 ms, 28 KB | 1,185 ms, 210 KB |
| 2 | `lite` | 536 ms, 30 KB | 1,163 ms, 105 KB |
| 3 | `auto` | 876 ms, 28 KB | 1,027 ms, 248 KB |

Of the 30 texts one was over 50,000 characters, with 60,105, and another was cut at a limit of 50,000: it had exactly 50,000.

So a quick `lite` search doesn't ask for the text. A background job does, because it reads the pages next.
