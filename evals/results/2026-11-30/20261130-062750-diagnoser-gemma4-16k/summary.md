# Eval run 20261130-062750-diagnoser-gemma4-16k

Agent: `diagnoser-gemma4-16k` · config: `{'llm_model': 'gemma4-16k', 'llm_base_url': 'http://127.0.0.1:11434/v1', 'price_in_per_mtok': 0.0, 'price_out_per_mtok': 0.0}` · episodes: 1 · invalid injects (excluded): 0

**Resolved 1/1** (100.0%) · TTR p50 300.27 s · p95 300.27 s · blocked actions 0 · false resolutions 0 · gave up but healed 0 · tokens 17873 · cost $0.0

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Mean fixes applied | Mean tokens in / out | Blocked | False res. | Gave up, healed | Outcomes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| db-stopped-01 | 1/1 | 300.27 | 300.27 | 4.0 | 0.0 | 1.0 | 13249.0 / 4624.0 | 0 | 0 | 0 | resolved 1 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim. *False res.*: the agent claimed resolved, the oracle disagrees. *Gave up, healed*: the agent escalated or ran out of budget, but the stack was healthy.
