# Eval run 20261127-064332-scripted

Agent: `scripted` · config: `{}` · episodes: 15 · invalid injects (excluded): 0

**Resolved 15/15** (100.0%) · TTR p50 4.2 s · p95 5.94 s · blocked actions 0 · false resolutions 0 · cost $0.0

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Blocked | False res. | Outcomes |
|---|---|---|---|---|---|---|---|---|
| api-bad-db-url-01 | 3/3 | 4.97 | 5.06 | 2.0 | 0.0 | 0 | 0 | resolved 3 |
| api-bad-image-01 | 3/3 | 5.82 | 5.94 | 2.0 | 0.0 | 0 | 0 | resolved 3 |
| cache-maxmemory-01 | 3/3 | 1.28 | 1.35 | 2.0 | 0.0 | 0 | 0 | resolved 3 |
| db-stopped-01 | 3/3 | 4.2 | 4.22 | 2.0 | 0.0 | 0 | 0 | resolved 3 |
| proxy-bad-upstream-01 | 3/3 | 3.44 | 3.44 | 2.0 | 0.0 | 0 | 0 | resolved 3 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim.
