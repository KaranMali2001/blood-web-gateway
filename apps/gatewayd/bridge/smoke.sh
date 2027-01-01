#!/bin/bash
# Checks the STDIO bridge, the gateway with many calls at once, late results, and the install scripts in temporary folders, without real keys or launchd.
set -u
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../../.." && pwd)
dir=$(mktemp -d)
pids=()
cleanup() {
    for pid in ${pids[@]+"${pids[@]}"}; do kill -INT "$pid" 2>/dev/null && wait "$pid"; done
    rm -rf "$dir"
}
trap cleanup EXIT

"$root/scripts/b" build gatewayd.main -o "$dir/gatewayd" >"$dir/build.log" 2>&1 || { tail -30 "$dir/build.log"; echo "FAIL build"; exit 1; }
python3 "$here/check_bridge.py" "$dir/gatewayd" >"$dir/bridge.log" 2>&1 &
pids+=($!)
python3 "$here/check_load.py" "$dir/gatewayd" >"$dir/load.log" 2>&1 &
pids+=($!)
python3 "$here/check_late.py" "$dir/gatewayd" >"$dir/late.log" 2>&1 &
pids+=($!)
python3 "$here/check_install.py" >"$dir/install.log" 2>&1 &
pids+=($!)
bad=0
for pid in "${pids[@]}"; do wait "$pid" || bad=1; done
pids=()
cat "$dir/bridge.log" "$dir/load.log" "$dir/late.log" "$dir/install.log"
[ "$bad" = 0 ] && echo "bridge smoke passed"
exit "$bad"
