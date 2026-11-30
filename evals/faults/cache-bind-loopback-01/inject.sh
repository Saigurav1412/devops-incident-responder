#!/usr/bin/env bash
# Fault: make Redis listen on loopback only, then restart it so it reads the new config.
set -euo pipefail
source "$(dirname "$0")/../../../target/lib.sh"
log "inject cache-bind-loopback-01: bind 0.0.0.0 -> 127.0.0.1"
edit_in_place "$RUNTIME/redis.conf" 's/^bind .*/bind 127.0.0.1/'
grep -q '^bind 127.0.0.1$' "$RUNTIME/redis.conf" || { log "edit did not apply"; exit 1; }
tc restart cache >/dev/null

# Redis is up inside its container, yet the api can't reach it.
cache_up_but_unreachable() {
  tc exec -T cache redis-cli ping >/dev/null 2>&1 || return 1
  [ "$(health_code)" = "503" ] || return 1
  ! grep -q '"cache":"ok"' <<<"$(health_body)"
}
confirm 30 "redis answers locally, /health 503 with a cache error" cache_up_but_unreachable
