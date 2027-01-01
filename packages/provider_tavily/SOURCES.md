# Sources

All read on 1 Jan 2027.

- <https://docs.tavily.com/documentation/api-reference/openapi.json>: fields, limits and country names
- <https://docs.tavily.com/documentation/api-reference/endpoint/search.md>
- <https://docs.tavily.com/documentation/api-reference/endpoint/extract.md>
- <https://docs.tavily.com/documentation/api-reference/endpoint/map.md>
- <https://docs.tavily.com/documentation/api-reference/endpoint/crawl.md>
- <https://docs.tavily.com/documentation/api-reference/endpoint/usage.md>
- <https://docs.tavily.com/documentation/api-credits.md>
- <https://docs.tavily.com/documentation/rate-limits.md>
- <https://docs.tavily.com/faq/faq.md>: monthly reset

Seen live on 1 Jan 2027, not in the docs: a map with `allow_external: false` still returns subdomains, `exclude_domains` with a bare domain seemed to drop its subdomains too, and `zh-cn` is accepted as a language.

Read again on 1 Jan 2027: extract has no option for the age of a page and its reply does not tell the age.

Read again on 1 Jan 2027 (api-credits.md, endpoint/usage.md, rate-limits.md): a basic search costs 1 credit, five successful basic page reads cost 1 credit, `/usage` allows 10 requests in 10 minutes and gives no renewal date.

Each page read is charged 200 thousandths of a credit, whatever the reply says. Five single reads on 1 Jan 2027 reported 1, 0, 0, 0 and 0 credits, so a reply's number is not the cost of its read. 200 is right for every full group of five and errs low inside one: after the first read Tavily has taken a whole credit and we count a fifth, so our count is at most 800 thousandths too low while groups carry over between calls. The next `/usage` reading corrects that, because the store uses the lower of both balances. A count that is too high would not be corrected.
