# Eval run 20261201-091703-diagnoser-scripted

Agent: `diagnoser-scripted` · config: `{'max_hypotheses': 1, 'memory_scope': 'repeat', 'diagnostics_isolation': 'sandbox'}` · episodes: 36 · invalid injects (excluded): 0

**Resolved 36/36** (100.0%) · TTR p50 1.96 s · p95 4.24 s · blocked actions 0 · false resolutions 0 · gave up but healed 0 · tokens 0 · cost $0.0

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Mean fixes applied | Mean tokens in / out | Blocked | False res. | Gave up, healed | Outcomes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| api-bad-db-url-01 | 3/3 | 3.71 | 3.78 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| api-bad-db-url-02 | 3/3 | 3.2 | 3.22 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| api-bad-image-01 | 3/3 | 4.23 | 4.24 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| api-oom-01 | 3/3 | 3.23 | 5.43 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| cache-bind-loopback-01 | 3/3 | 1.63 | 1.65 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| cache-maxmemory-01 | 3/3 | 1.6 | 1.63 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| cache-stopped-01 | 3/3 | 1.49 | 1.55 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| db-oom-01 | 3/3 | 2.89 | 3.3 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| db-stopped-01 | 3/3 | 2.72 | 2.81 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| proxy-bad-upstream-01 | 3/3 | 1.93 | 1.96 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| proxy-bad-upstream-02 | 3/3 | 1.9 | 1.92 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |
| proxy-listen-port-01 | 3/3 | 0.77 | 0.77 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 3 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim. *False res.*: the agent claimed resolved, the oracle disagrees. *Gave up, healed*: the agent escalated or ran out of budget, but the stack was healthy.
