# Eval run 20261127-073430-diagnoser-scripted

Agent: `diagnoser-scripted` · config: `{}` · episodes: 5 · invalid injects (excluded): 0

**Resolved 5/5** (100.0%) · TTR p50 2.81 s · p95 11.05 s · blocked actions 0 · false resolutions 0 · cost $0.0

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Blocked | False res. | Outcomes |
|---|---|---|---|---|---|---|---|---|
| api-bad-db-url-01 | 1/1 | 11.05 | 11.05 | 9.0 | 3.0 | 0 | 0 | resolved 1 |
| api-bad-image-01 | 1/1 | 2.81 | 2.81 | 7.0 | 2.0 | 0 | 0 | resolved 1 |
| cache-maxmemory-01 | 1/1 | 1.66 | 1.66 | 3.0 | 0.0 | 0 | 0 | resolved 1 |
| db-stopped-01 | 1/1 | 8.23 | 8.23 | 9.0 | 3.0 | 0 | 0 | resolved 1 |
| proxy-bad-upstream-01 | 1/1 | 0.86 | 0.86 | 5.0 | 1.0 | 0 | 0 | resolved 1 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim.
