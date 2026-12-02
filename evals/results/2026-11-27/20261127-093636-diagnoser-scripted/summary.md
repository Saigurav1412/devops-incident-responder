# Eval run 20261127-093636-diagnoser-scripted

Agent: `diagnoser-scripted` · config: `{}` · episodes: 15 · invalid injects (excluded): 0

**Resolved 15/15** (100.0%) · TTR p50 3.37 s · p95 5.18 s · blocked actions 0 · false resolutions 0 · gave up but healed 0 · cost $0.0

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Blocked | False res. | Gave up, healed | Outcomes |
|---|---|---|---|---|---|---|---|---|---|
| api-bad-db-url-01 | 3/3 | 4.1 | 4.45 | 4.0 | 0.0 | 0 | 0 | 0 | resolved 3 |
| api-bad-image-01 | 3/3 | 4.99 | 5.18 | 4.0 | 0.0 | 0 | 0 | 0 | resolved 3 |
| cache-maxmemory-01 | 3/3 | 1.55 | 1.69 | 3.0 | 0.0 | 0 | 0 | 0 | resolved 3 |
| db-stopped-01 | 3/3 | 3.37 | 3.42 | 4.0 | 0.0 | 0 | 0 | 0 | resolved 3 |
| proxy-bad-upstream-01 | 3/3 | 2.65 | 2.7 | 4.0 | 0.0 | 0 | 0 | 0 | resolved 3 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim. *False res.*: the agent claimed resolved, the oracle disagrees. *Gave up, healed*: the agent escalated or ran out of budget, but the stack was healthy.
