# Eval run 20261201-032137-diagnoser-gemma4-16k

Agent: `diagnoser-gemma4-16k` · config: `{'memory_scope': 'repeat', 'llm_model': 'gemma4-16k', 'llm_base_url': 'http://127.0.0.1:11434/v1', 'price_in_per_mtok': 0.0, 'price_out_per_mtok': 0.0, 'diagnostics_isolation': 'sandbox'}` · episodes: 5 · invalid injects (excluded): 0

**Resolved 3/5** (60.0%) · TTR p50 450.14 s · p95 502.36 s · blocked actions 0 · false resolutions 0 · gave up but healed 0 · tokens 218841 · cost $0.0

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Mean fixes applied | Mean tokens in / out | Blocked | False res. | Gave up, healed | Outcomes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| api-bad-db-url-01 | 1/1 | 502.36 | 502.36 | 4.0 | 0.0 | 1.0 | 15181.0 / 6576.0 | 0 | 0 | 0 | resolved 1 |
| api-bad-db-url-02 | 1/1 | 298.22 | 298.22 | 3.0 | 0.0 | 1.0 | 9151.0 / 4383.0 | 0 | 0 | 0 | resolved 1 |
| db-stopped-01 | 1/1 | 450.14 | 450.14 | 4.0 | 0.0 | 1.0 | 13619.0 / 6623.0 | 0 | 0 | 0 | resolved 1 |
| proxy-bad-upstream-01 | 0/1 | — | — | 8.0 | 1.0 | 1.0 | 63129.0 / 18752.0 | 0 | 0 | 0 | budget_exceeded 1 |
| proxy-bad-upstream-02 | 0/1 | — | — | 7.0 | 1.0 | 0.0 | 62178.0 / 19249.0 | 0 | 0 | 0 | budget_exceeded 1 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim. *False res.*: the agent claimed resolved, the oracle disagrees. *Gave up, healed*: the agent escalated or ran out of budget, but the stack was healthy.
