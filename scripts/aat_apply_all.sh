#!/usr/bin/env bash
# Apply AAT enrichment to the live places index, one namespace at a time (place#402).
# Run on pitt. Resumable: a finished namespace leaves a marker and is skipped.
set -u
cd /vast/ishi/elastic || exit 1
PY=${PY:-/home/gazetteer/miniconda/envs/whg/bin/python}
STATE=logs/aat_apply_20261222
MIN_FREE_GB=${MIN_FREE_GB:-80}
mkdir -p "$STATE"
exec 9>"$STATE/lock"
flock -n 9 || { echo "already running"; exit 1; }
PASS=$(cat /ix1/ishi/es/config/elastic.password)
stop() { echo "STOPPED: $*"; echo "$*" > "$STATE/STOPPED"; exit 1; }
rm -f "$STATE/STOPPED" "$STATE/ALL_DONE"
for ns in "$@"; do
    [ -f "$STATE/$ns.done" ] && continue
    free=$(df -BG --output=avail /vast/ishi | tail -1 | tr -dc '0-9')
    [ "$free" -ge "$MIN_FREE_GB" ] || stop "$ns: only ${free}G free on /vast"
    health=$(curl -s -m 60 -u "elastic:$PASS" "http://localhost:9201/_cluster/health?filter_path=status")
    case "$health" in *green*|*yellow*) ;; *) stop "$ns: cluster health '$health'";; esac
    echo "== $ns $(date -u +%FT%TZ) free=${free}G"
    nice $PY -m processing.apply_aat_enrich --es-host http://localhost:9201 \
        --namespace "$ns" --throttle 0.05 --execute > "$STATE/$ns.log" 2>&1
    rc=$?
    tail -1 "$STATE/$ns.log"
    { [ $rc -eq 0 ] && tail -1 "$STATE/$ns.log" | grep -q "errors=0 "; } || stop "$ns: exit $rc"
    touch "$STATE/$ns.done"
done
echo ALL DONE; touch "$STATE/ALL_DONE"
