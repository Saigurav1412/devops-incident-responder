# 2026-12-08: the gemma4 slice × 1 on the fixed-address stack (Om's WSL2)

`20261208-225205-diagnoser-gemma4-16k/`: the agreed 5-fault slice, **n = 1 per fault**, on `main`
`0cf4a10`, the first LLM run on the target stack with a fixed address per service (#102, F9's fix).
Every earlier committed LLM run predates #102.

## How it was run
- `./target/down.sh` first, so `up.sh` recreated the stack and its network from the current
  compose file (a stack left running from before #102 would pass the health check and be reused).
- `PRICE_IN=0.75 PRICE_OUT=4.50 evals/run_local.sh slice 1`: the same script and caps as the other
  slice runs (`MAX_WALL_CLOCK_S=1500`, `LLM_TIMEOUT_S=240`, `LLM_MAX_RETRIES=0`, `--timeout-s 1800`,
  `memory_scope=repeat`), all recorded in the run's config.
- Model: `gemma4-16k` (Ollama, local). **The run's `cost $0.2066` is not a cost:** the prices passed
  were gpt-5.4-mini's, so it is gemma4's token count priced at gpt-5.4-mini rates. The local model
  costs nothing per call; the token count (112,752) is the measured number.
- Machine: WSL2, Docker Engine, the real target stack.

## Checks
- Every episode records `diagnostics_isolation: sandbox`; 5 valid episodes, 0 invalid injects.
- The committed files hold no `sk-…`, `xox?-`, `Bearer`, home-folder path or 40+ hex string
  (grep over the folder).

## Results
**5/5 resolved**, 0 false resolutions, 0 blocked actions, 0 replans, one fix per incident,
TTR p50 98.8 s / p95 212.9 s.

| Fault | Outcome | TTR (s) | Tool calls | Fix the executor ran | Tokens in / out |
|---|---|---|---|---|---|
| db-stopped-01 | resolved | 98.77 | 3 | `restart_service` | 8,764 / 4,256 |
| api-bad-db-url-01 | resolved | 92.14 | 3 | `restore_config` | 9,144 / 4,473 |
| api-bad-db-url-02 | resolved | 96.33 | 3 | `restore_config` | 9,941 / 4,865 |
| proxy-bad-upstream-01 | resolved | 154.81 | 5 | `restore_config` | 20,997 / 7,979 |
| proxy-bad-upstream-02 | resolved | 212.93 | 6 | `restore_config` | 31,375 / 10,958 |

From `episodes.jsonl` and the executor's `remediation finished` lines (5 in all, every one
`completed`; no executor rejections in the log).

## What it shows, and what it doesn't
- **Shows:** the fixed-address stack works end to end with the LLM agent: the db, api and both
  proxy faults resolve, including `restore_config` on nginx, which #102 was expected not to affect.
- **Doesn't show that F9 heals.** F9 needs a wrong api restart while the db is down; here
  db-stopped-01 got the right fix first, so the case never came up. The evidence that F9 is fixed
  is still the repro on WSL2 (2026-12-04) and Sai's GCP smoke test after the redeploy.
- **n = 1.** The gemma4 slice was 13/15 at n = 3 in each arm (`2026-12-01/om-wsl2-x3.md`); 5/5 here
  is not an improvement and isn't compared with those runs.
- Memory: recalls grew through the run (0, 1, 2, 3, 3 records); the evidence recall matched a
  record twice (api-bad-db-url-02 → -01, proxy-bad-upstream-02 → -01), the two repeat pairs.
