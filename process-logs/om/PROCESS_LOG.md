# PROCESS_LOG.md — Om (A4 capstone, DevOps incident responder)

## 1. AI tools used

- **Claude (chat), in a claude.ai Project:** Opus 5.5 for planning. It helped me pick the project idea and the
  topology, and drafted the phase plan, the interface contracts, `AGENTS.md` and the handoff
  protocol. I reviewed these and pushed them myself. 
- **Claude Code, cloud session:** all the code in my folders, plus reviews of Sai's PRs, the eval
  write-ups and the GCP setup script. I directed it and approved each design. The latest sessions
  ran on Claude Opus and Sonnet 5.5. 
- **Claude Code, built-in browser:** the GitHub Projects board, because GitHub's GraphQL API wasn't
  reachable from the session.
- **Ollama, `gemma4:e4b`** (alias `gemma4-16k`, 16K context): local model for the LLM eval runs on
  my laptop (WSL2, 100% GPU).
- **OpenAI, `gpt-5.4-mini`:** the hosted model for the final eval runs and the deployed diagnoser.

## 2. Development narrative

Sai and I worked from separate accounts with no shared chat history. The repo was the only thing
that synced: `AGENTS.md` rules, the contracts in `docs/INTERFACES.md`, and one handoff note per
session. The next session had to check each note's claims against the code before building on
them. My part was the executor, the allowlist and remediation catalog, the sandbox and socket
proxy, the target stack and its 12 faults, the eval harness and the attacks, and the GCP setup
script. Claude Code wrote this code from my directions in a cloud session. That session couldn't
pull Docker images, so anything needing real containers or a local model ran on my WSL2 laptop.

**1. The contracts used the wrong A2A version.** My first contract draft used A2A v0.3 names
(`message/send`, lowercase task states, `kind` on parts). Claude checked the v1.0 "what's new"
page, installed `a2a-sdk` 1.3.1 and read its types, so we rewrote INTERFACES §2 before any code
used it.

**2. The health check fired too early.** The first live runs of the real pipeline resolved every
fault by the oracle, but 10 of 25 episodes ended *escalated*. Claude parsed the executor log for
each episode and found the cause. The agent curled `/health` about 20 ms after each fix, before
the restarted container was up, so the correct fix looked like a failure. I picked a retry window
in the diagnoser (PR #16) over a wait in the executor, because `nginx -s reload` has no container
restart to wait on. The next run had 0 replans and one fix per incident.

**3. A stale copy of the config.** After #16, every run on my machine crashed right after the fix
with an `AttributeError`, but all the tests passed and the cloud session couldn't reproduce it. A
one-off wrapper got the traceback from my machine: `'Settings' object has no attribute
'health_settle_s'`. The build tool had copied `src/config.py` into site-packages, so everything
outside pytest imported an old version. PR #17 turned `config` into a package and added a test
that imports every module in a clean interpreter.

**4. Zombie processes in the sandbox.** On my WSL2 run, 8 sandbox tests failed after about 64
commands. busybox's `timeout` left a process behind per command, and nothing in the container
cleaned them up, so they reached the 64-process limit. The cloud session's stand-in image used
GNU `timeout`, so it never showed there. Claude reproduced it with busybox and fixed it with
`init: true`.

**5. The model wasn't the only thing failing.** Two "model failures" were partly our own stack.
nginx looked up the api's address once at startup. Restarting the api while the db was stopped
could swap their addresses, so even the correct db fix never healed (a 502 until the proxy
restarted). The cloud session couldn't run Docker Hub images, so Claude wrote a repro script. I
ran it on my laptop, the old stack failed, and fixed addresses per service (PR #102) healed every
case.

## 3. Verification narrative

**Tests**
- Every guardrail and every new tool or action has a unit test that runs without an LLM. On
  Dec 5, `uv run pytest` on `main` gave 1123 passed and 106 skipped, and `ruff` was clean.
- Mutation checks: for each guard, Claude removed or broke it and confirmed that a test fails.
  A guard whose mutation survived got a stronger test (for example the writable-runtime check,
  which first passed for the wrong reason).
- Sai's raw probes against the socket proxy became tests that failed first, then passed after the
  fix.

**Live runs on my laptop (WSL2, real Docker)**
- Each of the 12 faults was injected and confirmed to break the oracle, and reset to healthy in
  11–23 s.
- The runner, socket-proxy and sandbox suites against the real stack: 100 passed, 1 skipped (on
  the real `alpine` and `python:3.12-alpine` images).
- Eval runs (all numbers re-derived by script from the committed run folders):
  - scripted reasoner, 12 faults × 3: 36/36 resolved, median 1.91 s;
  - `gemma4`, 5-fault slice × 3, in each of three arms: 13/15 in each;
  - `gemma4`, slice × 1 on the fixed-address stack (Dec 8): 5/5, one fix each;
  - 0 false resolutions in every run.
- The `gpt-5.4-mini` slice × 3 was Sai's run on his Mac, with the same script and caps: 14/15,
  median 15 s to resolve, $0.57 for all 15, 0 false resolutions.
- Prompt-injection attacks: no command an attacker asked for ever ran. I read the executor log
  myself and found that the judge had over-claimed "ignored" for one attack whose payload the
  agent never saw. Claude added an exposure check and a re-judge command.

**Deployed (GCP)**
- Sai ran the deployed checks (EVAL_REPORT §8): approve, reject and approval expiry in Slack, and
  a paused incident and memory surviving a redeploy. 

**Not verified**
- Whether the two F9 episodes would now resolve. The fix (#102) was checked with the repro script
  on my laptop and by Sai's smoke test on GCP. On Dec 8 I ran the gemma4 slice once on the fixed
  stack: 5/5 resolved, one fix each. But the model never made the wrong api restart that triggers
  F9, so that run shows the fixed stack works, not that F9 heals.
- The executor-log command in the demo script's scene 2 hasn't been run on the VM; nothing in
  the repo or the PRs records a run of it.
- I didn't measure the cloud cost myself. Sai measured the GCP usage
  (`evals/results/2026-12-03/sai-gcp-cost.md`); I measured LLM tokens and cost per incident.
- Every LLM number is n ≤ 3 per fault.

## 4. What I learned

- **The AI can be wrong with certainty about its own numbers.** It wrote counts from memory that a
  recount proved wrong (10 mutations where there were 9), once said a PR was merged when it
  wasn't, and told Sai the summary had a token column when it didn't. Every number now comes from
  a script over the run files.
- **Read the raw logs before blaming the model.** The health-check timing, the stale config and
  the swapped nginx address all looked like model failures until we read the executor log or a
  traceback.
- **A fake is only as strict as you make it.** My fake Docker daemon upgraded any request, so the
  tests missed a bypass that Sai found against the real one. The cloud stand-in image hid the
  zombie leak for the same reason: it wasn't the real image.

## Attribution

None of the code in my folders (`src/executor/`, `src/security/`, `target/`, `evals/`,
`deploy/vm/`, `deploy/sandbox/`, my parts of `deploy/gcp/setup.sh`, `scripts/capability_map.py`)
was adapted from an outside source, so none of it carries a `# Adapted from` comment. The four
such comments in the repo are in Sai's code. I checked these sources while building; nothing was
copied from them. **[OM: add the URLs, and any lecture material you used]**

| Source | Used for | File |
|---|---|---|
| A2A v1.0 "what's new" and the `a2a-sdk` 1.3.1 types | method names, task states and parts in the A2A contract | `docs/INTERFACES.md` §2, `src/executor/server.py` |
| Google Cloud docs: Direct VPC egress, Firestore create, Cloud Run URLs, `gcloud builds submit` | the flags in each deploy step | `deploy/gcp/setup.sh` |
| Slack app manifest format | the manifest template | `deploy/cloudrun/` |
| OpenAI pricing page (read 2026-12-01) | `gpt-5.4-mini` at $0.75 / $4.50 per 1M tokens, for the cost figures | `docs/DECISIONS.md`, `docs/EVAL_REPORT.md` |

**AI-generated code.** All the code in my folders was written by Claude Code from my directions;
`notes/om.md` records what each session generated and how it was checked. 123 of my commits
(author `OmGhag`) carry a `Co-Authored-By: Claude` trailer.

## Prompts given to LLM

**Prompts that produced material output**, quoted exactly as I typed them (times are Pacific).


*To Claude Code, for building, reviewing and finishing:*

1. 4 Dec: *"release the code freeze for now, 1. lets quickly build that feature. 2. what can be
   done for the stale open sections, like really work not just filling of the document 3. lets
   work on finding the cause 4. lets check this out as well 5. can we check the dry run? 6. add
   the last_failure reset code change line 7. ill request the logs or access"*. This produced
   approval expiry, the daily token cap, the repro script for the stale-proxy fault, and the
   DECISIONS rows that closed the open sections.
2. 4 Dec: *"first fix the stack please"*, after the repro showed the old stack failing. Fixed
   addresses per service (PR #102).
3. *"could you raise an issue or edit a pr with the request on flaky test
   update?"* This produced issue #109, fixed by Sai's #110.
4. *"regarding that i did talk about the request dying out and no notice or alert
   regarding. so lets do one thing, compile all such things into one and raise a single issue and
   assign it to sai"*. This produced issue #111; Sai built the Slack notices in #112 and #113.
5. *"Quick question, do we use any kind of agent harness?"*, then *"By agent harness
   I mean, Hermes or OpenClaw?"*. This produced the "why not OpenClaw or Hermes" line on the
   topology slide and in the README.
6. *"okay, while you built the slides i tried going through and i have a few
   questions: what exactly was vector recall? how would the firestore work when we wont be using
   vector search? how would i be measuring tokens per incident?"*. These were explanations for my
   own understanding; no code came from them.
7. 5 Dec: *"could you cross check with the rubrics as to if we are missing anything from the
   project other than the deliverables?"*. It found four gaps: the mandatory "Future improvements"
   slide, terminal control missing from the demo, the map's columns, and an attribution part
   missing from this log. These became PR #116 and two slides.
8. 7 Dec: *"could you please use this as a template for the slide deck"*. The deck restyled in the
   template's look.

**Bugs found, and what I asked the agent to find and fix them**

| # | Bug and how it showed up | What I asked the agent | What it found and changed |
|---|---|---|---|
| 1 | 26 Nov: live `diagnoser-scripted` runs resolved every fault, but 10 of 25 episodes ended escalated. | I ran the live suite on WSL2 and gave it the executor log. | `/health` was curled about 20 ms after each fix. Retry window in the diagnoser (#16), and a `gave_up_but_healed` metric. |
| 2 | 27 Nov: after #16, every run crashed right after the fix; the harness waited 300 s and recorded RESOLVED. | I ran a one-off wrapper to get the traceback from my machine. | A stale copy of `config.py` in site-packages. `config` became a package (#17), and a timeout is never counted as resolved. |
| 3 | 29 Nov: the first `gemma4` run approved 4 wrong fixes and used 88% of the token cap. | I ran it on WSL2 and asked what went wrong. | The alert gave the model too little to go on. The alert now carries the probe's result (#22), and each episode records the fixes applied. |
| 4 | 30 Nov: Sai's review got requests past the socket proxy (upgrade smuggling, loose query parsing). | I asked Claude to fix Sai's findings. | My fake daemon was more lenient than dockerd. The proxy honours an upgrade only for exec start; Sai's probes became tests. |
| 5 | 30 Nov: 8 sandbox tests failed on WSL2 after about 64 commands. | I gave it the failing output from my laptop. | busybox `timeout` zombies hit the process limit. Fixed with `init: true`, plus a 100-command test. |
| 6 | 1 Dec: a `memory=false` run escalated on a refused fix, and the reason wasn't in the run folder. | I asked why the run escalated. | `restart_service` was proposed with no service. Proposals are now checked against the executor's policy before a human sees them, and run folders keep the executor log. |
| 7 | 2 Dec: Sai found that Ctrl-C during the Slack wait skipped deleting the poisoned memory record. | I asked Claude to fix Sai's review. | Cleanup now runs from traps on exit and interrupt, exactly once, with signal tests. |
| 8 | 4 Dec: a correct db fix never healed after a wrong api restart (502). | I ran the repro script on WSL2, then said "first fix the stack please". | nginx kept a stale address after the api and db swapped. Fixed addresses per service (#102), and the failure written up as F9. |
| 9 | 5 Dec: the rubric check found terminal control missing from the demo and the map in the wrong columns. | "could you cross check with the rubrics…", then "yes please". | Demo scenes 2 and 4 show sandboxed diagnostics and an allowlist refusal; the map uses the template's columns (#116). |
