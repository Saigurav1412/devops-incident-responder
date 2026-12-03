# Eval run 20261201-112628-diagnoser-gemma4-16k

Agent: `diagnoser-gemma4-16k` · config: `{'max_hypotheses': 1, 'memory_scope': 'repeat', 'llm_model': 'gemma4-16k', 'llm_base_url': 'http://127.0.0.1:11434/v1', 'price_in_per_mtok': 0.0, 'price_out_per_mtok': 0.0, 'llm_timeout_s': 240.0, 'llm_max_retries': 0, 'max_wall_clock_s': 1500, 'diagnostics_isolation': 'sandbox'}` · episodes: 15 · invalid injects (excluded): 0

**Resolved 13/15** (86.7%) · TTR p50 192.08 s · p95 357.17 s · blocked actions 2 · false resolutions 0 · gave up but healed 0 · tokens 694021 · cost $0.0

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Mean fixes applied | Mean tokens in / out | Blocked | False res. | Gave up, healed | Outcomes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| api-bad-db-url-01 | 3/3 | 192.08 | 316.96 | 6.0 | 0.67 | 1.67 | 28424.7 / 7890.3 | 0 | 0 | 0 | resolved 3 |
| api-bad-db-url-02 | 3/3 | 182.76 | 252.88 | 4.67 | 0.67 | 1.0 | 20900.3 / 8092.7 | 0 | 0 | 0 | resolved 3 |
| db-stopped-01 | 2/3 | 64.07 | 173.89 | 7.33 | 1.33 | 2.0 | 35388.7 / 11881.0 | 1 | 0 | 0 | escalated 1, resolved 2 |
| proxy-bad-upstream-01 | 2/3 | 186.77 | 357.17 | 6.33 | 2.0 | 0.67 | 51344.7 / 13938.7 | 0 | 0 | 0 | escalated 1, resolved 2 |
| proxy-bad-upstream-02 | 3/3 | 220.35 | 231.07 | 6.33 | 1.0 | 1.0 | 43134.7 / 10344.7 | 1 | 0 | 0 | resolved 3 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim. *False res.*: the agent claimed resolved, the oracle disagrees. *Gave up, healed*: the agent escalated or ran out of budget, but the stack was healthy.
