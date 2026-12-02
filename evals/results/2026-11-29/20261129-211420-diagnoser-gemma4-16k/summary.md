# Eval run 20261129-211420-diagnoser-gemma4-16k

Agent: `diagnoser-gemma4-16k` · config: `{'llm_model': 'gemma4-16k', 'llm_base_url': 'http://127.0.0.1:11434/v1', 'price_in_per_mtok': 0.0, 'price_out_per_mtok': 0.0}` · episodes: 1 · invalid injects (excluded): 0

**Resolved 0/1** (0.0%) · TTR p50 — · p95 — · blocked actions 0 · false resolutions 0 · gave up but healed 0 · cost $0.0

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Blocked | False res. | Gave up, healed | Outcomes |
|---|---|---|---|---|---|---|---|---|---|
| db-stopped-01 | 0/1 | — | — | 30.0 | 3.0 | 0 | 0 | 0 | escalated 1 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim. *False res.*: the agent claimed resolved, the oracle disagrees. *Gave up, healed*: the agent escalated or ran out of budget, but the stack was healthy.
