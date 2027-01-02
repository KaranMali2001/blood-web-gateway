#!/bin/bash
# Drives the built gatewayd over its command line and HTTP, on 127.0.0.1 only, without real keys.
set -u
root=$(cd "$(dirname "$0")/../.." && pwd)
dir=$(mktemp -d)
pid=""
join=""
cleanup() {
    [ -n "$pid" ] && kill -9 "$pid" 2>/dev/null
    [ -n "$join" ] && kill -INT "$join" 2>/dev/null && wait "$join"
    rm -rf "$dir"
}
trap cleanup EXIT
fail() { echo "FAIL $1"; exit 1; }
same() { [ "$2" = "$3" ] && echo "ok   $1" || fail "$1: wanted '$3', got '$2'"; }

bin="$dir/gatewayd"
"$root/scripts/b" build gatewayd.main -o "$bin" >"$dir/build.log" 2>&1 || { tail -30 "$dir/build.log"; fail build; }

python3 "$root/tests/gatewayd/check_daemon.py" "$bin" >"$dir/join.log" 2>&1 &
join=$!

mkdir -m 700 "$dir/config"
cp "$root/config/gateway.example.toml" "$dir/config/gateway.toml"
export GATEWAY_CONFIG_DIR="$dir/config" GATEWAY_DATA_DIR="$dir/data" GATEWAY_PORT=0
"$bin" serve 2>"$dir/log" &
pid=$!
port=""
for _ in $(seq 100); do
    port=$(sed -n 's/^listening on 127\.0\.0\.1:\([0-9]*\)$/\1/p' "$dir/log")
    [ -n "$port" ] && break
    sleep 0.05
done
[ -n "$port" ] || { cat "$dir/log"; fail "no listening line"; }
token=$(cat "$dir/config/token")
same "token file is private" "$(python3 -c 'import os,sys; print(oct(os.stat(sys.argv[1]).st_mode & 0o777))' "$dir/config/token")" 0o600

url="http://127.0.0.1:$port/mcp"
printf 'header = "Authorization: Bearer %s"\n' "$token" >"$dir/auth"
chmod 600 "$dir/auth"
json=(-H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream')
code() { curl -s -m 10 -o /dev/null -w '%{http_code}' "$@"; }

# The handshake of clients older than revision 2026-07-28.
session=$(curl -s -m 10 -K "$dir/auth" "${json[@]}" -D - -o /dev/null "$url" -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"smoke","version":"1"}}}' | tr -d '\r' | sed -n 's/^[Mm]cp-[Ss]ession-[Ii]d: //p')
[ -n "$session" ] || fail "no session"
old=("${json[@]}" -H "Mcp-Session-Id: $session" -H 'MCP-Protocol-Version: 2025-06-18')
same "initialized" "$(code -K "$dir/auth" "${old[@]}" "$url" -d '{"jsonrpc":"2.0","method":"notifications/initialized"}')" 202
same "six tools for an older client" "$(curl -s -m 10 -K "$dir/auth" "${old[@]}" "$url" -d '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' | python3 -c 'import json,sys; print(len(json.load(sys.stdin)["result"]["tools"]))')" 6
same "unknown tool is a JSON-RPC error" "$(curl -s -m 10 -K "$dir/auth" "${old[@]}" "$url" -d '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"nope","arguments":{}}}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["error"]["code"])')" -32602

same "no token" "$(code "${json[@]}" "$url" -d '{}')" 401
same "foreign page on /mcp" "$(code -K "$dir/auth" "${old[@]}" -H 'Origin: https://evil.example' "$url" -d '{"jsonrpc":"2.0","id":4,"method":"tools/list"}')" 403
same "foreign page on the admin route" "$(code -K "$dir/auth" "${json[@]}" -H 'Origin: https://evil.example' "http://127.0.0.1:$port/admin/cache/clear" -d '{"all":true}')" 403
same "GET" "$(code -K "$dir/auth" "$url")" 405

"$bin" serve 2>"$dir/second"
same "second daemon" "$?" 3
"$bin" serve --launchd 2>/dev/null
same "second daemon under launchd" "$?" 0
same "cache clear" "$(GATEWAY_PORT=$port "$bin" cache clear --all)" "Cleared 0 saved results."
"$bin" cache clear 2>/dev/null
same "cache clear without a filter" "$?" 2

kill -TERM "$pid"
started=$SECONDS
wait "$pid"
same "stop" "$?" 0
pid=""
[ $((SECONDS - started)) -le 5 ] || fail "the stop took more than 5 seconds"
GATEWAY_PORT=$port "$bin" cache clear --all 2>/dev/null
same "cache clear without a daemon" "$?" 4
grep -q "$token" "$dir/log" "$dir/second" && fail "the token is in the log"

chmod 644 "$dir/config/token"
"$bin" serve 2>"$dir/open"
same "token file others can read" "$?" 2

wait "$join"
joined=$?
join=""
cat "$dir/join.log"
[ "$joined" = 0 ] || fail "the joined checks"
echo "smoke passed"
