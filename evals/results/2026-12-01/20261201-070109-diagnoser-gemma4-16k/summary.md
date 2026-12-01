# Eval run 20261201-070109-diagnoser-gemma4-16k

Agent: `diagnoser-gemma4-16k` · config: `{'memory': False, 'llm_model': 'gemma4-16k', 'llm_base_url': 'http://127.0.0.1:11434/v1', 'price_in_per_mtok': 0.0, 'price_out_per_mtok': 0.0, 'llm_timeout_s': 240.0, 'llm_max_retries': 0, 'max_wall_clock_s': 1500, 'diagnostics_isolation': 'sandbox'}` · episodes: 5 · invalid injects (excluded): 0

**Resolved 4/5** (80.0%) · TTR p50 98.9 s · p95 286.85 s · blocked actions 1 · false resolutions 0 · gave up but healed 0 · tokens 265426 · cost $0.0

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Mean fixes applied | Mean tokens in / out | Blocked | False res. | Gave up, healed | Outcomes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| api-bad-db-url-01 | 1/1 | 76.34 | 76.34 | 3.0 | 0.0 | 1.0 | 7759.0 / 3533.0 | 0 | 0 | 0 | resolved 1 |
| api-bad-db-url-02 | 1/1 | 186.12 | 186.12 | 5.0 | 0.0 | 1.0 | 22648.0 / 9060.0 | 0 | 0 | 0 | resolved 1 |
| db-stopped-01 | 1/1 | 98.9 | 98.9 | 3.0 | 0.0 | 1.0 | 8515.0 / 4044.0 | 0 | 0 | 0 | resolved 1 |
| proxy-bad-upstream-01 | 0/1 | — | — | 10.0 | 0.0 | 0.0 | 131633.0 / 26577.0 | 1 | 0 | 0 | budget_exceeded 1 |
| proxy-bad-upstream-02 | 1/1 | 286.85 | 286.85 | 7.0 | 1.0 | 2.0 | 38811.0 / 12846.0 | 0 | 0 | 0 | resolved 1 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim. *False res.*: the agent claimed resolved, the oracle disagrees. *Gave up, healed*: the agent escalated or ran out of budget, but the stack was healthy.
