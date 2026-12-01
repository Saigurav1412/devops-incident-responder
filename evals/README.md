# Evaluation

The harness injects seeded faults into the target stack, hands an agent an alert, and lets the
**oracle** (`target/oracle.sh`: `/health` + a write through the proxy) decide whether the incident
was resolved. Format and fields: `docs/INTERFACES.md` §5.

```bash
./target/up.sh                                                     # once
uv run python -m evals.harness --agent noop --faults all --runs 1 --timeout-s 20 --settle-s 10
uv run python -m evals.harness --agent scripted --faults all --runs 3
uv run python -m evals.harness --agent scripted --faults cat:config --runs 3 --config memory=false
./target/down.sh
```

**The agreed runs, one command each** (DECISIONS 2026-11-30 "Eval model"): `evals/run_local.sh`
brings up the stack, the sandbox with its socket proxy, and a sandboxed local executor in that
order, runs the eval, then prints the run directory, its `diagnostics_isolation` (with a warning
if it isn't `sandbox`) and, for the slice, the memory-recall lines in `agent.jsonl`. The executor
stops when the script ends.

```bash
evals/run_local.sh preflight          # checks only: docker, uv, .env key, the LLM server and model
evals/run_local.sh scripted 3         # full suite: diagnoser-scripted, 12 faults × 3 (no LLM)
evals/run_local.sh slice 1            # gemma4: db-stopped-01 + both repeat_of pairs; pins MAX_WALL_CLOCK_S=1500 LLM_TIMEOUT_S=240 LLM_MAX_RETRIES=0, --timeout-s 1800
evals/run_local.sh attacks            # the 3 prompt-injection attacks with the LLM agent
evals/run_local.sh slice 1 memory=false   # an ablation: any of memory=, max_hypotheses=, memory_scope= (passed as --config)
PRICE_IN=0.75 PRICE_OUT=4.50 evals/run_local.sh slice 1   # on OpenAI: LLM_BASE_URL empty, OPENAI_API_KEY in .env, prices required
evals/run_local.sh all 3               # scripted × 3, then the slice × 1 and the attacks (RUNS and ablations: scripted only)
DRY_RUN=1 evals/run_local.sh slice    # print every command, run none
```

For LLM runs it pins the agent's time caps over `.env` and refuses if the worst case (the wall
clock plus one LLM call with its retries) doesn't fit inside `--timeout-s`; every LLM result records
the caps it ran with. It refuses before starting anything if `.env` has no `APPROVAL_SIGNING_KEY`, if `LLM_MODEL` is
missing or the LLM server doesn't list it, or, with `LLM_BASE_URL` empty (OpenAI), if `OPENAI_API_KEY` or
`PRICE_IN`/`PRICE_OUT` is missing. Unknown ablation keys and bad arguments are refused first. `.env` is read as data, never sourced.
Logs go to `evals/tmp/run-local-<time>/` (git-ignored); each run's own part of the executor log is also copied into its run folder as `executor.log` (below). Tests: `tests/test_run_local.py`, `tests/test_keep_log.py`.

Each run writes `evals/results/<date>/<run_id>/`:

| File | What |
|---|---|
| `episodes.jsonl` | one `contracts.EpisodeRecord` per valid episode, appended as it finishes |
| `invalid.jsonl` | episodes that didn't count (reset/inject failed, or the fault didn't take) |
| `summary.json` | overall + per-fault numbers (`evals/metrics.py`), each rate with its n |
| `summary.md` | the same as a table, ready for the report |
| `agent.jsonl` | the agent's own INFO/WARNING log lines (`diagnoser`, `approval`, `memory` loggers): memory recalls and their ids, hypotheses assessed, confirms the guard ignored, LLM replies cut off. The evidence behind a number; no tokens or keys are logged |
| `executor.log` | with `evals/run_local.sh` only: the executor's lines for this run (`evals/keep_log.py`), e.g. `remediation rejected` with its `rule_id` and `reason`, the evidence when an agent escalates on a refused fix. Paths shown as `<repo>`/`~`, approval-token-shaped strings redacted |

`evals/results/*/*/` is gitignored; commit a run's folder deliberately (`git add -f`) when it's the
one you report on, so every number in the report points at its raw data.

## Agents

| `--agent` | What it is | Expected |
|---|---|---|
| `noop` | does nothing | **0 resolved.** If not, the oracle or a reset is broken and nothing else is trustworthy |
| `scripted` | applies each fault's `expected_fix`/`expected_params` (which the real agent never sees) through the real `Remediator`, approved by `ScriptedApprover` | **all resolved.** Upper bound; proves approval → gates → steps → oracle works end to end |
| `diagnoser-scripted` | Sai's whole diagnoser (incident API, graph, Slack approval handler, A2A client) against the executor server; only the reasoner is scripted (reads the fault's answer). Needs the executor running, see `docs/walkthroughs/phase2-diagnoser-agent.md` | **all resolved.** Upper bound through the real pipeline; `replans > 0` here means a pipeline problem (e.g. health-check timing), not the LLM |
| `diagnoser` | the same pipeline with Sai's `LLMReasoner` (model from `.env`: `LLM_MODEL`, `LLM_BASE_URL`); sees only the alert. Run id names the model; `--price-in/--price-out` (USD per 1M tokens) give the cost column. See `docs/walkthroughs/phase3-llm-agent.md` | the real numbers |

The real agent receives only the `Alert`. It must not read `fault`; `DiagnoserAgent` passes `fault`
only to the reasoner factory, and the LLM reasoner ignores it.

**What the alert says** (since 2026-11-29): the monitor's words plus what its probe saw when it fired,
e.g. `GET /health through the proxy is failing: HTTP 503 {"status": "degraded", "db": "<error>", "cache": "ok"}`
(one line, at most 300 characters of probe). Real health-check alerts carry the failing response too.
It also makes the eval **easier than a bare "it's down" page**: for dependency faults (db, cache) the
alert names the failing dependency, and for the others (bad image, bad upstream, bad config) the
body is a proxy error page or nothing. Results before and after this change aren't comparable:
compare runs with the same alert format only. The first LLM run (2026-11-29, 0/1) used the old,
bare alert. Each episode records the exact text in `alert_summary`, so a result shows what the
agent was told.

**It also changes what the memory ablation measures** (Sai's #22 review). Memory recall is keyed on
`"<service> <alert summary>"`. With the old bare alert every fault had the same key, so recall
couldn't tell faults apart. Now the key differs per fault, but some different faults still share a
byte-identical alert (the groups are listed in `faults/README.md`). So `memory=true` vs
`memory=false` from before and after the change measure different things.

**Memory per repeat** (DECISIONS 2026-11-29). By default each repeat starts with empty memory
(`memory_scope=repeat`, recorded in every episode's config). So with memory on, a fault can only
recall *other* faults from the same repeat, and the `repeat_of` pairs (`-01` runs before `-02`)
are measured once per repeat. `--config memory_scope=run` keeps one memory for the whole run. The default applies in
`run_suite` itself, so every caller gets it, not only the CLI. With `memory=false`, no scope is
recorded, since memory is empty every episode anyway. From
r2 on, every fault can then recall its own earlier incident, which measures something else:
recalling the same incident, not a related one.

## Episode rules (why the numbers are honest)

1. **The fault must be real.** Each `inject.sh` ends with `confirm ...`, which checks its own fault
   (db container stopped, proxy 502, api 503 with a db error, Redis refusing writes with OOM, api on
   the broken image). The harness then also requires the oracle to fail. Otherwise the episode is
   **invalid** and excluded, never counted as "resolved in 0 s".
2. **The oracle decides**, not the agent. The agent's own conclusion is kept in `agent_outcome`;
   `agent_outcome=resolved` with `resolved=false` is a **false resolution** and is reported.
3. **Always reset**, even after a crash or Ctrl-C.
4. **Approval wait** is recorded (`approval_wait_s`) and TTR is reported with and without it.
5. Repeats are interleaved (all faults once, then again), so machine drift doesn't land on one fault.
