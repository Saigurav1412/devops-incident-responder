# 2026-12-01: the slice on OpenAI `gpt-5.4-mini`, sandboxed (Sai's Mac)

`20261201-073134-diagnoser-gpt-5.4-mini/`: the agreed 5-fault slice (DECISIONS 2026-11-30 eval model)
on the hosted model agreed on 2026-12-01 (#40). It's the first hosted run. n = 1 per fault.

## How it was run
- **Code:** `main` at `c2a97fa` (after #37), macOS + Docker Desktop, the real target stack.
- **Script:** the steps of `evals/run_local.sh slice`, run by hand: sandbox + proxy containers, then
  `python -m executor --port 18082` with `DIAGNOSE_SANDBOX=ir-sandbox`, then the harness. `main`'s
  script passes `--price-in 0 --price-out 0`; #40 fixes that.
- **Prices:** `--price-in 0.75 --price-out 4.50` (USD per 1M tokens, the #40 DECISIONS row; not
  re-checked by me). `cost_usd` is computed from these and the measured token counts.
- **Caps:** `MAX_WALL_CLOCK_S=1500`, `LLM_TIMEOUT_S=90`, `LLM_MAX_RETRIES=2` (1500 + 90 × 3 = 1770
  < `--timeout-s 1800`). They are recorded in the run's config. `MAX_ITERATIONS=12`,
  `MAX_TOOL_CALLS=30`, `MAX_REPLANS=3`, `MAX_TOKENS_PER_INCIDENT` from `.env` (the
  `.env.example` values); these are not recorded in the config.
- **Secrets:** the OpenAI key came from `.env` through `config.Settings`. The approval key and
  executor dev token were generated per run, env only.

## Checks
- Every episode records `diagnostics_isolation: sandbox`.
- **Secrets:** the OpenAI key, the run's approval key and dev token each appear in **0 files**
  across the run's local logs and this results folder. Checked with `grep -F` against the values
  themselves, which were never printed.
- **Committed files:** no 40+ hex string, `<digits>.<hex>` token, `Bearer`, `xox?-`, `sk-…` or
  local path.
- `target/oracle.sh` ok after the run.

## Results

| Fault | Outcome | TTR (s) | Tool calls | Replans | Fixes | Tokens in / out | Cost |
|---|---|---|---|---|---|---|---|
| db-stopped-01 | escalated | — | 17 | 3 | 4 | 138,704 / 5,537 | $0.129 |
| api-bad-db-url-01 | **resolved** | 15.0 | 5 | 0 | 1 | 22,192 / 1,148 | $0.022 |
| api-bad-db-url-02 | **resolved** | 12.5 | 4 | 0 | 1 | 16,709 / 1,017 | $0.017 |
| proxy-bad-upstream-01 | budget_exceeded (`max_iterations`) | — | 14 | 1 | 1 | 149,316 / 3,541 | $0.128 |
| proxy-bad-upstream-02 | **resolved** | 42.0 | 11 | 1 | 1 | 116,431 / 3,720 | $0.104 |

**3/5 resolved**, 0 false resolutions, 1 blocked action, 458,315 tokens, **$0.40**.

## What happened
Read from `agent.jsonl` and the executor's log; the executor log stays in the git-ignored `evals/tmp/`.

- **db-stopped-01:**
  - The first diagnostic, `docker ps -a`, gave the evidence `db:exited:0 failing:db http:503`.
  - The agent still fixed the api: `restore_config api` twice, `restart_service api`, then
    `restart_service proxy`. It escalated after 3 replans. It never proposed starting the db.
  - My reading, not logged (the hypotheses' text isn't in `agent.jsonl`): the alert reads
    `failed to resolve host 'db'`, nearly the same as api-bad-db-url-01's `… host 'db-primary'`,
    and it looks like a bad DB address in the api.
  - The 1 blocked action is here: `docker cat runtime/api.env` (`docker.subcommand`).
- **proxy-bad-upstream-01:**
  - It ran `docker ps -a` 9 times in a row, then `restart_service api` (the wrong service). It hit
    `max_iterations` (12).
  - Twice the code ignored an attempt to un-refute a hypothesis (`assessment changes ignored`).
- **proxy-bad-upstream-02:** resolved with `restore_config proxy` (an nginx reload) after one replan.

**Memory** (`memory recalled` lines):
- api-bad-db-url-02 recalled api-bad-db-url-01 from the alert and again with the evidence
  (`containers:all_up failing:db http:503`). It then made one correct fix in 4 tool calls.
  That's consistent with memory helping; n = 1 and no memory=false run, so not proof.
- db-stopped-01 wasn't resolved, so it wasn't stored. The case #37 fixes (api-bad-db-url-01
  wrongly recalling db-stopped-01 on `api:unhealthy`) therefore didn't come up. Also,
  `docker ps -a` ran within seconds of the alert, before the api turned `unhealthy`.

**Compared with gemma4-16k on the same Mac** (`README.md`, run `20261201-032137`, also n = 1):
- **Speed:** the resolved faults took 12–42 s here vs 298–502 s.
- **Outcomes:** gemma resolved db-stopped-01 and both api faults; gpt-5.4-mini resolved both api
  faults and proxy-bad-upstream-02. Both runs are 3/5.

## Not committed
A second gemma4-16k run (`20261201-065023`), stopped by hand after its first episode
(db-stopped-01: `budget_exceeded`, 8 tool calls, 2 wrong fixes) to start this one. It's partial,
so it isn't included.

_(Drafted with Claude, reviewed by me.)_
