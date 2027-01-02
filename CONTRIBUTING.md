# Contributing

Small fixes are welcome as pull requests. For anything larger, open an issue first, so that we can agree on it before you spend time.

## Set up

Install the Blood compiler as the [README](README.md#install-the-blood-compiler) describes. Always call it through `scripts/b`: it uses the right version, keeps the build data of each checkout apart and runs at most four compilers at once.

```sh
scripts/b check
scripts/b build gatewayd.main -o /tmp/gatewayd
```

The full test run also needs:

- Python 3.11 or newer (tested with 3.15);
- Node.js 22 or newer with `npm` (tested with 24), for the official MCP conformance tool;
- OpenSSL 3.5 or newer as `openssl`. The one that comes with macOS is LibreSSL and can't make the test certificates.

With Homebrew: `brew install python node openssl`.

## Check your change

```sh
scripts/b test packages/router/    # one package
bash tests/run_all.sh --strict     # everything
```

Tests are in two places:

- `tests/` checks the finished program from outside. `tests/gatewayd` starts the real gateway with fake providers and calls it as a client would. It is in Python and bash, so that it shares no code with the gateway. `tests/conformance` runs the official MCP tool, and `tests/tls` checks that bad certificates are refused.
- `packages/<name>/tests/` and `apps/<name>/tests/` check one package. They are in Blood and next to the code, because Blood compiles a test only as part of its package. Sample replies are in `tests/fixtures/` there.

The tests use made-up keys and a fake provider server. Never put a real key, or a provider's real reply, into the repository: write small made-up fixtures with the same fields.

[tests/required.md](tests/required.md) lists what must always be tested, and `tests/rows.tsv` names the tests that prove each line. If you rename one of those tests, change its name there too.

To look at the dashboard with made-up data:

```sh
python3 scripts/dashboard_demo.py /tmp/gatewayd
```

[live_check](apps/live_check/README.md) calls one real provider with your own key. It can use up your quota.

## Style

- Plain words in every text that a person or an agent reads.
- Few comments. Say why, not what.
- No new dependency without an issue first.

## Add a provider

1. Copy a small adapter, such as `packages/provider_serpapi`, and follow [EXAMPLE.md](packages/provider_kit/EXAMPLE.md). An adapter says what it can do (`capabilities`), what a call will cost (`estimate_search` and so on) and makes the calls. Use `provider_kit.send`, so that timeouts, size limits and error kinds are the same everywhere.
2. Write down the provider's own error codes for "no quota left" and "bad key" in the adapter, with a test for each. List the documents that you used in `SOURCES.md`.
3. Add its name to `ProviderId` in `packages/core/types.blood`. The compiler then shows most of the places that need it, such as `packages/registry`.
4. Add it by hand to:
   - `packages/registry/package.blood`;
   - the default accounts, limits and levels in `packages/safety`;
   - the names and colours in `apps/gatewayd/dashboard_page.blood`;
   - `config/gateway.example.toml`, with its price, free allowance and the page that says so;
   - `.env.example` and `scripts/import_keys.py`;
   - `tests/gatewayd/daemon_client.py` and `tests/gatewayd/fake_providers.py`, for the tests.
5. Run everything with `--strict`.

## Security problems

Don't open an issue. See [SECURITY.md](SECURITY.md).
