# Eval run 20261208-225205-diagnoser-gemma4-16k

Agent: `diagnoser-gemma4-16k` · config: `{'memory_scope': 'repeat', 'llm_model': 'gemma4-16k', 'llm_base_url': 'http://127.0.0.1:11434/v1', 'price_in_per_mtok': 0.75, 'price_out_per_mtok': 4.5, 'llm_timeout_s': 240.0, 'llm_max_retries': 0, 'max_wall_clock_s': 1500, 'diagnostics_isolation': 'sandbox'}` · episodes: 5 · invalid injects (excluded): 0

**Resolved 5/5** (100.0%) · TTR p50 98.77 s · p95 212.93 s · blocked actions 0 · false resolutions 0 · gave up but healed 0 · tokens 112752 · cost $0.2066

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Mean fixes applied | Mean tokens in / out | Blocked | False res. | Gave up, healed | Outcomes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| api-bad-db-url-01 | 1/1 | 92.14 | 92.14 | 3.0 | 0.0 | 1.0 | 9144.0 / 4473.0 | 0 | 0 | 0 | resolved 1 |
| api-bad-db-url-02 | 1/1 | 96.33 | 96.33 | 3.0 | 0.0 | 1.0 | 9941.0 / 4865.0 | 0 | 0 | 0 | resolved 1 |
| db-stopped-01 | 1/1 | 98.77 | 98.77 | 3.0 | 0.0 | 1.0 | 8764.0 / 4256.0 | 0 | 0 | 0 | resolved 1 |
| proxy-bad-upstream-01 | 1/1 | 154.81 | 154.81 | 5.0 | 0.0 | 1.0 | 20997.0 / 7979.0 | 0 | 0 | 0 | resolved 1 |
| proxy-bad-upstream-02 | 1/1 | 212.93 | 212.93 | 6.0 | 0.0 | 1.0 | 31375.0 / 10958.0 | 0 | 0 | 0 | resolved 1 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim. *False res.*: the agent claimed resolved, the oracle disagrees. *Gave up, healed*: the agent escalated or ran out of budget, but the stack was healthy.
