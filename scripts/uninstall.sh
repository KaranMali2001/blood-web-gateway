#!/bin/bash
# Removes gatewayd for this user. Use: bash scripts/uninstall.sh [--dry-run] [--home DIR] [--delete-data]
set -euo pipefail

label=local.blood-web-gateway
service="gui/$(id -u)/$label"
stop() { echo "uninstall: $2" >&2; exit "$1"; }

dry="" delete="" home=$HOME
while [ $# -gt 0 ]; do
    case $1 in
        --dry-run) dry=1 ;;
        --delete-data) delete=1 ;;
        --home) [ $# -gt 1 ] && [ -n "$2" ] || stop 2 "--home needs a value"; home=$2; shift ;;
        *) stop 2 "unknown option $1" ;;
    esac
    shift
done
[ -d "$home" ] || stop 2 "$home is not a folder"
home=$(cd "$home" && pwd -P)

run() {
    if [ -n "$dry" ]; then printf 'would run:'; printf ' %q' "$@"; echo; else "$@"; fi
}

wait_until_gone() {
    for _ in $(seq 50); do
        launchctl print "$service" >/dev/null 2>&1 || return 0
        sleep 0.5
    done
    stop 1 "the service did not stop in 25 seconds, so nothing was removed"
}

if [ "$home" -ef "$HOME" ] && launchctl print "$service" >/dev/null 2>&1; then
    echo "stopping the service"
    # It may report "in progress"; the wait below decides.
    run launchctl bootout "$service" || true
    run wait_until_gone
fi

for file in "$home/Library/LaunchAgents/$label.plist" "$home/.local/bin/gatewayd"; do
    if [ -e "$file" ] || [ -L "$file" ]; then
        echo "removing $file"
        run rm -f "$file"
    fi
done

for folder in "$home/.config/blood-web-gateway" "$home/.local/share/blood-web-gateway"; do
    [ -e "$folder" ] || [ -L "$folder" ] || continue
    if [ -z "$delete" ]; then
        echo "kept $folder"
        continue
    fi
    case $folder in
        /*/blood-web-gateway) [ -d "$folder" ] && [ ! -L "$folder" ] || stop 1 "$folder is not a real folder, so it was not removed" ;;
        *) stop 1 "$folder is not a gatewayd folder" ;;
    esac
    echo "removing $folder"
    run rm -rf "$folder"
done
echo "done"
