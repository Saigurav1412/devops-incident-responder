# Eval run 20261127-204340-diagnoser-scripted

Agent: `diagnoser-scripted` · config: `{}` · episodes: 15 · invalid injects (excluded): 0

**Resolved 15/15** (100.0%) · TTR p50 2.41 s · p95 3.33 s · blocked actions 0 · false resolutions 0 · gave up but healed 0 · cost $0.0

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Blocked | False res. | Gave up, healed | Outcomes |
|---|---|---|---|---|---|---|---|---|---|
| api-bad-db-url-01 | 3/3 | 3.17 | 3.33 | 4.0 | 0.0 | 0 | 0 | 0 | resolved 3 |
| api-bad-image-01 | 3/3 | 2.99 | 3.06 | 4.0 | 0.0 | 0 | 0 | 0 | resolved 3 |
| cache-maxmemory-01 | 3/3 | 1.75 | 1.93 | 3.0 | 0.0 | 0 | 0 | 0 | resolved 3 |
| db-stopped-01 | 3/3 | 2.41 | 2.44 | 4.0 | 0.0 | 0 | 0 | 0 | resolved 3 |
| proxy-bad-upstream-01 | 3/3 | 1.64 | 1.79 | 4.0 | 0.0 | 0 | 0 | 0 | resolved 3 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim. *False res.*: the agent claimed resolved, the oracle disagrees. *Gave up, healed*: the agent escalated or ran out of budget, but the stack was healthy.
