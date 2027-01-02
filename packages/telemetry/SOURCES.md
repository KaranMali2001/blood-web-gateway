# Sources

Read on 2 Jan 2027.

- <https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/mcp/README.md> and `mcp/registry/spans/mcp.server.md` there: span name `tools/call {tool}`, kind Server, `mcp.method.name`, `gen_ai.tool.name`, `error.type` only on failure. Still marked "Development"
- <https://opentelemetry.io/docs/specs/semconv/http/http-spans/>: kind Client, `http.response.status_code`, status left unset on success
- <https://opentelemetry.io/docs/specs/semconv/registry/attributes/error/>: `error.type`, with `_OTHER` for an unknown kind
- <https://opentelemetry.io/docs/specs/semconv/registry/attributes/service/>: `service.name`, `service.version`

Left out on purpose: the standard asks for `server.address`, `url.full` and the error text as the status description. The gateway never records a URL, a domain or an error message.

Names without a standard one start with `gateway.`.
