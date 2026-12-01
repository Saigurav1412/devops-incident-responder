# Eval run 20261201-022158-diagnoser-gemma4-16k

Agent: `diagnoser-gemma4-16k` · config: `{'memory_scope': 'repeat', 'llm_model': 'gemma4-16k', 'llm_base_url': 'http://127.0.0.1:11434/v1', 'price_in_per_mtok': 0.0, 'price_out_per_mtok': 0.0, 'diagnostics_isolation': 'sandbox'}` · episodes: 5 · invalid injects (excluded): 0

**Resolved 4/5** (80.0%) · TTR p50 154.54 s · p95 429.27 s · blocked actions 2 · false resolutions 0 · gave up but healed 0 · tokens 365478 · cost $0.0

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Mean fixes applied | Mean tokens in / out | Blocked | False res. | Gave up, healed | Outcomes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| api-bad-db-url-01 | 1/1 | 429.27 | 429.27 | 7.0 | 0.0 | 1.0 | 59604.0 / 19512.0 | 0 | 0 | 0 | resolved 1 |
| api-bad-db-url-02 | 1/1 | 154.54 | 154.54 | 4.0 | 0.0 | 1.0 | 14664.0 / 7461.0 | 0 | 0 | 0 | resolved 1 |
| db-stopped-01 | 1/1 | 152.49 | 152.49 | 4.0 | 0.0 | 1.0 | 19639.0 / 6064.0 | 0 | 0 | 0 | resolved 1 |
| proxy-bad-upstream-01 | 0/1 | — | — | 10.0 | 1.0 | 0.0 | 128578.0 / 22750.0 | 2 | 0 | 0 | budget_exceeded 1 |
| proxy-bad-upstream-02 | 1/1 | 400.07 | 400.07 | 10.0 | 1.0 | 2.0 | 69155.0 / 18051.0 | 0 | 0 | 0 | resolved 1 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim. *False res.*: the agent claimed resolved, the oracle disagrees. *Gave up, healed*: the agent escalated or ran out of budget, but the stack was healthy.
