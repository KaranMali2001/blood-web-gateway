#!/bin/bash
# Installs gatewayd for this user. Use: bash scripts/install.sh [--dry-run] [--home DIR] [--keys FILE] [--import-keys] [--load]
set -euo pipefail
umask 077

here=$(cd "$(dirname "$0")/.." && pwd)
label=local.blood-web-gateway
service="gui/$(id -u)/$label"
stop() { echo "install: $2" >&2; exit "$1"; }

dry="" import="" load="" keys="" home=$HOME
while [ $# -gt 0 ]; do
    case $1 in
        --dry-run) dry=1 ;;
        --import-keys) import=1 ;;
        --load) load=1 ;;
        --home | --keys)
            [ $# -gt 1 ] && [ -n "$2" ] || stop 2 "$1 needs a value"
            if [ "$1" = --home ]; then home=$2; else keys=$2; fi
            shift ;;
        *) stop 2 "unknown option $1" ;;
    esac
    shift
done

[ "$(uname -s)" = Darwin ] || stop 1 "this works only on macOS"
command -v python3 >/dev/null || stop 1 "python3 is missing"
[ -d "$home" ] || stop 2 "$home is not a folder"
home=$(cd "$home" && pwd -P)
[ -z "$load" ] || [ "$home" -ef "$HOME" ] || stop 2 "--load works only for your own home folder"
# The keys and the spending so far are in the main checkout, also when this runs from a worktree.
root=$(git -C "$here" rev-parse --path-format=absolute --git-common-dir 2>/dev/null) && root=$(dirname "$root") || root=$here
keys=${keys:-$root/.env}
config="$home/.config/blood-web-gateway"
data="$home/.local/share/blood-web-gateway"
binary="$home/.local/bin/gatewayd"
plist="$home/Library/LaunchAgents/$label.plist"
log="$data/gatewayd.log"

run() {
    if [ -n "$dry" ]; then printf 'would run:'; printf ' %q' "$@"; echo; else "$@"; fi
}

# Refuses what gatewayd would refuse at its start.
check_private() {
    python3 - "$1" <<'PY' || stop 1 "$1 must be a real folder that only you can open. Run: chmod 700 '$1'"
import os, stat, sys
try:
    mode = os.lstat(sys.argv[1]).st_mode
except FileNotFoundError:
    sys.exit(0)
sys.exit(0 if stat.S_ISDIR(mode) and not mode & 0o077 else 1)
PY
}

copy_file() { # FROM TO MODE
    # A link left at the temporary name would send the copy into the file it points to.
    run rm -f "$2.new"
    run cp "$1" "$2.new"
    run chmod "$3" "$2.new"
    run mv -f "$2.new" "$2"
}

fill_plist() {
    python3 - "$here/scripts/launchd/$label.plist" "$plist.new" "$binary" "$log" <<'PY'
import plistlib, sys
template, target, binary, log = sys.argv[1:]
with open(template, "rb") as f:
    job = plistlib.load(f)
job["ProgramArguments"][0], job["StandardErrorPath"] = binary, log
with open(target, "wb") as f:
    plistlib.dump(job, f)
PY
}

wait_until_gone() {
    for _ in $(seq 50); do
        launchctl print "$service" >/dev/null 2>&1 || return 0
        sleep 0.5
    done
    stop 1 "the old service did not stop in 25 seconds"
}

read_port() {
    port=$(sed -n 's/^port *= *\([0-9_]*\).*/\1/p' "$config/gateway.toml" | tr -d _ | head -1)
    port=${port:-43127}
}

ask() { curl -q --noproxy '*' -s -m 2 -o /dev/null -w '%{http_code}' -X POST "http://127.0.0.1:$port/mcp"; }

need_free_port() {
    local result=0
    read_port
    ask >/dev/null || result=$?
    # 7 is curl's "could not connect"; anything else means that a program took the connection.
    [ "$result" = 7 ] || stop 1 "another program already uses port $port, so the service was not started. Find it with: lsof -nP -iTCP:$port -sTCP:LISTEN. Stop it, then run this again"
}

# `launchctl print` is documented as unstable; the columns of `launchctl list` (PID, status, label) are documented.
launchd_runs_it() {
    local pid
    pid=$(launchctl list | awk -v label="$label" '$3 == label { print $1 }')
    case $pid in '' | *[!0-9]*) return 1 ;; esac
    /usr/sbin/lsof -nP -a -p "$pid" -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1
}

wait_until_up() {
    read_port
    for _ in $(seq 40); do
        if [ "$(ask || true)" = 401 ] && launchd_runs_it; then return 0; fi
        sleep 0.5
    done
    stop 1 "launchd did not get gatewayd to answer on port $port in 20 seconds. Look in $log"
}

check_private "$config"
check_private "$data"
for file in "$config/gateway.toml" "$config/usage.jsonl" "$binary" "$plist"; do
    [ ! -d "$file" ] || stop 1 "$file is a folder, but a file belongs there. Move it away"
done

build=$(mktemp -d)
trap 'rm -rf "$build"' EXIT
echo "building gatewayd"
run "$here/scripts/b" build gatewayd.main -o "$build/gatewayd"

echo "folders: $config and $data"
for folder in "$config" "$data"; do
    [ -d "$folder" ] || { run mkdir -p "$(dirname "$folder")"; run mkdir -m 700 "$folder"; }
done

if [ -e "$config/gateway.toml" ]; then
    echo "settings kept"
else
    echo "settings: new $config/gateway.toml"
    copy_file "$here/config/gateway.example.toml" "$config/gateway.toml" 600
fi

if [ -n "$import" ] || [ ! -e "$config/secrets.json" ]; then
    echo "keys: from $keys"
    run python3 "$here/scripts/import_keys.py" --from "$keys" --to "$config/secrets.json"
else
    echo "keys kept"
fi

if [ -e "$root/evals/usage.jsonl" ]; then
    echo "spending so far: copied to $config/usage.jsonl"
    copy_file "$root/evals/usage.jsonl" "$config/usage.jsonl" 600
else
    echo "spending so far: none"
fi

echo "program: $binary"
run mkdir -p "$(dirname "$binary")"
copy_file "$build/gatewayd" "$binary" 755

echo "service file: $plist"
run mkdir -p "$(dirname "$plist")"
run rm -f "$plist.new"
run fill_plist
run plutil -lint "$plist.new"
run chmod 644 "$plist.new"
run mv -f "$plist.new" "$plist"

if [ -z "$load" ]; then
    echo "Not started. Run again with --load to start it at login."
    exit 0
fi
if launchctl print "$service" >/dev/null 2>&1; then
    echo "stopping the old service"
    # It may report "in progress"; the wait below decides.
    run launchctl bootout "$service" || true
    run wait_until_gone
fi
run need_free_port
echo "starting the service"
run launchctl bootstrap "gui/$(id -u)" "$plist"
run wait_until_up
if [ -z "$dry" ]; then echo "gatewayd runs and starts at login"; fi
