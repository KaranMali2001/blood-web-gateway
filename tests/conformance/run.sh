#!/bin/bash
# The official MCP conformance tool against a built gatewayd. Use: run.sh BINARY
# The daemon gets no provider keys, so every provider is off and none is called.
set -u
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
bin=$1
dir=$(mktemp -d /tmp/gateway-conformance.XXXXXX)
daemon=""
front=""
stop_front() {
    [ -n "$front" ] && exec 3>&- && wait "$front"
    front=""
}
cleanup() {
    stop_front
    [ -n "$daemon" ] && kill -9 "$daemon" 2>/dev/null && wait "$daemon" 2>/dev/null
    rm -rf "$dir"
}
trap cleanup EXIT
trap 'exit 1' INT TERM
fail() { echo "FAIL $1"; exit 1; }

for name in $(env | sed -n 's/^\(GATEWAY_[A-Z_]*\)=.*/\1/p'); do unset "$name"; done
(cd "$here" && npm ci --ignore-scripts --no-audit --no-fund) >"$dir/npm.log" 2>&1 </dev/null || { tail -15 "$dir/npm.log"; fail "npm ci"; }

mkdir -m 700 "$dir/config"
cp "$root/config/gateway.example.toml" "$dir/config/gateway.toml"
: >"$dir/usage.jsonl"
export GATEWAY_CONFIG_DIR="$dir/config" GATEWAY_DATA_DIR="$dir/data" GATEWAY_USAGE_FILE="$dir/usage.jsonl"
GATEWAY_PORT=0 "$bin" serve 2>"$dir/log" </dev/null &
daemon=$!

# $1 file, $2 sed script that prints the port
wait_port() {
    port=""
    for _ in $(seq 200); do
        port=$(sed -n "$2" "$1")
        [ -n "$port" ] && return
        sleep 0.05
    done
    cat "$1" "$dir/log"
    fail "no port in 10 seconds"
}

# The front ends when the writing end of its stdin, descriptor 3, closes.
start_front() {
    rm -f "$dir/in" "$dir/port"
    mkfifo "$dir/in"
    python3 "$here/front.py" "$@" <"$dir/in" >"$dir/port" 2>"$dir/front.log" &
    front=$!
    exec 3>"$dir/in"
    wait_port "$dir/port" '/^[0-9]*$/p'
}

bad=0
# $1 leg, $2 revision, then the scenarios
run() {
    leg=$1 revision=$2
    shift 2
    for scenario in "$@"; do
        if "$here/node_modules/.bin/conformance" server --url "http://localhost:$port/mcp" --scenario "$scenario" \
            --spec-version "$revision" --expected-failures "$here/known.yml" -o "$dir/results" >"$dir/tool.log" 2>&1 3>&- </dev/null
        then
            echo "ok   conformance $leg $revision $scenario"
        else
            echo "FAIL conformance $leg $revision $scenario"
            tail -15 "$dir/tool.log"
            tail -5 "$dir/front.log"
            leg_bad=1
            bad=1
        fi
    done
}

wait_port "$dir/log" 's/^listening on 127\.0\.0\.1:\([0-9]*\)$/\1/p'
gateway=$port

leg_bad=0
start_front http "$gateway" "$dir/config/token"
run http 2025-11-25 server-initialize ping tools-list server-session-lifecycle server-sse-multiple-streams dns-rebinding-protection
run http 2026-07-28 server-stateless tools-list caching http-header-validation server-sse-multiple-streams dns-rebinding-protection
stop_front
[ "$leg_bad" = 0 ] && echo "ok   conformance http"

GATEWAY_PORT=$gateway "$bin" stdio </dev/null >/dev/null 2>"$dir/stdio.log"
if [ $? = 2 ] && grep -q '^use: gatewayd serve' "$dir/stdio.log" && ! grep -q 'gatewayd stdio' "$dir/stdio.log"; then
    echo "SKIP conformance stdio: this build has no stdio command"
    exit "$bad"
fi
leg_bad=0
GATEWAY_PORT=$gateway start_front stdio "$bin" stdio
run stdio 2025-11-25 server-initialize ping tools-list
run stdio 2026-07-28 tools-list caching
stop_front
[ "$leg_bad" = 0 ] && echo "ok   conformance stdio"
exit "$bad"
