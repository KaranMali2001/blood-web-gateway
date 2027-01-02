# Jina sources

Checked 1 Jan 2027.

- https://s.jina.ai/openapi.json
- https://r.jina.ai/openapi.json
- https://docs.jina.ai/llms.txt
- https://jina.ai/reader/
- https://github.com/jina-ai/reader (`src/api/searcher.ts`, `src/api/crawler.ts`, `src/services/snapshot-formatter.ts`)
- https://raw.githubusercontent.com/jina-ai/reader/main/README.md

`tests/fixtures/` is built from these documents, not captured from live replies. Two parts come from observed replies instead: the balance text, which Jina does not document, and `finalUrl` in a read, which the schema lists without explaining.

Read again on 1 Jan 2027, with <https://r.jina.ai/llms-full.txt>: `X-Max-Tokens` truncates a page, `X-Token-Budget` rejects it with 409. `X-Cache-Tolerance` is the acceptable cache age in seconds.

Seen live on 1 Jan 2027: Moby Dick with `X-Max-Tokens: 100000` came back cut, billed as exactly 100,000 tokens. Nothing in the documented reply marks a cut page, so the adapter reads it from the token count. `read_shortened.json` holds the title, the first lines and the count of that reply; the rest of its shape follows the documents.
