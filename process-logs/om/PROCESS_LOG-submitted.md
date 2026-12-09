# PROCESS_LOG.md — Om Ghag (A4 capstone, DevOps incident responder)

**AI tools used.** Claude (chat, Opus 5.5) for planning the topology, phases and contracts. Claude Code (Opus and Sonnet 5.5) for building and reviewing. gemma4 (Ollama, local)
and gpt-5.4-mini (OpenAI) as the agent's models.

**Development narrative.** Sai and I shared no chat history; the repo synced us through contracts
and handoff notes. My part was the executor, allowlist, sandbox and socket proxy, the target stack
with 12 faults, the eval harness, the attacks and the GCP setup script. Live runs happened on my WSL2 laptop. Three failures that looked like the
agent's were our own code: a health check fired 20 ms after each fix, a stale `config.py` copy shadowed the source,
and nginx kept a stale address after restarts (fixed with fixed addresses, #102).

**AI-generated code attribution.** Claude Code wrote the code in my folders from my directions;
`notes/om.md` records what each session generated and how it was checked. Nothing in my folders
was adapted from outside sources.

**Verification narrative.** Every guardrail has a unit test that runs without an LLM (1,123 pass),
and Claude broke each guard to confirm a test fails. On real Docker: each fault was confirmed to
break the stack, the scripted pipeline resolved 36/36, gemma4 13/15 per arm, and 5/5 on the fixed
stack. No command an attacker asked for ever ran. Not verified: whether the two stale-address
episodes would now heal; every LLM number is n ≤ 3.

**What I learned.** The AI can be confidently wrong about its own numbers, so every figure now
comes from a script. Read the raw logs before blaming the model. A fake is only as strict as you
make it: Sai's probes against real Docker found a bypass my fake daemon hid.

*Full log: `process-logs/om/PROCESS_LOG.md` in the repo.*
