#!/bin/bash
# Runs every test of the gateway with fake providers only. Use: bash tests/run_all.sh [--strict]
# Something skipped is never counted as passed; with --strict it also fails the run.
set -u
root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root" || exit 1

part() {
    case $1 in
        build) scripts/b build gatewayd.main -o "$logs/gatewayd" ;;
        gatewayd_smoke) /bin/bash apps/gatewayd/smoke.sh ;;
        joined) python3 tests/joined.py "$logs/gatewayd" ;;
        bridge)
            if [ -f apps/gatewayd/bridge/smoke.sh ]; then
                /bin/bash apps/gatewayd/bridge/smoke.sh
            else
                echo "SKIP bridge: apps/gatewayd/bridge/smoke.sh does not exist yet"
            fi ;;
        tls) scripts/b build tls_check.main -o "$logs/tls_check" && python3 tests/tls/check.py "$logs/tls_check" ;;
        scripts) python3 scripts/import_keys.py --selftest && python3 evals/compare_search.py selftest ;;
        conformance) /bin/bash tests/conformance/run.sh "$logs/gatewayd" ;;
        *)
            folder=$(ls -d packages/"$1"/ apps/"$1"/ 2>/dev/null)
            if scripts/b test "$folder" --list >"$logs/$1.list" 2>&1; then
                scripts/b test "$folder"
            elif grep -q '^refused : no matching tests$' "$logs/$1.list"; then
                echo "no tests"
            else
                cat "$logs/$1.list"
                return 1
            fi ;;
    esac
}

run_part() {
    SECONDS=0
    part "$1" >"$logs/$1.log" 2>&1 </dev/null
    echo $? >"$logs/$1.code"
    echo "$SECONDS" >"$logs/$1.seconds"
}

if [ "${1:-}" = --part ]; then
    logs=$2
    run_part "$3"
    exit 0
fi

strict=${1:-}
[ -z "$strict" ] || [ "$strict" = --strict ] || { echo "use: run_all.sh [--strict]"; exit 2; }
for name in $(env | sed -n 's/^\(GATEWAY_[A-Z_]*\)=.*/\1/p'); do unset "$name"; done
export PYTHONDONTWRITEBYTECODE=1

logs=$(mktemp -d /tmp/gateway-tests.XXXXXX)
bad=0
skips=0

run_part build
if [ "$(cat "$logs/build.code")" != 0 ]; then
    tail -30 "$logs/build.log"
    echo "FAIL build; logs in $logs"
    exit 1
fi

# The slowest first, so that none of them is left running alone at the end.
parts="gatewayd_smoke gatewayd joined bridge conformance tls scripts"
for folder in packages/*/ apps/*/; do
    name=$(basename "$folder")
    [ "$name" = gatewayd ] || parts="$parts $name"
done
printf '%s\n' $parts | xargs -P 4 -n 1 /bin/bash tests/run_all.sh --part "$logs"

printf '%-22s %-9s %s\n' part result seconds
for name in build $parts; do
    code=$(cat "$logs/$name.code" 2>/dev/null)
    result=ok
    if [ "$code" != 0 ]; then
        result=FAIL
        bad=1
    elif grep -q '^SKIP ' "$logs/$name.log"; then
        result=SKIP
        grep -q '^ok ' "$logs/$name.log" && result="ok+SKIP"
        skips=1
    elif [ "$(cat "$logs/$name.log")" = "no tests" ]; then
        result="no tests"
    fi
    printf '%-22s %-9s %s\n' "$name" "$result" "$(cat "$logs/$name.seconds" 2>/dev/null)"
done
echo
cat "$logs"/*.log | grep '^SKIP '
python3 tests/check_rows.py tests/required.md tests/rows.tsv "$logs" || bad=1

for name in $parts; do
    [ "$(cat "$logs/$name.code" 2>/dev/null)" = 0 ] && continue
    printf '\n== %s, last 30 lines\n' "$name"
    tail -30 "$logs/$name.log"
done
if [ "$strict" = --strict ] && [ "$skips" = 1 ]; then
    echo "FAIL something was skipped, and --strict allows no skips"
    bad=1
fi
if [ "$bad" = 0 ]; then
    rm -rf "$logs"
    echo "passed in $SECONDS s"
else
    echo "FAILED; logs in $logs"
fi
exit "$bad"
