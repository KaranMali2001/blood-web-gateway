# Jina sources

Checked 1 Jan 2027.

- https://s.jina.ai/openapi.json
- https://r.jina.ai/openapi.json
- https://docs.jina.ai/llms.txt
- https://jina.ai/reader/
- https://github.com/jina-ai/reader (`src/api/searcher.ts`, `src/api/crawler.ts`, `src/services/snapshot-formatter.ts`)
- https://raw.githubusercontent.com/jina-ai/reader/main/README.md

`fixtures/` is built from these documents, not captured from live replies. Two parts come from observed replies instead: the balance text, which Jina does not document, and `finalUrl` in a read, which the schema lists without explaining.
