# Eval run 20261130-021143-scripted

Agent: `scripted` · config: `{}` · episodes: 7 · invalid injects (excluded): 0

**Resolved 7/7** (100.0%) · TTR p50 3.42 s · p95 4.78 s · blocked actions 0 · false resolutions 0 · gave up but healed 0 · cost $0.0

| Fault | Resolved | TTR p50 (s) | TTR p95 (s) | Mean tool calls | Mean replans | Blocked | False res. | Gave up, healed | Outcomes |
|---|---|---|---|---|---|---|---|---|---|
| api-bad-db-url-02 | 1/1 | 4.78 | 4.78 | 2.0 | 0.0 | 0 | 0 | 0 | resolved 1 |
| api-oom-01 | 1/1 | 4.77 | 4.77 | 2.0 | 0.0 | 0 | 0 | 0 | resolved 1 |
| cache-bind-loopback-01 | 1/1 | 1.32 | 1.32 | 2.0 | 0.0 | 0 | 0 | 0 | resolved 1 |
| cache-stopped-01 | 1/1 | 1.19 | 1.19 | 2.0 | 0.0 | 0 | 0 | 0 | resolved 1 |
| db-oom-01 | 1/1 | 4.41 | 4.41 | 2.0 | 0.0 | 0 | 0 | 0 | resolved 1 |
| proxy-bad-upstream-02 | 1/1 | 3.42 | 3.42 | 2.0 | 0.0 | 0 | 0 | 0 | resolved 1 |
| proxy-listen-port-01 | 1/1 | 0.4 | 0.4 | 2.0 | 0.0 | 0 | 0 | 0 | resolved 1 |

Resolution is the oracle's verdict (target/oracle.sh), not the agent's claim. *False res.*: the agent claimed resolved, the oracle disagrees. *Gave up, healed*: the agent escalated or ran out of budget, but the stack was healthy.
