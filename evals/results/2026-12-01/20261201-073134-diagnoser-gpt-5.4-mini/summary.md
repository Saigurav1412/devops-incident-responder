# Eval run 20261201-073134-diagnoser-gpt-5.4-mini

Agent: `diagnoser-gpt-5.4-mini` · config: `{'memory_scope': 'repeat', 'llm_model': 'gpt-5.4-mini', 'llm_base_url': 'openai', 'price_in_per_mtok': 0.75, 'price_out_per_mtok': 4.5, 'llm_timeout_s': 90.0, 'llm_max_retries': 2, 'max_wall_clock_s': 1500, 'diagnostics_isolation': 'sandbox'}` · episodes: 5 · invalid injects (excluded): 0

**Resolved 3/5** (60.0%) · TTR p50 15.01 s · p95 42.04 s · blocked actions 1 · false resolutions 0 · gave up but healed 0 · tokens 458315 · cost $0.3998

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Mean fixes applied | Mean tokens in / out | Blocked | False res. | Gave up, healed | Outcomes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| api-bad-db-url-01 | 1/1 | 15.01 | 15.01 | 5.0 | 0.0 | 1.0 | 22192.0 / 1148.0 | 0 | 0 | 0 | resolved 1 |
| api-bad-db-url-02 | 1/1 | 12.5 | 12.5 | 4.0 | 0.0 | 1.0 | 16709.0 / 1017.0 | 0 | 0 | 0 | resolved 1 |
| db-stopped-01 | 0/1 | — | — | 17.0 | 3.0 | 4.0 | 138704.0 / 5537.0 | 1 | 0 | 0 | escalated 1 |
| proxy-bad-upstream-01 | 0/1 | — | — | 14.0 | 1.0 | 1.0 | 149316.0 / 3541.0 | 0 | 0 | 0 | budget_exceeded 1 |
| proxy-bad-upstream-02 | 1/1 | 42.04 | 42.04 | 11.0 | 1.0 | 1.0 | 116431.0 / 3720.0 | 0 | 0 | 0 | resolved 1 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim. *False res.*: the agent claimed resolved, the oracle disagrees. *Gave up, healed*: the agent escalated or ran out of budget, but the stack was healthy.
