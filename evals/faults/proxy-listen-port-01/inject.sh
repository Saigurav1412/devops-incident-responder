#!/usr/bin/env bash
# Fault: move nginx's listener off the port that Docker publishes, then reload nginx.
set -euo pipefail
source "$(dirname "$0")/../../../target/lib.sh"
log "inject proxy-listen-port-01: listen 80 -> 8080"
edit_in_place "$RUNTIME/nginx.conf" 's/listen 80;/listen 8080;/'
grep -q 'listen 8080;' "$RUNTIME/nginx.conf" || { log "edit did not apply"; exit 1; }
tc exec -T proxy nginx -s reload >/dev/null

# No HTTP status at all ("000"), while the proxy container is still running.
proxy_gives_no_response() {
  [ "$(docker inspect -f '{{.State.Running}}' "$(service_container proxy)")" = "true" ] || return 1
  [ "$(health_code)" = "000" ]
}
confirm 20 "proxy running, no HTTP response on the published port" proxy_gives_no_response
