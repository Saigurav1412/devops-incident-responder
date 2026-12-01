# Live LLM runs, 2026-11-30 (Sai's Mac)

gemma4-16k via Ollama (M4, macOS, Docker Desktop), the real target stack, a local `python -m executor`,
the harness's signed Slack approval, oracle as judge. Code: Sai's stack #24 → #26 → #28 on top of
`main` at the time (#24's cause-evidence guard incl. "since the last fix", prompts v2, #28's second
memory recall; branch head `a546d6e`), before this
PR's timeout fix. `LLM_TIMEOUT_S=240`, `MAX_WALL_CLOCK_S=1800`, `--timeout-s 1800`.

| Run | Faults | Result |
|---|---|---|
| `20261130-062750-diagnoser-gemma4-16k` | db-stopped-01 | **1/1**: `docker ps -a`, `pg_isready`, `restart_service db`; 4 tool calls, 0 replans, 13,249 / 4,624 tokens, 300 s |
| `20261130-063607-diagnoser-gemma4-16k` | api-bad-db-url-01/-02, proxy-bad-upstream-01/-02 | **2/4**: api-bad-db-url-01 resolved after a wrong first fix (`restart_service db`) and a replan, 23 min; api-bad-db-url-02 resolved with no wrong fix, 8 min; both proxy faults `timeout` |

The two `timeout` records say 0 tool calls and 0 tokens: that is the bug this PR fixes, not what was
spent (proxy-bad-upstream-01 ran 7 diagnostics per the executor log). Whether api-bad-db-url-02 recalled
-01 is not recorded (no `agent.jsonl` yet), so the faster second incident is not evidence for memory.
