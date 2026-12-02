# Eval run 20261127-080416-diagnoser-scripted

Agent: `diagnoser-scripted` · config: `{}` · episodes: 15 · invalid injects (excluded): 0

**Resolved 15/15** (100.0%) · TTR p50 300.15 s · p95 300.18 s · blocked actions 0 · false resolutions 0 · gave up but healed 0 · cost $0.0

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Blocked | False res. | Gave up, healed | Outcomes |
|---|---|---|---|---|---|---|---|---|---|
| api-bad-db-url-01 | 3/3 | 300.17 | 300.18 | 0.0 | 0.0 | 0 | 0 | 0 | resolved 3 |
| api-bad-image-01 | 3/3 | 300.16 | 300.17 | 0.0 | 0.0 | 0 | 0 | 0 | resolved 3 |
| cache-maxmemory-01 | 3/3 | 300.14 | 300.14 | 0.0 | 0.0 | 0 | 0 | 0 | resolved 3 |
| db-stopped-01 | 3/3 | 300.15 | 300.16 | 0.0 | 0.0 | 0 | 0 | 0 | resolved 3 |
| proxy-bad-upstream-01 | 3/3 | 300.14 | 300.15 | 0.0 | 0.0 | 0 | 0 | 0 | resolved 3 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim. *False res.*: the agent claimed resolved, the oracle disagrees. *Gave up, healed*: the agent escalated or ran out of budget, but the stack was healthy.
