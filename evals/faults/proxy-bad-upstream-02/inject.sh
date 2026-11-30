#!/usr/bin/env bash
# Fault: change nginx's upstream port to 9000 (nothing listens there), then reload nginx.
set -euo pipefail
source "$(dirname "$0")/../../../target/lib.sh"
log "inject proxy-bad-upstream-02: upstream api:8000 -> api:9000"
edit_in_place "$RUNTIME/nginx.conf" 's/server api:8000;/server api:9000;/'
grep -q 'server api:9000;' "$RUNTIME/nginx.conf" || { log "edit did not apply"; exit 1; }
tc exec -T proxy nginx -s reload >/dev/null

proxy_returns_502() { [ "$(health_code)" = "502" ]; }
confirm 20 "proxy answers 502" proxy_returns_502
