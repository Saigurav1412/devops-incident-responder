#!/usr/bin/env bash
# Reproduce: does restarting the api while the db is stopped stop a later db restart from healing
# the stack? Seen in 2 of 2 committed episodes where it happened (20261204-072403 db-stopped-01 r1,
# 20261201-112628 db-stopped-01 r1); every db restart without an earlier api restart healed at once.
#
# Result on Om's WSL2 before the fix (2026-12-04, Compose 5.5.1): yes. The api restart took db's
# freed address and db came back on the api's old one; nginx, which resolved "api" once at
# startup, kept proxying there and answered 502 until the proxy restarted. The control (no api
# restart) healed in 1 s. Fix: a fixed address per service in target/docker-compose.yml. With the
# fix, all three cases should heal within a few seconds of the db restart.
#
# Run from anywhere inside the repo, with the target stack up (./target/up.sh). About 3 minutes.
# It only uses the stack's own reset script and docker compose; it leaves the stack reset (healthy).
set -uo pipefail
cd "$(git rev-parse --show-toplevel)/target"
DC=(docker compose -p ir-target -f docker-compose.yml --env-file runtime/stack.env)

health() {  # HTTP code and body of /health through the proxy, as the agent's check sees it
  local body code
  body=$(curl -s --max-time 5 -w '\n%{http_code}' http://127.0.0.1:8088/health)
  code=${body##*$'\n'}; body=${body%$'\n'*}
  echo "$code ${body:0:160}"
}
ips() {
  for s in proxy api db; do
    printf '%s=%s ' "$s" "$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}} {{.State.Status}}/{{if .State.Health}}{{.State.Health.Status}}{{end}}' "ir-target-$s-1" 2>/dev/null)"
  done; echo
}
watch_health() {  # the agent's own schedule (curls at 0, 1, 3, 7, 15 s), then 30 and 60 s
  local start=$SECONDS t
  for t in 0 1 3 7 15 30 60; do
    while (( SECONDS - start < t )); do sleep 0.2; done
    echo "  t+${t}s: $(health)"
  done
}
run_case() {
  local name=$1 api_restarts=$2
  echo "=== $name: stop db, restart api ${api_restarts}x, then restart db"
  ./reset.sh >/dev/null 2>&1 || { echo "reset failed"; return; }
  echo "  healthy before: $(health)"; echo "  $(ips)"
  "${DC[@]}" stop db >/dev/null 2>&1
  echo "  db stopped: $(health)"
  for ((i = 1; i <= api_restarts; i++)); do
    "${DC[@]}" restart api >/dev/null 2>&1; sleep 3
    echo "  after api restart $i: $(health)"
  done
  echo "  $(ips)"
  "${DC[@]}" restart db >/dev/null 2>&1
  echo "  db restarted:"; watch_health
  echo "  $(ips)"
  if [[ $(health) != 200* ]]; then
    echo "  still failing. Last log lines:"
    docker logs --tail 4 ir-target-api-1 2>&1 | sed 's/^/    api   | /'
    docker logs --tail 4 ir-target-proxy-1 2>&1 | sed 's/^/    proxy | /'
    "${DC[@]}" restart proxy >/dev/null 2>&1; sleep 2; echo "  after restarting proxy: $(health)"
    if [[ $(health) != 200* ]]; then
      "${DC[@]}" restart api >/dev/null 2>&1; sleep 5; echo "  after restarting api: $(health)"
    fi
  fi
}

docker compose version --short
run_case "control" 0
run_case "api-first" 1
run_case "api-first x3 (as in 072403 r1)" 3
./reset.sh >/dev/null 2>&1 && echo "=== stack reset: $(health)"
