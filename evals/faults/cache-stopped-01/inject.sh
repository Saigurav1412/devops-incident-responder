#!/usr/bin/env bash
# Fault: stop the cache container (as if it was stopped by hand or by the host).
set -euo pipefail
source "$(dirname "$0")/../../../target/lib.sh"
log "inject cache-stopped-01: stopping cache"
tc stop cache >/dev/null

# Stopped, and the api reports the cache (not the db) as failing.
cache_stopped_and_reported() {
  [ "$(docker inspect -f '{{.State.Running}}' "$(service_container cache)")" = "false" ] || return 1
  [ "$(health_code)" = "503" ] || return 1
  ! grep -q '"cache":"ok"' <<<"$(health_body)"
}
confirm 20 "cache stopped and /health 503 with a cache error" cache_stopped_and_reported
