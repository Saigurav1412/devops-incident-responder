# Eval run 20261130-063607-diagnoser-gemma4-16k

Agent: `diagnoser-gemma4-16k` · config: `{'llm_model': 'gemma4-16k', 'llm_base_url': 'http://127.0.0.1:11434/v1', 'price_in_per_mtok': 0.0, 'price_out_per_mtok': 0.0}` · episodes: 4 · invalid injects (excluded): 0

**Resolved 2/4** (50.0%) · TTR p50 479.36 s · p95 1369.54 s · blocked actions 0 · false resolutions 0 · gave up but healed 0 · tokens 76490 · cost $0.0

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Mean fixes applied | Mean tokens in / out | Blocked | False res. | Gave up, healed | Outcomes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| api-bad-db-url-01 | 1/1 | 1369.54 | 1369.54 | 8.0 | 1.0 | 2.0 | 39304.0 / 15814.0 | 0 | 0 | 0 | resolved 1 |
| api-bad-db-url-02 | 1/1 | 479.36 | 479.36 | 4.0 | 0.0 | 1.0 | 15268.0 / 6104.0 | 0 | 0 | 0 | resolved 1 |
| proxy-bad-upstream-01 | 0/1 | — | — | 0.0 | 0.0 | 0.0 | 0.0 / 0.0 | 0 | 0 | 0 | timeout 1 |
| proxy-bad-upstream-02 | 0/1 | — | — | 0.0 | 0.0 | 0.0 | 0.0 / 0.0 | 0 | 0 | 0 | timeout 1 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim. *False res.*: the agent claimed resolved, the oracle disagrees. *Gave up, healed*: the agent escalated or ran out of budget, but the stack was healthy.
