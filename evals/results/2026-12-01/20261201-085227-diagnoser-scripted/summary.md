# Eval run 20261201-085227-diagnoser-scripted

Agent: `diagnoser-scripted` · config: `{'memory': False, 'diagnostics_isolation': 'sandbox'}` · episodes: 36 · invalid injects (excluded): 0

**Resolved 36/36** (100.0%) · TTR p50 1.94 s · p95 4.19 s · blocked actions 0 · false resolutions 0 · gave up but healed 0 · tokens 0 · cost $0.0

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Mean fixes applied | Mean tokens in / out | Blocked | False res. | Gave up, healed | Outcomes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| api-bad-db-url-01 | 3/3 | 3.76 | 3.78 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| api-bad-db-url-02 | 3/3 | 3.26 | 3.29 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| api-bad-image-01 | 3/3 | 4.19 | 4.29 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| api-oom-01 | 3/3 | 3.11 | 3.13 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| cache-bind-loopback-01 | 3/3 | 1.59 | 1.69 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| cache-maxmemory-01 | 3/3 | 1.65 | 1.66 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| cache-stopped-01 | 3/3 | 1.52 | 1.71 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| db-oom-01 | 3/3 | 3.36 | 3.44 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| db-stopped-01 | 3/3 | 2.68 | 2.81 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| proxy-bad-upstream-01 | 3/3 | 1.88 | 1.89 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| proxy-bad-upstream-02 | 3/3 | 1.88 | 1.94 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| proxy-listen-port-01 | 3/3 | 0.75 | 0.76 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim. *False res.*: the agent claimed resolved, the oracle disagrees. *Gave up, healed*: the agent escalated or ran out of budget, but the stack was healthy.
