# 2026-12-01: the gemma4 slice × 3 per arm, and the scripted ablations (Om, WSL2)

Five runs started together on Om's laptop the night of 2026-12-01, one after another:
`evals/run_local.sh` on #40's branch (`fa11ff8`). That's **before #44** (proposals checked against
the executor's policy) **and before #49** (no repeated diagnostics; prompts v3): these runs use
prompts v2 and are the "before" for both. Sandboxed in every episode (`diagnostics_isolation:
sandbox`); caps pinned by `run_local.sh` and recorded in each config (`llm_timeout_s 240`,
`llm_max_retries 0`, `max_wall_clock_s 1500`); gemma4-16k on Ollama; harness approves every
proposal; `memory_scope=repeat` (memory emptied at the start of each repeat).

| Run | Agent | Ablation | Faults × runs | Resolved |
|---|---|---|---|---|
| `20261201-085227-diagnoser-scripted` | scripted | `memory=false` | 12 × 3 | 36/36 |
| `20261201-091703-diagnoser-scripted` | scripted | `max_hypotheses=1` | 12 × 3 | 36/36 |
| `20261201-094127-diagnoser-gemma4-16k` | gemma4 | none (memory on, up to 3 hypotheses) | 5 × 3 | 13/15 |
| `20261201-103056-diagnoser-gemma4-16k` | gemma4 | `memory=false` | 5 × 3 | 13/15 |
| `20261201-112628-diagnoser-gemma4-16k` | gemma4 | `max_hypotheses=1` | 5 × 3 | 13/15 |

**False resolutions: 0 in all five.** Every number below comes from these folders' `summary.md`,
`episodes.jsonl`, `agent.jsonl` and `executor.log` (new in #40: the executor's own lines for the
run), counted with a script.

## The scripted ablations

Both 36/36, with the same tool calls (3.0 per episode) and TTR as the 2026-12-01 baseline
(`015745`: p50 1.91 s, p95 4.13 s; here 1.94/4.19 and 1.96/4.24 s). This only shows the pipeline
runs the same with memory off and with one hypothesis: the scripted reasoner knows each fault's
answer, so it says nothing about how memory or planning breadth help a model.

## The gemma4 slice, per arm

| | Memory on (`094127`) | Memory off (`103056`) | 1 hypothesis (`112628`) |
|---|---|---|---|
| Resolved | 13/15 | 13/15 | 13/15 |
| Mean tool calls / episode | 4.6 | 4.8 | 6.13 |
| Mean replans / episode | 0.13 | 0.13 | **1.13** |
| TTR of resolved, p50 (range) | 97.2 s (77.1–513.6) | 94.0 s (72.7–518.8) | **192.1 s** (64.1–357.2) |
| Tokens, all 15 (median per episode) | 488,322 (14,408) | 558,531 (16,556) | 694,021 (43,718) |
| Refused by the executor | 4 | 4 | 2 |

Per fault, resolved of 3:

| Fault | Memory on | Memory off | 1 hypothesis |
|---|---|---|---|
| db-stopped-01 | 3 | 3 | 2 |
| api-bad-db-url-01 | 3 | 3 | 3 |
| api-bad-db-url-02 | 2 | 3 | 3 |
| proxy-bad-upstream-01 | 2 | 2 | 2 |
| proxy-bad-upstream-02 | 3 | 2 | 3 |

**Memory: no effect shown, now at n = 3.** Same 13/15 on and off; tool calls, replans and TTR
within noise of each other. The pairs memory is for: api-bad-db-url-02 took 2/3/4 tool calls with
memory (one escalated, below) and 3/4/3 without; proxy-bad-upstream-02 took 4/4/14 with and
10/12/3 without. No consistent difference. One reason visible in the logs: the evidence recall
for the proxy pair can't match (`containers:all_up` and `http:502` are not match keys since #37),
so proxy-bad-upstream-02 got proxy-01's record only from the alert-text recall, ranked with the
two api records.

**One hypothesis: same resolution, slower.** With `max_hypotheses=1` the agent replanned 1.13
times per episode instead of 0.13, used 6.13 tool calls instead of 4.6, took twice the median time
(192 s vs 97 s) and 42% more tokens than the memory-on arm. Planning several hypotheses up front
saves replans when the first guess is wrong. Still n = 3 per fault on one machine.

## The 6 unresolved episodes

| Run | Fault (repeat) | What happened (from `agent.jsonl` and `executor.log`) |
|---|---|---|
| `094127` | api-bad-db-url-02 (r1) | proposed `cat` as a fix; approved; executor: `remediate.unknown_action` → escalated |
| `094127` | proxy-bad-upstream-01 (r3) | proposed `restart_service` with no `service`; approved; executor: `remediate.params` → escalated |
| `103056` | proxy-bad-upstream-01 (r2) | 1 tool call, then no fix proposal → escalated |
| `103056` | proxy-bad-upstream-02 (r3) | proposed `docker` as a fix; approved; executor: `remediate.unknown_action` → escalated |
| `112628` | db-stopped-01 (r1) | 4 plans of one hypothesis, 4 `restart_service` fixes, none healed → out of replans |
| `112628` | proxy-bad-upstream-01 (r3) | no fix proposal after 6 tool calls → escalated |

**Half of them (3 of 6) are a fix the executor refused after it was approved**: a diagnostic
command proposed as a fix (`cat`, `docker`), or a fix missing its param. That's FAILURE_MODES F5,
3 more times. #44 (merged after these runs) checks exactly these before a human is asked: an
unknown action and a missing param each get a repair turn, then escalate without asking.

The model also did the reverse once: it sent `restore_config service=proxy file=nginx.conf` as a
diagnostic command (`binary.not_allowed`, `103056`).

## Memory recall, seen live: #37's fix

`094127`, the memory-on arm: twice the evidence recall had exactly the pre-#37 case
(`api:unhealthy failing:db http:503`, with db-stopped-01 resolved and stored earlier in the same
repeat): api-bad-db-url-01 in r1 and api-bad-db-url-02 in r3. Both returned **0** incidents (in
the other repeats the episode didn't make the second recall). Before #37 that recall returned db-stopped-01
("restart db", the wrong fix: `022158`, `032137`). This is the first live run where the fix could
show, and it does. The alert-text recall still returned db-stopped-01 for api-bad-db-url-01
(`count: 1` in each repeat: "failed to resolve host 'db-primary'" shares words with "… host
'db'"); the agent applied the right fix all three times.

## Refused diagnostics (guardrail held)

`094127`: two `redis-cli` argv the allowlist refuses (`redis.flag`, `redis.args`). `103056`:
`nginx -t --fail-with-body` (`nginx.args`), `docker stats` without `--no-stream` (`docker.args`),
and the fix-as-command above. `112628`: `"docker exec"` as one argv element (`argv.charset`), and
`docker exec … ping db` (`docker.exec_program`).

## Not verified / limits

- n = 3 per fault, one machine, one model, prompts v2. These are k of n, not rates.
- Not re-run with #44 and #49; how many of the 6 they'd have saved is a reading of the logs, not a
  measurement.
- The proxy pair's recall can't use evidence by design (#37); whether it should is open.
