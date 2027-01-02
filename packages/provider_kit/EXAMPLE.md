# Adapter example: `lib.blood`, then `tests/lib_tests.blood`. Copy `package.blood` from your stub; use your own `ProviderId`.

Build a request body with `std.json.object()` and push a field only when it has a value. A derived struct writes `None` as `null` unless the field has `@std.Json(omit_empty)` (tested in `tests/provider_kit_tests.blood`), and a `bool` or number cannot have it. Derive structs for replies only.

`not_applied` and `post_filtered` take only the names in `provider_kit.hint_names()`.

Shared helpers: `check_mode` (first line of `search` and `fetch`), `clean_domains` (before sending a domain list), `country_code`, `language_code`, `base_language`, `max_age_hours`, `page_timeout_s`, `rfc3339_ms`, `non_empty`; for hits, in this order: `Link` with `web_hits`, `guard_domains` (gives `post_filtered` and `not_applied`; `sent: false` for a list the provider has no field for), `top_hits`.

```blood
namespace provider_sample

@derive(std.Json)
priv struct Hit { title: Option<str>, @std.Json(rename: "link") url: Option<str>, text: Option<str> }
@derive(std.Json)
priv struct Found { results: Vec<Hit>, @std.Json(rename: "costUsd") cost: Option<f64> }

pub fn capabilities() -> core.Capabilities {
    core.Capabilities { search: core.OpCaps { supported: true, country: true, freshness: true, max_results: 20 } }
}

pub fn estimate_search(_req: core.SearchRequest) -> Vec<core.Usage> {
    [core.Usage { unit: .MicroUsd, amount: 7_000, exact: false }]
}

priv fn special(_status: u16, body: str) -> Option<core.ErrorKind> {
    if body.contains("\"error\":\"out of credits\"") { .Some(.QuotaExhausted) } else { .None }
}

pub fn search(cfg: core.ProviderConfig, req: core.SearchRequest) -> core.Reply<Vec<core.SearchHit>> needs { http.Client, std.sys.Clock } fails { core.ProviderError } {
    provider_kit.check_mode(.Exa, req.mode, [])?
    let not_applied: Vec<str> = []
    if req.language is .Some(_) { not_applied.push("language") }
    let ask = std.json.object()
    ask.push("query", provider_kit.json_value(req.query))
    ask.push("numResults", provider_kit.json_value(req.num_results))
    if req.country is .Some(c) {
        match provider_kit.country_code(c) {
            .Some(code) => ask.push("country", provider_kit.json_value(code)),
            .None => not_applied.push("country"),
        }
    }
    if req.freshness_days is .Some(d) { ask.push("since", provider_kit.json_value(provider_kit.date_days_ago(d))) }
    let res = provider_kit.send(cfg, provider_kit.Call {
        url: "https://api.sample.com/search", auth: .Header { name: "x-api-key" },
        body_json: .Some(ask.finish().encode()), timeout_ms: req.timeout_ms,
    }, special)?
    let found = provider_kit.decode<Found>(res)?
    let links: Vec<provider_kit.Link> = []
    for h in found.results {
        links.push(provider_kit.Link { url: h.url.clone(), title: h.title.clone(), text: h.text.clone() })
    }
    let (hits, dropped) = provider_kit.web_hits(links, .Exa)
    let usage: Vec<core.Usage> = []
    if found.cost is .Some(usd) { usage.push(core.Usage { unit: .MicroUsd, amount: provider_kit.micro_usd(usd), exact: true }) }
    core.Reply { value: provider_kit.top_hits(move hits, req.num_results), usage: move usage, not_applied: move not_applied, dropped }
}
```
```blood
namespace provider_sample

test "search maps the request and the reply" {
    let ok = provider_kit.reply(200, "{\"results\":[{\"link\":\"https://a.com\",\"text\":\" hi \"}],\"costUsd\":0.007}")
    provide { provider_kit.FixedWall(provider_kit.TEST_WALL_NS), http.Client.Stub(provider_kit.stub(move ok)) } {
        let r = search(provider_kit.test_config(), core.SearchRequest { query: "q", num_results: 3 })?
        assert r.value[0].url == "https://a.com" && r.value[0].title == "https://a.com" && r.value[0].snippet == "hi"
        assert r.usage == [core.Usage { unit: .MicroUsd, amount: 7_000, exact: true }]
        assert http.ClientStubCtrl.requests()[0].body is .Json { data: "{\"query\":\"q\",\"numResults\":3}" }
    }
}

test "freshness sends the cutoff date" {
    provide { provider_kit.FixedWall(provider_kit.TEST_WALL_NS), http.Client.Stub(provider_kit.stub(provider_kit.reply(200, "{\"results\":[]}"))) } {
        let _ = search(provider_kit.test_config(), core.SearchRequest { query: "q", num_results: 3, freshness_days: .Some(7) })?
        assert http.ClientStubCtrl.requests()[0].body is .Json { data: "{\"query\":\"q\",\"numResults\":3,\"since\":\"2026-12-25\"}" }
    }
}

test "every error case maps and hides the key" {
    let cases = provider_kit.error_cases()
    cases.push(provider_kit.ErrorCase { name: "no credits", reply: provider_kit.reply(200, "{\"error\":\"out of credits\"}"), kind: .QuotaExhausted })
    cases.push(provider_kit.ErrorCase { name: "missing field", reply: provider_kit.reply(200, "{}"), kind: .BadReply })
    for c in cases {
        provide { provider_kit.FixedWall(provider_kit.TEST_WALL_NS), http.Client.Stub(provider_kit.stub(c.reply.clone())) } {
            let e = provider_kit.error_of(try search(provider_kit.test_config(), core.SearchRequest { query: "q" }))
            assert provider_kit.error_problem(c, e) == .None
        }
    }
}
```
