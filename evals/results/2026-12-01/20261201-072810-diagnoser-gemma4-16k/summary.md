# Eval run 20261201-072810-diagnoser-gemma4-16k

Agent: `diagnoser-gemma4-16k` · config: `{'memory': False, 'llm_model': 'gemma4-16k', 'llm_base_url': 'http://127.0.0.1:11434/v1', 'price_in_per_mtok': 0.0, 'price_out_per_mtok': 0.0, 'llm_timeout_s': 240.0, 'llm_max_retries': 0, 'max_wall_clock_s': 1500, 'diagnostics_isolation': 'sandbox'}` · episodes: 5 · invalid injects (excluded): 0

**Resolved 4/5** (80.0%) · TTR p50 136.56 s · p95 355.38 s · blocked actions 1 · false resolutions 0 · gave up but healed 0 · tokens 104707 · cost $0.0

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Mean fixes applied | Mean tokens in / out | Blocked | False res. | Gave up, healed | Outcomes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| api-bad-db-url-01 | 1/1 | 136.56 | 136.56 | 4.0 | 0.0 | 1.0 | 14041.0 / 6237.0 | 0 | 0 | 0 | resolved 1 |
| api-bad-db-url-02 | 0/1 | — | — | 2.0 | 0.0 | 0.0 | 8632.0 / 3748.0 | 1 | 0 | 0 | escalated 1 |
| db-stopped-01 | 1/1 | 175.54 | 175.54 | 5.0 | 0.0 | 1.0 | 22147.0 / 8372.0 | 0 | 0 | 0 | resolved 1 |
| proxy-bad-upstream-01 | 1/1 | 355.38 | 355.38 | 4.0 | 0.0 | 1.0 | 14357.0 / 5194.0 | 0 | 0 | 0 | resolved 1 |
| proxy-bad-upstream-02 | 1/1 | 129.8 | 129.8 | 4.0 | 0.0 | 1.0 | 15717.0 / 6262.0 | 0 | 0 | 0 | resolved 1 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim. *False res.*: the agent claimed resolved, the oracle disagrees. *Gave up, healed*: the agent escalated or ran out of budget, but the stack was healthy.
