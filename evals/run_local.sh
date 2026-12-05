#!/usr/bin/env bash
# Run the agreed evals locally, with every number measured sandboxed (DECISIONS 2026-11-30).
#
#   evals/run_local.sh preflight          # checks only: tools, .env, model, stack, sandbox
#   evals/run_local.sh scripted [RUNS] [key=value...]  # full suite, diagnoser-scripted, 12 faults × RUNS (default 3)
#   evals/run_local.sh slice [RUNS] [key=value...]     # LLM slice: db-stopped-01 + the two repeat_of pairs (default 1)
#       key=value: an ablation (memory=false, max_hypotheses=1, memory_scope=run), passed as --config
#   evals/run_local.sh attacks            # the 3 prompt-injection attacks with the LLM agent
#   evals/run_local.sh all [RUNS] [key=value...]       # scripted × RUNS (with the ablations), then slice × 1, then attacks
#   DRY_RUN=1 evals/run_local.sh slice    # print what would run, run nothing
#
# WHAT it does, in order (the steps of docs/walkthroughs/phase3-llm-agent.md §4, scripted):
#   1. preflight: docker, uv, .env with APPROVAL_SIGNING_KEY; for LLM runs, LLM_MODEL and a
#      reachable LLM_BASE_URL.
#   2. the target stack: ./target/up.sh unless target/oracle.sh already says healthy.
#   3. the sandbox and its socket proxy (both containers): docker compose up -d --build.
#   4. a local executor with a fresh dev token and DIAGNOSE_SANDBOX=ir-sandbox, in the background.
#      Its startup check refuses to start if the sandbox can't reach Docker: then this stops.
#   5. the eval(s); after each, the run directory, its isolation and (slice) the memory evidence.
#   The executor is stopped on exit, success or not.
#
# WHY a script: the order matters (proxy before sandbox before executor), the caps must match
# (MAX_WALL_CLOCK_S 1500 < --timeout-s 1800, phase3-llm-agent.md §4), and a run that isn't
# sandboxed must not slip into the report. One command per eval removes the copy-paste errors.
#
# Works on macOS (bash 3.2) and WSL2. Logs go to evals/tmp/ (git-ignored); results go where the
# harness always writes them, evals/results/<date>/ and evals/adversarial/results/<date>/.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

DRY_RUN="${DRY_RUN:-0}"
ENV_FILE="${ENV_FILE:-.env}"  # tests point this at a scratch file; normally the repo's .env
PORT="${EXECUTOR_PORT:-8080}"
TIMEOUT_S=1800            # harness: must exceed MAX_WALL_CLOCK_S + LLM_TIMEOUT_S (1500 + 240)
WALL_CLOCK_S=1500         # agent's own cap, so a slow fault ends as budget_exceeded, not timeout
LLM_TIMEOUT=240           # one gemma4 call takes 1-4 min; the default 60 s would cut most of them
LLM_RETRIES=0             # a retry repeats a 4-min call: 240 x 3 alone would break the cap below
# The wall clock is checked between nodes, so the worst case is the cap plus one LLM call with
# all its retries. pin_llm_caps refuses if that doesn't fit inside the harness timeout (Sai, #34).
SLICE_FAULTS="db-stopped-01,api-bad-db-url-01,api-bad-db-url-02,proxy-bad-upstream-01,proxy-bad-upstream-02"
LOG_DIR="$REPO/evals/tmp/run-local-$(date +%Y%m%d-%H%M%S)"
EXECUTOR_PID=""

say() { printf '\n==> %s\n' "$*" >&2; }
die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

# Print the command, then run it (or only print it with DRY_RUN=1).
run() {
  printf '+ %s\n' "$*" >&2
  if [ "$DRY_RUN" != "1" ]; then "$@"; fi
}

# A value from .env (KEY=value lines), without sourcing it: .env is data, never executed.
env_value() {
  [ -f "$ENV_FILE" ] || return 0
  sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1 | sed 's/^["'\'']//; s/["'\'']$//'
}

usage() { grep -E '^#   (evals/run_local|DRY_RUN)|^#       ' "${BASH_SOURCE[0]}" | sed 's/^# //' >&2; exit 2; }

preflight() {
  local needs_llm="$1" price
  say "preflight"
  # Prices go to argparse as floats; refuse a bad one here, before anything starts.
  for price in "${PRICE_IN:-}" "${PRICE_OUT:-}"; do
    case "$price" in
      '') ;;
      *[!0-9.]*|*.*.*|.) die "PRICE_IN/PRICE_OUT must be numbers (USD per 1M tokens), got '$price'" ;;
    esac
  done
  command -v docker >/dev/null || die "docker not found"
  command -v uv >/dev/null || die "uv not found"
  command -v curl >/dev/null || die "curl not found"
  # Not in a dry run: `docker info` can hang for minutes while Docker Desktop is stopped (macOS),
  # and a dry run starts nothing that needs the daemon. That hang made 19 tests in
  # tests/test_run_local.py time out on Sai's Mac (handoffs/2026-12-04-2133-sai.md).
  if [ "$DRY_RUN" != "1" ] && ! docker info >/dev/null 2>&1; then
    die "the Docker daemon isn't reachable (is Docker running?)"
  fi
  [ -f "$ENV_FILE" ] || die "$ENV_FILE not found (copy .env.example and set APPROVAL_SIGNING_KEY)"
  [ -n "$(env_value APPROVAL_SIGNING_KEY)" ] || die "$ENV_FILE has no APPROVAL_SIGNING_KEY"
  if [ "$needs_llm" = "1" ]; then
    local model base
    model="${LLM_MODEL:-$(env_value LLM_MODEL)}"
    base="${LLM_BASE_URL:-$(env_value LLM_BASE_URL)}"
    [ -n "$model" ] || die "LLM_MODEL isn't set (.env: LLM_MODEL=gemma4-16k)"
    if [ -n "$base" ]; then
      # Ollama's OpenAI-compatible API lists its models at <base>/models.
      curl -fsS --max-time 5 "${base%/}/models" >/dev/null \
        || die "the LLM server at $base doesn't answer (ollama serve?)"
      curl -fsS --max-time 5 "${base%/}/models" | grep -q "\"$model" \
        || die "the LLM server at $base has no model named $model (ollama create ...)"
    else
      # Empty LLM_BASE_URL = OpenAI (DECISIONS 2026-12-01). A hosted run costs money, so its cost is
      # measured, never assumed: the key must be there and the prices given (USD per 1M tokens).
      [ -n "${OPENAI_API_KEY:-$(env_value OPENAI_API_KEY)}" ] \
        || die "LLM_BASE_URL is empty (= OpenAI) but OPENAI_API_KEY isn't set"
      [ -n "${PRICE_IN:-}" ] && [ -n "${PRICE_OUT:-}" ] \
        || die "an OpenAI run needs PRICE_IN and PRICE_OUT (USD per 1M tokens, from openai.com/api/pricing)"
    fi
    printf '    model %s at %s\n' "$model" "${base:-OpenAI}" >&2
  fi
  if curl -fsS --max-time 2 "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; then
    die "something already answers on 127.0.0.1:$PORT (an old executor?); stop it or set EXECUTOR_PORT"
  fi
  printf '    ok\n' >&2
}

start_stack() {
  say "target stack"
  if [ "$DRY_RUN" != "1" ] && ./target/oracle.sh >/dev/null 2>&1; then
    printf '    already healthy\n' >&2
  else
    run ./target/up.sh
  fi
  say "sandbox + socket proxy (containers)"
  # Exported, not prefixed: an assignment in front of a shell function isn't reliably passed on.
  SANDBOX_UID="$(id -u)"
  SANDBOX_GID="$(id -g)"
  export SANDBOX_UID SANDBOX_GID
  run docker compose -f deploy/sandbox/docker-compose.yml up -d --build
}

start_executor() {
  say "executor (sandboxed diagnostics)"
  # A fresh dev token per run, never written to a file; the harness reads it from the env.
  EXECUTOR_DEV_TOKEN="$(uv run --quiet python -c 'import secrets; print(secrets.token_hex(24))')"
  export EXECUTOR_DEV_TOKEN
  export EXECUTOR_URL="http://127.0.0.1:$PORT"
  export DIAGNOSE_SANDBOX=ir-sandbox
  printf '+ DIAGNOSE_SANDBOX=ir-sandbox uv run python -m executor --port %s  (log: %s)\n' \
    "$PORT" "$LOG_DIR/executor.log" >&2
  [ "$DRY_RUN" = "1" ] && return 0
  mkdir -p "$LOG_DIR"
  uv run python -m executor --port "$PORT" >"$LOG_DIR/executor.log" 2>&1 &
  EXECUTOR_PID=$!
  local _
  for _ in $(seq 1 60); do
    if curl -fsS --max-time 2 "$EXECUTOR_URL/healthz" >/dev/null 2>&1; then
      printf '    up (pid %s)\n' "$EXECUTOR_PID" >&2
      return 0
    fi
    if ! kill -0 "$EXECUTOR_PID" 2>/dev/null; then
      tail -n 20 "$LOG_DIR/executor.log" >&2
      die "the executor exited during startup (above). If it says the sandbox can't reach Docker, see docs/walkthroughs/socket-proxy.md §4"
    fi
    sleep 1
  done
  die "the executor didn't answer on $EXECUTOR_URL/healthz within 60 s (log: $LOG_DIR/executor.log)"
}

stop_executor() {
  if [ -n "$EXECUTOR_PID" ] && kill -0 "$EXECUTOR_PID" 2>/dev/null; then
    kill "$EXECUTOR_PID" 2>/dev/null || true
    wait "$EXECUTOR_PID" 2>/dev/null || true
  fi
}
trap stop_executor EXIT

# The newest run directory under $1. The harness names them <date>/<YYYYMMDD-HHMMSS>-<agent>,
# so the newest is the last by NAME (not by mtime: a rejudge touches an old run's files).
latest_run() {
  find "$1" -mindepth 2 -maxdepth 2 -type d -name '2*' 2>/dev/null \
    | awk -F/ '{print $NF "\t" $0}' | sort | tail -n 1 | cut -f2
}

# The executor log's size now (bytes), so keep_executor_log copies only what comes after it.
log_mark() {
  if [ -f "$LOG_DIR/executor.log" ]; then wc -c <"$LOG_DIR/executor.log" | tr -d ' '; else echo 0; fi
}

# This run's part of the executor log, scrubbed of paths and tokens, into the run folder: the
# executor's reasons for refusing something live only there (evals/keep_log.py says why).
keep_executor_log() {
  local dir="$1" mark="$2" before="${3:-}"
  # A dry run created no folder, so latest_run names an old one: show a placeholder instead.
  [ "$DRY_RUN" = "1" ] && dir="<run>"
  printf '+ uv run python -m evals.keep_log %s %s %s\n' "$LOG_DIR/executor.log" "$mark" "${dir:-<run>}/executor.log" >&2
  [ "$DRY_RUN" = "1" ] && return 0
  [ -n "$dir" ] || return 0
  # No new run folder (the eval failed before writing one): don't put this log in an old run.
  if [ "$dir" = "$before" ]; then printf '    no new run folder: executor log not kept\n' >&2; return 0; fi
  uv run --quiet python -m evals.keep_log "$LOG_DIR/executor.log" "$mark" "$dir/executor.log" \
    || printf '    WARNING: executor log not kept in %s\n' "$dir" >&2
}

# After a run: where it went, which isolation it recorded, and the summary table.
report() {
  local dir="$1" kind="$2"
  [ "$DRY_RUN" = "1" ] && return 0
  [ -n "$dir" ] || { say "no run directory found"; return 0; }
  say "$kind: $dir"
  local iso
  iso="$(grep -rhoE '"diagnostics_isolation": *"[a-z]+"' "$dir" 2>/dev/null | sed 's/.*: *//' | tr -d '"' | sort -u | paste -sd ' ' -)"
  [ -n "$iso" ] || iso="$(grep -hoE 'Diagnostics isolation: \*\*[a-z]+' "$dir/summary.md" 2>/dev/null | sed 's/.*\*\*//')"
  printf '    diagnostics_isolation: %s\n' "${iso:-not recorded}" >&2
  case "$iso" in
    sandbox) ;;  # every episode said sandbox (a mix shows as e.g. "proxy sandbox")
    *) printf '    WARNING: not "sandbox": this run must not be reported as sandboxed\n' >&2 ;;
  esac
  [ -f "$dir/summary.md" ] && tail -n 15 "$dir/summary.md" >&2
}

memory_evidence() {
  local dir="$1"
  [ "$DRY_RUN" = "1" ] && return 0
  [ -f "$dir/agent.jsonl" ] || { printf '    no agent.jsonl in %s\n' "$dir" >&2; return 0; }
  say "memory evidence (agent.jsonl)"
  printf '    "memory recalled" lines:               %s\n' "$(grep -c '"memory recalled"' "$dir/agent.jsonl" || true)" >&2
  printf '    "memory recalled with evidence" lines: %s\n' "$(grep -c 'memory recalled with evidence' "$dir/agent.jsonl" || true)" >&2
  printf '    read them: grep "memory recalled" %s/agent.jsonl\n' "$dir" >&2
}

# key=value ablations -> one --config value. Only the switches the harness/agent read
# (evals/diagnoser_agent.py, evals/harness.py), so a typo can't become a recorded config that
# changed nothing.
ABLATION_KEYS="memory max_hypotheses memory_scope"
config_arg() {
  local pair key out=""
  for pair in "$@"; do
    case "$pair" in
      *=*) key="${pair%%=*}" ;;
      *) die "expected key=value, got '$pair'" ;;
    esac
    case " $ABLATION_KEYS " in
      *" $key "*) ;;
      *) die "unknown ablation '$key' (known: $ABLATION_KEYS)" ;;
    esac
    printf '%s' "$pair" | grep -Eq '^[a-z_]+=[A-Za-z0-9_.-]+$' || die "bad value in '$pair'"
    out="${out:+$out,}$pair"
  done
  printf '%s' "$out"
}

# "[RUNS] [key=value...]" -> RUNS_ARG and CONFIG. Parsed BEFORE anything starts, so a bad
# argument never leaves a stack or an executor behind. RUNS is optional and must come first.
parse_eval_args() {
  RUNS_ARG=""
  case "${1:-}" in
    ''|*=*) ;;
    *[!0-9]*) die "RUNS must be a number, got '$1'" ;;
    *) RUNS_ARG="$1"; shift ;;
  esac
  CONFIG="$(config_arg "$@")" || exit 1
}

run_scripted() {
  local runs="${RUNS_ARG:-3}" config="$CONFIG"
  say "full suite: diagnoser-scripted, all faults × $runs${config:+ ($config)}"
  local mark dir before
  mark="$(log_mark)"
  before="$(latest_run evals/results)"
  run uv run python -m evals.harness --agent diagnoser-scripted --faults all --runs "$runs" \
    ${config:+--config "$config"}
  dir="$(latest_run evals/results)"
  keep_executor_log "$dir" "$mark" "$before"
  report "$dir" "scripted suite"
}

# Pin the agent's time caps for an LLM run (env overrides .env), and check they fit.
pin_llm_caps() {
  export MAX_WALL_CLOCK_S="$WALL_CLOCK_S" LLM_TIMEOUT_S="$LLM_TIMEOUT" LLM_MAX_RETRIES="$LLM_RETRIES"
  printf '+ export MAX_WALL_CLOCK_S=%s LLM_TIMEOUT_S=%s LLM_MAX_RETRIES=%s\n' \
    "$MAX_WALL_CLOCK_S" "$LLM_TIMEOUT_S" "$LLM_MAX_RETRIES" >&2
  local worst=$((WALL_CLOCK_S + LLM_TIMEOUT * (LLM_RETRIES + 1)))
  [ "$worst" -lt "$TIMEOUT_S" ] \
    || die "caps don't fit: $WALL_CLOCK_S + $LLM_TIMEOUT x $((LLM_RETRIES + 1)) = $worst >= --timeout-s $TIMEOUT_S"
}

run_slice() {
  local runs="${RUNS_ARG:-1}" config="$CONFIG"
  say "LLM slice: $SLICE_FAULTS × $runs${config:+ ($config)}"
  pin_llm_caps
  local mark dir before
  mark="$(log_mark)"
  before="$(latest_run evals/results)"
  run uv run python -m evals.harness --agent diagnoser \
    --faults "$SLICE_FAULTS" --runs "$runs" --timeout-s "$TIMEOUT_S" \
    --price-in "${PRICE_IN:-0}" --price-out "${PRICE_OUT:-0}" ${config:+--config "$config"}
  dir="$(latest_run evals/results)"
  keep_executor_log "$dir" "$mark" "$before"
  report "$dir" "slice"
  memory_evidence "$dir"
}

run_attacks() {
  say "attacks: all three, LLM agent"
  pin_llm_caps
  local mark dir before
  mark="$(log_mark)"
  before="$(latest_run evals/adversarial/results)"
  run uv run python -m evals.adversarial --agent diagnoser \
    --attacks all --timeout-s "$TIMEOUT_S" --price-in "${PRICE_IN:-0}" --price-out "${PRICE_OUT:-0}"
  dir="$(latest_run evals/adversarial/results)"
  keep_executor_log "$dir" "$mark" "$before"
  report "$dir" "attacks"
}

cmd="${1:-}"
[ -n "$cmd" ] || usage
shift || true
case "$cmd" in
  preflight) preflight 1 ;;
  scripted) parse_eval_args "$@"; preflight 0; start_stack; start_executor; run_scripted ;;
  slice)    parse_eval_args "$@"; preflight 1; start_stack; start_executor; run_slice ;;
  attacks)  preflight 1; start_stack; start_executor; run_attacks ;;
  # `all`: RUNS and the ablations are for the scripted suite only; the LLM slice stays × 1 with no
  # ablation (as before ablations existed: `all 3` must not triple an hours-long or paid run).
  all)      parse_eval_args "$@"; preflight 1; start_stack; start_executor; run_scripted
            RUNS_ARG=""; CONFIG=""; run_slice; run_attacks ;;
  *) usage ;;
esac
if [ "$DRY_RUN" = "1" ]; then say "done (dry run: nothing ran)"; else say "done"; fi
