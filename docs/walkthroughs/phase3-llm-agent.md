# Walkthrough: the LLM agent in the harness (`--agent diagnoser`)

Branch `feat/harness-llm` (contains Sai's #18 → #19 → #20 merged onto `main`; the PR diff shrinks to
this work once those merge). Files: `evals/harness.py` (`build_diagnoser_agent`, `--price-in/--price-out`),
`evals/diagnoser_agent.py` (token split, cost), `tests/test_diagnoser_agent.py`.

## 1. What changed

`diagnoser-scripted` already ran Sai's whole service in-process. `--agent diagnoser` is the same pipeline
with the reasoner swapped for **Sai's `LLMReasoner` over the OpenAI-compatible adapter**, built the way
`python -m diagnoser` builds it (`LLM_MODEL`, `LLM_BASE_URL`, `OPENAI_API_KEY` from `.env`).

| | `diagnoser-scripted` | `diagnoser` |
|---|---|---|
| reasoner | reads the fault's answer | LLM, sees **only the alert** + what its diagnostics return |
| policy text in the prompt | — | from the executor's real Agent Card |
| tokens / cost | total only, cost 0 | `tokens_in` / `tokens_out` (Budget 0.4) × `--price-in/--price-out` |
| run id | `…-diagnoser-scripted` | `…-diagnoser-<model>`, e.g. `diagnoser-gemma4-16k` |

Every LLM run records `llm_model`, `llm_base_url` and the prices in its config, so a number in
`summary.md` always says which model and price it came from (AGENTS.md rule 10).

**The fault never reaches the LLM.** The harness gives every agent's reasoner factory the fault (the
scripted baseline needs it); the LLM factory drops it. A test checks that no prompt contains the fault id
or the scripted reasoner's wording, while the executor's real policy text does appear.

## 2. Set up the local model (once, ~5 min)

Agreed with Sai on #20: a model **alias** with a 16K context window, because Ollama's default 4K window
cut every answer off in Sai's live runs.

```bash
cat > /tmp/Modelfile.gemma4-16k <<'EOF'
FROM gemma4:e4b
PARAMETER num_ctx 16384
EOF
ollama create gemma4-16k -f /tmp/Modelfile.gemma4-16k
```

**Does it fit your 8 GB GPU?** Load it once and look at where it runs:

```bash
time ollama run gemma4-16k "Reply with the single word ok." --verbose 2>&1 | tail -6
ollama ps        # PROCESSOR column: "100% GPU" is what we want; "CPU/GPU" split = slower
```

Paste back the `ollama ps` line and the `eval rate`. If it says a CPU/GPU split, it still works, just slower.

## 3. Configure (`.env`)

```bash
cat >> .env <<'EOF'
LLM_MODEL=gemma4-16k
LLM_BASE_URL=http://127.0.0.1:11434/v1
# local calls take ~30-90 s at first and 1-4 min as the prompt grows (Sai's Mac, 2026-11-30)
LLM_TIMEOUT_S=240
# Below --timeout-s by more than one LLM call: then the agent stops itself (budget_exceeded,
# with its own numbers) before the harness has to kill it.
MAX_WALL_CLOCK_S=1500
EOF
```

No `OPENAI_API_KEY` is needed: with `LLM_BASE_URL` set, a placeholder is sent.

## 4. Run one fault first (~10-30 min)

```bash
export EXECUTOR_DEV_TOKEN=$(uv run python -c "import secrets;print(secrets.token_hex(24))")
export EXECUTOR_URL=http://127.0.0.1:8080
# The sandboxed setup every reported eval number should use (socket-proxy.md §4); the harness
# records the executor's isolation mode with every episode and warns when it isn't "sandbox".
mkdir -p /tmp/ir-proxy && uv run python -m executor.socket_proxy --listen /tmp/ir-proxy/docker.sock &
SANDBOX_UID=$(id -u) SANDBOX_GID=$(id -g) docker compose -f deploy/sandbox/docker-compose.yml up -d --build
export DIAGNOSE_SANDBOX=ir-sandbox
uv run python -m executor --port 8080 & sleep 2
uv run python -m evals.harness --agent diagnoser --faults db-stopped-01 --runs 1 --timeout-s 1800 2>&1 | grep -v '^{'
kill %1; wait %1 2>/dev/null
```

`--timeout-s` overrides the faults' 300 s, which is too short for a local model. Keep it above
`MAX_WALL_CLOCK_S` + `LLM_TIMEOUT_S` (1500 + 240 < 1800): with both at 1800, the harness killed every
slow incident first (Sai's run 2026-11-30, proxy-bad-upstream-01/-02: `timeout`), and the agent
never got to end with its own `budget_exceeded`. A timed-out episode still records what the agent
had spent up to its last finished step (`DiagnoserAgent.partial_report`). Prices stay 0 for a
local model. For a hosted model, pass its list price, e.g. `--price-in 0.75 --price-out 4.5`.

## 5. What to expect (honestly)

Sai's three live runs with `gemma4:e4b` fixed **0 of 3** incidents. Every guard held, but the model
picked wrong components, and most calls were cut off by the 4K window. The 16K alias fixes the cut-offs,
and in Sai's replay of one prompt it gave the right answer. Sai's next PR (`fix/live-run-findings`: no
`confirmed` without a non-curl diagnostic, prompts v2) isn't in yet. So a weak result here is a
**measurement**, not a harness bug: that's what the eval is for. What to paste back: the result line,
plus the summary table (`cat evals/results/<date>/<run>/summary.md | tail -12`).

## 6. What's verified and what isn't

Verified (cloud session): 5 new tests through both real stacks with a scripted `FakeChatModel`:
- an LLM episode resolves, with the split `(400, 80)` and cost = tokens × price
- no prompt contains the fault
- `build_agent("diagnoser")` refuses without `LLM_MODEL` and names the run after the model
- the token-split fallback
- model-name slugs

Full suite **555 passed**. Three mutations fail tests: the fault given to the LLM agent, the split
ignored, the prices swapped.

**Not verified:** any real model call, Ollama on WSL, the 8 GB fit, and per-call times on your GPU.

## 7. Study

- Ollama Modelfile `PARAMETER num_ctx`: https://github.com/ollama/ollama/blob/main/docs/modelfile.md
- Ollama's OpenAI-compatible API: https://github.com/ollama/ollama/blob/main/docs/openai.md
- Structured outputs (what the adapter asks for first): https://platform.openai.com/docs/guides/structured-outputs
