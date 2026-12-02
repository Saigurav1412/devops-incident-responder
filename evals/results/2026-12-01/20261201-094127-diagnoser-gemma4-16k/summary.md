# Eval run 20261201-094127-diagnoser-gemma4-16k

Agent: `diagnoser-gemma4-16k` · config: `{'memory_scope': 'repeat', 'llm_model': 'gemma4-16k', 'llm_base_url': 'http://127.0.0.1:11434/v1', 'price_in_per_mtok': 0.0, 'price_out_per_mtok': 0.0, 'llm_timeout_s': 240.0, 'llm_max_retries': 0, 'max_wall_clock_s': 1500, 'diagnostics_isolation': 'sandbox'}` · episodes: 15 · invalid injects (excluded): 0

**Resolved 13/15** (86.7%) · TTR p50 97.21 s · p95 513.58 s · blocked actions 4 · false resolutions 0 · gave up but healed 0 · tokens 488322 · cost $0.0

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Mean fixes applied | Mean tokens in / out | Blocked | False res. | Gave up, healed | Outcomes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| api-bad-db-url-01 | 3/3 | 84.39 | 85.8 | 3.0 | 0.0 | 1.0 | 8664.3 / 3936.7 | 0 | 0 | 0 | resolved 3 |
| api-bad-db-url-02 | 2/3 | 84.56 | 148.71 | 3.0 | 0.0 | 0.67 | 11084.3 / 5336.0 | 1 | 0 | 0 | escalated 1, resolved 2 |
| db-stopped-01 | 3/3 | 83.19 | 97.21 | 3.0 | 0.0 | 1.0 | 8522.0 / 3843.7 | 0 | 0 | 0 | resolved 3 |
| proxy-bad-upstream-01 | 2/3 | 127.88 | 299.89 | 6.67 | 0.33 | 1.0 | 44755.0 / 12009.3 | 1 | 0 | 0 | escalated 1, resolved 2 |
| proxy-bad-upstream-02 | 3/3 | 132.73 | 513.58 | 7.33 | 0.33 | 1.33 | 53296.0 / 11326.7 | 2 | 0 | 0 | resolved 3 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim. *False res.*: the agent claimed resolved, the oracle disagrees. *Gave up, healed*: the agent escalated or ran out of budget, but the stack was healthy.
