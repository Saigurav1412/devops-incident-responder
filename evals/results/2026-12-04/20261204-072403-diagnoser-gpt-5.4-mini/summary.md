# Eval run 20261204-072403-diagnoser-gpt-5.4-mini

Agent: `diagnoser-gpt-5.4-mini` · config: `{'memory_scope': 'repeat', 'llm_model': 'gpt-5.4-mini', 'llm_base_url': 'openai', 'price_in_per_mtok': 0.75, 'price_out_per_mtok': 4.5, 'llm_timeout_s': 240.0, 'llm_max_retries': 0, 'max_wall_clock_s': 1500, 'diagnostics_isolation': 'sandbox'}` · episodes: 15 · invalid injects (excluded): 0

**Resolved 14/15** (93.3%) · TTR p50 15.29 s · p95 93.69 s · blocked actions 0 · false resolutions 0 · gave up but healed 0 · tokens 627929 · cost $0.5696

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Mean fixes applied | Mean tokens in / out | Blocked | False res. | Gave up, healed | Outcomes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| api-bad-db-url-01 | 3/3 | 16.06 | 16.58 | 4.67 | 0.0 | 1.0 | 20842.7 / 1075.3 | 0 | 0 | 0 | resolved 3 |
| api-bad-db-url-02 | 3/3 | 15.29 | 26.83 | 5.33 | 0.33 | 1.0 | 29500.0 / 1577.3 | 0 | 0 | 0 | resolved 3 |
| db-stopped-01 | 2/3 | 14.61 | 20.14 | 8.33 | 1.0 | 2.0 | 54266.0 / 2363.3 | 0 | 0 | 0 | escalated 1, resolved 2 |
| proxy-bad-upstream-01 | 3/3 | 22.6 | 93.69 | 9.33 | 1.0 | 2.0 | 68442.0 / 2563.7 | 0 | 0 | 0 | resolved 3 |
| proxy-bad-upstream-02 | 3/3 | 14.79 | 15.07 | 5.0 | 0.0 | 1.0 | 27493.7 / 1185.7 | 0 | 0 | 0 | resolved 3 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim. *False res.*: the agent claimed resolved, the oracle disagrees. *Gave up, healed*: the agent escalated or ran out of budget, but the stack was healthy.
