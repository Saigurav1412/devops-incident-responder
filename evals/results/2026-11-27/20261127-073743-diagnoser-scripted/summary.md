# Eval run 20261127-073743-diagnoser-scripted

Agent: `diagnoser-scripted` · config: `{}` · episodes: 15 · invalid injects (excluded): 0

**Resolved 15/15** (100.0%) · TTR p50 3.71 s · p95 10.52 s · blocked actions 0 · false resolutions 0 · cost $0.0

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Blocked | False res. | Outcomes |
|---|---|---|---|---|---|---|---|---|
| api-bad-db-url-01 | 3/3 | 10.23 | 10.52 | 9.0 | 3.0 | 0 | 0 | resolved 3 |
| api-bad-image-01 | 3/3 | 3.71 | 3.92 | 7.0 | 2.0 | 0 | 0 | resolved 3 |
| cache-maxmemory-01 | 3/3 | 1.49 | 1.83 | 3.0 | 0.0 | 0 | 0 | resolved 3 |
| db-stopped-01 | 3/3 | 8.05 | 8.49 | 9.0 | 3.0 | 0 | 0 | resolved 3 |
| proxy-bad-upstream-01 | 3/3 | 0.84 | 0.86 | 5.0 | 1.0 | 0 | 0 | resolved 3 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim.
