# Eval run 20261201-103056-diagnoser-gemma4-16k

Agent: `diagnoser-gemma4-16k` · config: `{'memory': False, 'llm_model': 'gemma4-16k', 'llm_base_url': 'http://127.0.0.1:11434/v1', 'price_in_per_mtok': 0.0, 'price_out_per_mtok': 0.0, 'llm_timeout_s': 240.0, 'llm_max_retries': 0, 'max_wall_clock_s': 1500, 'diagnostics_isolation': 'sandbox'}` · episodes: 15 · invalid injects (excluded): 0

**Resolved 13/15** (86.7%) · TTR p50 93.98 s · p95 518.81 s · blocked actions 4 · false resolutions 0 · gave up but healed 0 · tokens 558531 · cost $0.0

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Mean fixes applied | Mean tokens in / out | Blocked | False res. | Gave up, healed | Outcomes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| api-bad-db-url-01 | 3/3 | 86.24 | 93.98 | 3.0 | 0.0 | 1.0 | 8088.3 / 3840.3 | 0 | 0 | 0 | resolved 3 |
| api-bad-db-url-02 | 3/3 | 91.36 | 130.74 | 3.33 | 0.0 | 1.0 | 10360.7 / 4916.3 | 0 | 0 | 0 | resolved 3 |
| db-stopped-01 | 3/3 | 93.06 | 132.82 | 3.33 | 0.0 | 1.0 | 10763.0 / 4764.3 | 0 | 0 | 0 | resolved 3 |
| proxy-bad-upstream-01 | 2/3 | 271.95 | 429.66 | 6.0 | 0.33 | 1.0 | 47646.3 / 11617.3 | 1 | 0 | 0 | escalated 1, resolved 2 |
| proxy-bad-upstream-02 | 2/3 | 487.41 | 518.81 | 8.33 | 0.33 | 1.0 | 67214.0 / 16966.3 | 3 | 0 | 0 | escalated 1, resolved 2 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim. *False res.*: the agent claimed resolved, the oracle disagrees. *Gave up, healed*: the agent escalated or ran out of budget, but the stack was healthy.
