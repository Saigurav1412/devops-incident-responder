#!/usr/bin/env bash
# Fault: give the api a 12m memory limit and recreate it, so it's OOM-killed at startup.
set -euo pipefail
source "$(dirname "$0")/../../../target/lib.sh"
log "inject api-oom-01: API_MEM_LIMIT 256m -> 12m"
set_kv "$RUNTIME/stack.env" API_MEM_LIMIT 12m
tc up -d --no-deps api >/dev/null

# The limit took, and nothing behind the proxy answers (502, or 504 if a request was in flight).
api_limited_and_down() {
  [ "$(docker inspect -f '{{.HostConfig.Memory}}' "$(service_container api)")" = "12582912" ] || return 1
  case "$(health_code)" in 502 | 504) return 0 ;; *) return 1 ;; esac
}
confirm 45 "api limited to 12m and the proxy answers 502" api_limited_and_down
