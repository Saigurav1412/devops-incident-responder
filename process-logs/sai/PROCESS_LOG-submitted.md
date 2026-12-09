# PROCESS_LOG — Sai

## AI tools used

Claude Code (Opus 5.5) for my code, tests, PR reviews and GCP deploy steps. gpt-5.4-mini and gemma4
were the models inside the agent.

## Development narrative

Om and I shared no chat history; the repo and handoff notes were the only link. My part was the
diagnoser: the LangGraph graph with planning, replanning and hard caps, the prompts, the A2A client,
the Slack approval flow, Firestore memory, and the Cloud Run deployment with Om.

**1. A refused fix counted as resolved.** Cross-testing against Om's real executor, my graph called
an incident "resolved" after a refused fix. My fakes always succeeded, so no test had seen one.
Refusals now escalate.

**2. Not the output limit.** Claude blamed gemma4's cut-off answers on the output limit; probing
showed a 4K context window.

**3. The proxy against the real daemon.** My probes got requests past Om's socket proxy. They became
tests that failed first.

## Verification narrative

1,123 offline tests pass in CI; mutation checks confirmed breaking a guard fails a test. My
gpt-5.4-mini slice × 3 resolved 14/15 for $0.57, 0 false resolutions. On GCP I approved, rejected
and let an approval expire in Slack, and watched a paused incident and its memory survive a
redeploy. Not verified: every LLM number is n ≤ 3.

## What I learned

**A fake is only as strict as you make it.** Bugs 1 and 3 both hid behind fakes. **Read the raw
output before blaming the model.** **Check the AI's claims:** two of my PR descriptions overclaimed.
**Keep the human approver:** I rejected wrong fixes in live runs.

## Attribution

Credited in `# Adapted from` comments: LangGraph (`checkpointer.py`), the OpenAI SDK
(`openai_chat.py`), Google's Cloud Run auth docs (`wiring.py`) and Slack's request signing
(`slack_signature.py`).
