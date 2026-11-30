#!/usr/bin/env bash
# Fault: point the api at the right db host on the wrong port, and recreate the api so it picks
# up the new environment (env_file is only read when a container is created).
set -euo pipefail
source "$(dirname "$0")/../../../target/lib.sh"
log "inject api-bad-db-url-02: DATABASE_URL port 5432 -> 5433"
set_kv "$RUNTIME/api.env" DATABASE_URL "postgresql://app:app-local-only@db:5433/app"
tc up -d --no-deps --force-recreate api >/dev/null

# The api is up (503 from the app itself, not 502 from nginx) and reports the db check as failing.
api_reports_db_error() {
  [ "$(health_code)" = "503" ] || return 1
  ! grep -q '"db":"ok"' <<<"$(health_body)"
}
confirm 30 "api up, /health 503 with a db error" api_reports_db_error
