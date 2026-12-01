# 2026-12-01: the gemma4-16k slice, sandboxed (Sai's Mac)

`20261201-032137-diagnoser-gemma4-16k/`: the agreed slice (DECISIONS 2026-11-30 eval model),
run with `evals/run_local.sh slice 1` from #34's branch (`93e8099`, before it merged) on macOS +
Docker Desktop. Settings that aren't in the run's recorded config:
- `LLM_TIMEOUT_S=240` and `LLM_MAX_RETRIES=0` (exported; my #34 review asks the script to pin them);
- `MAX_WALL_CLOCK_S=1500` (set by the script) and `--timeout-s 1800`;
- the executor on port 18082 with a fresh signing key and dev token (not written anywhere).

Every episode records `diagnostics_isolation: sandbox`. The run's signing key appears 0 times in the
executor's log (checked against the key itself); the harness output has no 64-hex string other than
Docker image digests. The files committed here hold no
token- or key-shaped string (40+ hex, `<10 digits>.<hex>`, `Bearer`, `xox`) and no local path.
`target/oracle.sh` ok after the run.

| Fault | Outcome | TTR (s) | Tool calls | Replans | Fixes |
|---|---|---|---|---|---|
| db-stopped-01 | resolved | 450 | 4 | 0 | 1 |
| api-bad-db-url-01 | resolved | 502 | 4 | 0 | 1 |
| api-bad-db-url-02 | resolved | 298 | 3 | 0 | 1 |
| proxy-bad-upstream-01 | budget_exceeded (wall clock) | — | 8 | 1 | 1 (restart proxy, refuted) |
| proxy-bad-upstream-02 | budget_exceeded (wall clock) | — | 7 | 1 | 0 |

n = 1 per fault; one machine, one local model. Not comparable across machines.

**Memory** (`agent.jsonl`, `memory recalled` / `memory recalled with evidence`):
- api-bad-db-url-01's second recall returned db-stopped-01 ("restart db", wrong there); the agent
  didn't follow it. Cause and fix: DECISIONS 2026-12-01 (`unhealthy` is timing, not the fault).
- api-bad-db-url-02 never ran `docker ps -a`, so there was no second recall; its first
  (alert-only) recall returned db-stopped-01, api-bad-db-url-01 and nothing else, and it applied
  -01's fix first time. That's consistent with memory helping, but n = 1 and the first recall
  also listed the look-alike, so it isn't proof.
- proxy-bad-upstream-02 had nothing to recall: -01 wasn't resolved, so nothing was stored.

The faults ran in the order given to `--faults` (db-stopped-01 first), not alphabetically.
