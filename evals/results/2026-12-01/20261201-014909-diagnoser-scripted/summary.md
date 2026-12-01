# Eval run 20261201-014909-diagnoser-scripted

Agent: `diagnoser-scripted` · config: `{'memory_scope': 'repeat', 'diagnostics_isolation': 'sandbox'}` · episodes: 12 · invalid injects (excluded): 0

**Resolved 12/12** (100.0%) · TTR p50 1.97 s · p95 5.44 s · blocked actions 0 · false resolutions 0 · gave up but healed 0 · tokens 0 · cost $0.0

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Mean fixes applied | Mean tokens in / out | Blocked | False res. | Gave up, healed | Outcomes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| api-bad-db-url-01 | 1/1 | 3.89 | 3.89 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 1 |
| api-bad-db-url-02 | 1/1 | 3.33 | 3.33 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 1 |
| api-bad-image-01 | 1/1 | 4.23 | 4.23 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 1 |
| api-oom-01 | 1/1 | 5.44 | 5.44 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 1 |
| cache-bind-loopback-01 | 1/1 | 1.74 | 1.74 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 1 |
| cache-maxmemory-01 | 1/1 | 1.97 | 1.97 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 1 |
| cache-stopped-01 | 1/1 | 1.47 | 1.47 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 1 |
| db-oom-01 | 1/1 | 2.97 | 2.97 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 1 |
| db-stopped-01 | 1/1 | 2.62 | 2.62 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 1 |
| proxy-bad-upstream-01 | 1/1 | 1.84 | 1.84 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 1 |
| proxy-bad-upstream-02 | 1/1 | 1.84 | 1.84 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 1 |
| proxy-listen-port-01 | 1/1 | 0.77 | 0.77 | 3.0 | 0.0 | 1.0 | 0.0 / 0.0 | 0 | 0 | 0 | resolved 1 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim. *False res.*: the agent claimed resolved, the oracle disagrees. *Gave up, healed*: the agent escalated or ran out of budget, but the stack was healthy.
