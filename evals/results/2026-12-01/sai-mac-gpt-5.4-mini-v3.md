# 2026-12-01: gpt-5.4-mini slice after the repeat guard + prompts v3 (Sai's Mac)

`20261201-163753-diagnoser-gpt-5.4-mini/`: the same 5-fault slice, machine, settings and steps as
`20261201-073134` (`sai-mac-gpt-5.4-mini.md`), on this branch's commit `979d21e`. That commit adds:
- `diagnoser/repeats.py`: a diagnostic that already ran since the last fix gets a repair turn and is
  never sent again;
- prompts v3 (a stopped dependency container before the client's config).

The run's config doesn't record the code or prompt version, so this file does: commit `979d21e`, prompts v3.

## Checks
- **Settings:** the same as the before run. Caps `MAX_WALL_CLOCK_S=1500`, `LLM_TIMEOUT_S=90`,
  `LLM_MAX_RETRIES=2`, `--timeout-s 1800`; prices $0.75 / $4.50 per 1M (from the #40 row).
- **Isolation:** every episode records `diagnostics_isolation: sandbox`.
- **Secrets:** the OpenAI key, the run's approval key and dev token are each in 0 files across the
  run's logs and this folder (`grep -F` against the values). The committed files hold no
  token-shaped string and no local path.
- `target/oracle.sh` ok after the run.

## Before and after (n = 1 each, same machine and settings)

| Fault | Before (`073134`, v2) | After (`163753`, v3 + repeat guard) |
|---|---|---|
| db-stopped-01 | escalated · 17 calls · 4 wrong fixes · $0.129 | **resolved** 32.5 s · 7 calls · 1 fix (`restart_service db`) · $0.043 |
| api-bad-db-url-01 | resolved 15.0 s · 5 calls · $0.022 | resolved 9.1 s · 3 calls · $0.010 |
| api-bad-db-url-02 | resolved 12.5 s · 4 calls · $0.017 | resolved 16.1 s · 5 calls · $0.023 |
| proxy-bad-upstream-01 | budget_exceeded (`max_iterations`) · 14 calls · $0.128 | **resolved** 101.9 s · 15 calls · 3 replans · 4 fixes · $0.128 |
| proxy-bad-upstream-02 | resolved 42.0 s · 11 calls · $0.104 | resolved 12.9 s · 4 calls · $0.019 |
| **Total** | **3/5** · 458,315 tokens · $0.40 | **5/5** · 247,652 tokens · $0.22 |

0 false resolutions and 0 blocked actions in the after run.

## What happened (from `agent.jsonl`)
- **The repeat guard fired 3 times**, each as a repair turn (`llm answer invalid: that exact
  command already ran since the last fix …`): twice in db-stopped-01, once in proxy-bad-upstream-01.
  - Each time the model then chose a different command.
  - The node-level refusal (`repeated diagnostic skipped`) never had to act.
  - No diagnostic ran twice between fixes in any episode.
- **db-stopped-01:**
  - The first `docker ps -a` showed `db:exited:0`.
  - The agent looked at the api (`inspect`, `cat runtime/api.env`), then at the db (`inspect`,
    `logs`), and proposed `restart_service db`.
  - Before, it fixed the api 4 times.
- **proxy-bad-upstream-01:** resolved, but only after **3 wrong fixes**.
  - The wrong fixes: `restart_service api` twice, then `restart_service proxy`.
  - Then `nginx -T` showed the config, and it proposed `restore_config proxy nginx.conf`.
  - The harness approves everything; with a person approving, each of those wrong restarts would
    have been an approval request. The underlying failure mode (FAILURE_MODES.md F1) is still there.
- **Memory:**
  - api-bad-db-url-02 recalled -01 with matching evidence, then made one correct fix.
  - proxy-bad-upstream-02 recalled -01 with evidence (`containers:all_up http:502`), then went
    straight to `restore_config proxy` in 4 calls (11 before, when -01 hadn't been stored).
  - n = 1, no memory=false run on gpt-5.4-mini, so it's consistent with memory helping, not proof.

## What this does and doesn't show
- **n = 1 per fault.** Two runs of an identical setup have given opposite outcomes before
  (FAILURE_MODES.md, "Run-to-run spread"). So 3/5 → 5/5 shows the change *can* help on these
  faults; it is not a measured rate.
- **Two changes at once** (the guard and the prompts). The log shows the guard's repair turns
  happening; which change turned db-stopped-01 around isn't separable from one run.
- **Not run:** the other 7 faults, and gemma4 with v3.

_(Drafted with Claude, reviewed by me.)_
