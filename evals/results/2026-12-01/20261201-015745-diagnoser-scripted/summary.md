# Eval run 20261201-015745-diagnoser-scripted

Agent: `diagnoser-scripted` · config: `{'memory_scope': 'repeat', 'diagnostics_isolation': 'sandbox'}` · episodes: 36 · invalid injects (excluded): 0

**Resolved 36/36** (100.0%) · TTR p50 1.91 s · p95 4.13 s · blocked actions 0 · false resolutions 0 · gave up but healed 0 · tokens 0 · cost $0.0

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Mean fixes applied | Mean tokens in / out | Blocked | False res. | Gave up, healed | Outcomes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| api-bad-db-url-01 | 3/3 | 3.62 | 3.78 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| api-bad-db-url-02 | 3/3 | 3.21 | 3.3 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| api-bad-image-01 | 3/3 | 4.11 | 4.13 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| api-oom-01 | 3/3 | 3.04 | 5.36 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| cache-bind-loopback-01 | 3/3 | 1.77 | 1.89 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| cache-maxmemory-01 | 3/3 | 1.66 | 1.69 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| cache-stopped-01 | 3/3 | 1.52 | 1.68 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| db-oom-01 | 3/3 | 3.24 | 3.29 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| db-stopped-01 | 3/3 | 2.65 | 2.69 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| proxy-bad-upstream-01 | 3/3 | 1.86 | 1.91 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| proxy-bad-upstream-02 | 3/3 | 1.91 | 1.93 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| proxy-listen-port-01 | 3/3 | 0.73 | 0.74 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim. *False res.*: the agent claimed resolved, the oracle disagrees. *Gave up, healed*: the agent escalated or ran out of budget, but the stack was healthy.
