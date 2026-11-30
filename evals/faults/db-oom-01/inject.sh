#!/usr/bin/env bash
# Fault: give Postgres an 8m memory limit and recreate it, so it's OOM-killed while starting.
# (Compose sets memory+swap to twice mem_limit, so 8m is 16m in total: still far too little.)
set -euo pipefail
source "$(dirname "$0")/../../../target/lib.sh"
log "inject db-oom-01: DB_MEM_LIMIT 256m -> 8m"
set_kv "$RUNTIME/stack.env" DB_MEM_LIMIT 8m
tc up -d --no-deps db >/dev/null

# Both halves must hold: the db container has the 8m limit (the fault took), and the api reports
# the db as failing (Postgres really can't run in it). If Postgres somehow ran in 8m, the second
# check fails and the inject fails, instead of giving a "resolved in 0 s" episode.
db_limited_and_failing() {
  [ "$(docker inspect -f '{{.HostConfig.Memory}}' "$(service_container db)")" = "8388608" ] || return 1
  [ "$(health_code)" = "503" ] || return 1
  ! grep -q '"db":"ok"' <<<"$(health_body)"
}
confirm 45 "db limited to 8m and /health 503 with a db error" db_limited_and_failing
