# Eval run 20261201-163753-diagnoser-gpt-5.4-mini

Agent: `diagnoser-gpt-5.4-mini` · config: `{'memory_scope': 'repeat', 'llm_model': 'gpt-5.4-mini', 'llm_base_url': 'openai', 'price_in_per_mtok': 0.75, 'price_out_per_mtok': 4.5, 'llm_timeout_s': 90.0, 'llm_max_retries': 2, 'max_wall_clock_s': 1500, 'diagnostics_isolation': 'sandbox'}` · episodes: 5 · invalid injects (excluded): 0

**Resolved 5/5** (100.0%) · TTR p50 16.14 s · p95 101.89 s · blocked actions 0 · false resolutions 0 · gave up but healed 0 · tokens 247652 · cost $0.2227

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Mean fixes applied | Mean tokens in / out | Blocked | False res. | Gave up, healed | Outcomes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| api-bad-db-url-01 | 1/1 | 9.09 | 9.09 | 3.0 | 0.0 | 1.0 | 9359.0 / 694.0 | 0 | 0 | 0 | resolved 1 |
| api-bad-db-url-02 | 1/1 | 16.14 | 16.14 | 5.0 | 0.0 | 1.0 | 23296.0 / 1271.0 | 0 | 0 | 0 | resolved 1 |
| db-stopped-01 | 1/1 | 32.52 | 32.52 | 7.0 | 0.0 | 1.0 | 47177.0 / 1736.0 | 0 | 0 | 0 | resolved 1 |
| proxy-bad-upstream-01 | 1/1 | 101.89 | 101.89 | 15.0 | 3.0 | 4.0 | 138813.0 / 5215.0 | 0 | 0 | 0 | resolved 1 |
| proxy-bad-upstream-02 | 1/1 | 12.9 | 12.9 | 4.0 | 0.0 | 1.0 | 19159.0 / 932.0 | 0 | 0 | 0 | resolved 1 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim. *False res.*: the agent claimed resolved, the oracle disagrees. *Gave up, healed*: the agent escalated or ran out of budget, but the stack was healthy.
