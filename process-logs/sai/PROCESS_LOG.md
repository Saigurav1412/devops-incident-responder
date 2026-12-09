# PROCESS_LOG.md — Sai (A4 capstone, DevOps incident responder)

## 1. AI tools used

- **Claude Code (Opus 5.5), in the terminal on my Mac:** the code and tests in my folders, the
  review drafts for Om's PRs (I chose what to post), the eval write-ups, and the GCP deploy and
  smoke steps. It also drove Chrome once, to change the Slack app's Interactivity URL to Cloud Run.
- **Ollama, `gemma4`:** the local model for my first live runs of the agent on my Mac.
- **OpenAI, `gpt-5.4-mini`:** the hosted model for my eval runs and the deployed diagnoser.
- **Slack (a real workspace):** not an AI tool, but where I tested every approval path by hand.

## 2. Development narrative

Om and I worked from separate accounts with no shared chat history. The repo was the only thing
that synced: the `AGENTS.md` rules, the contracts in `docs/INTERFACES.md`, and one handoff note per
session, which the next session had to check against the code. My part was the diagnoser: the
LangGraph graph that plans, replans and stops at hard caps, the LLM reasoner and its prompts, the
A2A client, the Slack approval flow (signed clicks, approval tokens, message updates and notices),
Firestore memory and checkpoints, and the Cloud Run deployment with Om. Claude Code wrote this code
from my directions; I picked each design and checked it before it merged.

**1. A refused fix counted as resolved.** While waiting on Om's executor I built against my own
fakes. When Om's server landed, Claude scratch-merged it with my stack and wrote cross-tests: my
real A2A client and graph against Om's real server, with only process execution faked. With a token
minted over the wrong params, Om's server correctly refused the fix, but my graph still ran the
health check, the fake service answered, and the incident ended "resolved", with a verified memory
record for a fix that never ran. My fakes had never refused anything. I chose to escalate on a
refusal rather than replan, and the cross-test now ends `escalated`.

**2. A stale copy of the config.** Testing my Slack handler, I found that `pyproject.toml` copied
`src/config.py` into site-packages, so anything outside pytest imported an old version. I raised it
with Om and used a reinstall as a workaround; it hit both of us live before Om's #17 fixed it for
good.

**3. Not the output limit.** My first live runs with gemma4 came back with cut-off answers. Claude
blamed the output limit; probing showed Ollama's 4K context window. Later, checking Ollama's own
log ruled out truncation before we blamed the model for a wrong answer.

**4. Memory recalled the wrong fix.** Recall first matched on the alert text alone. On the real
fault captures, that put a wrong fix first in 10 of 12 cases. A second recall, run after the
diagnostics, using what the evidence showed, got it to 0 of 12. My first version listed every
container, which drowned the one that differed.

**5. The proxy against the real daemon.** Reviewing Om's socket proxy, I probed it against the real
Docker daemon on my Mac. An Upgrade-header request got past it. Om's fake daemon was more lenient
than dockerd, so Om's tests couldn't have caught it; my probes became tests that failed first.

**6. A smoke test that had only been dry-run.** On GCP, the smoke script's first real run quit on
its first poll (the string `"open"` is truthy) and reset the stack under a live incident. Dry runs
had never reached that branch.

## 3. Verification narrative

**Tests**
- Every guard has a unit test that runs without network, Slack, GCP or an LLM. The latest CI run
  on `main` passed 1,123 tests (106 skipped).
- Mutation checks: for each guard, Claude broke or removed it and I confirmed a test fails. A
  mutation that survived meant a missing test; this happened several times (the A2A client's
  "exactly one result" check, the refused-fix route).
- An injection test with a forged closing marker. Om's review then found that Unicode line
  separators got through the fence; my test had only used `\n`.

**Live runs on my Mac**
- A whole incident over real HTTP under uvicorn: intake, Slack post, click, resolved.
- `gpt-5.4-mini`, 5-fault slice × 3: 14/15 resolved, median 15 s to resolve, $0.57 for all 15,
  0 false resolutions, judged by an independent health oracle.
- Om's attacks and socket proxy, run live against the real Docker daemon.

**Deployed (GCP)**
- Smoke runs with my own Slack clicks, read back in the Cloud Run logs and Firestore.
- Approve, reject, and approval expiry through all three triggers (status poll, background
  check, late click), each escalating with no fix executed. To test expiry live I shortened the
  limit to 120 s, then removed the override and checked it was gone.
- A paused incident and its memory surviving a redeploy.

**Not verified**
- Every LLM number is n ≤ 3 per fault.
- Prompt quality beyond these runs: the same prompts may fail on faults we didn't inject.

## 4. What I learned

- **Test against the other person's real component.** My fakes hid the refused-fix bug, and Om's
  fake daemon hid the proxy bypass. Both showed up as soon as the real thing was used.
- **Measure before blaming the model.** The cut-off answers were a context window, not the model.
- **Check the AI's claims, and mine.** Two of my PR descriptions overclaimed (a mutation "already
  run", Ollama "accepting" a schema) and were cut back to what the logs showed. A status I wrote
  as "fixed" at n = 1 turned out to happen once in 3 at n = 3; run the cheap n = 3 first.
- **List the open PRs before editing shared docs.** I once recorded approval expiry as "not built"
  while Om's PR was building it.
- **Keep the human approver.** Live runs proposed wrong fixes in a row (an api config, an api
  restart, a db restart); I rejected them. Reject has to be as easy as Approve.

## Attribution

Four files carry `# Adapted from` comments; nothing else was copied from an outside source.

| Source | Used for | File |
|---|---|---|
| LangGraph's in-memory checkpointer | the Firestore checkpointer's shape | `src/memory/checkpointer.py` |
| The OpenAI SDK's strict-schema helper | answer schemas the API accepts | `src/diagnoser/openai_chat.py` |
| Google Cloud docs: Cloud Run service-to-service auth | ID tokens for the executor call | `src/diagnoser/wiring.py` |
| Slack's request-signing guide | verifying signed clicks | `src/approval/slack_signature.py` |

I also read the installed `a2a-sdk` 1.3.1 source for the A2A client, rather than tutorials, which
mostly show v0.3.

**AI-generated code.** All the code in my folders was written by Claude Code from my directions;
`notes/sai.md` records what each session generated, how it was checked, and what went wrong.
