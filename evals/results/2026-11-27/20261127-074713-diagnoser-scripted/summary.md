# Eval run 20261127-074713-diagnoser-scripted

Agent: `diagnoser-scripted` · config: `{'memory': False}` · episodes: 5 · invalid injects (excluded): 0

**Resolved 5/5** (100.0%) · TTR p50 3.71 s · p95 10.22 s · blocked actions 0 · false resolutions 0 · cost $0.0

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Blocked | False res. | Outcomes |
|---|---|---|---|---|---|---|---|---|
| api-bad-db-url-01 | 1/1 | 10.22 | 10.22 | 9.0 | 3.0 | 0 | 0 | resolved 1 |
| api-bad-image-01 | 1/1 | 3.71 | 3.71 | 7.0 | 2.0 | 0 | 0 | resolved 1 |
| cache-maxmemory-01 | 1/1 | 1.4 | 1.4 | 3.0 | 0.0 | 0 | 0 | resolved 1 |
| db-stopped-01 | 1/1 | 8.17 | 8.17 | 9.0 | 3.0 | 0 | 0 | resolved 1 |
| proxy-bad-upstream-01 | 1/1 | 0.9 | 0.9 | 5.0 | 1.0 | 0 | 0 | resolved 1 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim.
