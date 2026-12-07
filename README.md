# devops-incident-responder

An incident-response agent for a Docker service stack (CSCI 599, Fall 2026, A4 capstone; Om and Sai).

When a service in the target stack breaks, a **diagnoser** agent recalls similar past incidents,
plans hypotheses, runs read-only diagnostics, revises its plan when the evidence contradicts it,
and proposes one fix from a fixed catalog. A human approves or rejects the fix in **Slack**. A
separate **executor** agent, reached over **A2A**, is the only component allowed to touch the
system: it runs diagnostics inside a sandbox behind a filtering Docker socket proxy, and runs a fix
only with a valid approval token bound to that exact action and its parameters.

The guardrails are in code, not in prompts: a prompt-injected diagnoser can propose something
wrong, but it can't run a shell string, a command off the allowlist, a fix outside the catalog, or
a fix nobody approved. Every one of those is a test (`uv run pytest`).

## Architecture

```mermaid
flowchart LR
    alert([Alert / monitor]) -->|POST /incidents, bearer token| D
    subgraph CR["Cloud Run (diagnoser-sa)"]
        D["Diagnoser<br/>LangGraph: recall → plan → diagnose → verify<br/>→ replan or propose → approve → fix → health"]
        M[("Firestore<br/>incident memory (verified fixes only)<br/>+ graph checkpoints")]
        D <--> M
    end
    D -->|"approval message"| S[["Slack<br/>Approve / Reject"]]
    S -->|"signed click (v0 signature, approver allowlist)"| D
    D -->|"A2A: diagnose / remediate<br/>Google ID token"| E
    subgraph VM["GCE VM, no external IP (executor-sa)"]
        E["Executor (A2A server)<br/>allowlist · fix catalog · approval-token check"]
        E -->|"docker exec"| SB["ir-sandbox"]
        SB -->|"read-only Docker API"| P["ir-proxy<br/>(filtering socket proxy)"]
        P --> T["Target stack<br/>proxy · api · db · cache"]
        E -->|"catalog fix, after the token"| T
    end
    D -.->|LLM calls| L[("OpenAI gpt-5.4-mini<br/>or local Ollama gemma4")]
```

- **Diagnoser** (`src/diagnoser/`, Sai): read-only. Its tools are the executor's two A2A skills.
- **Executor** (`src/executor/`, `src/security/`, Om): the privilege boundary. It enforces the
  diagnostics allowlist (`src/security/allowlist.yaml`) and the fix catalog
  (`src/executor/remediation.yaml`), and publishes both as prompt-ready text in its Agent Card, so
  the prompt can't promise anything the executor would refuse.
- **Approval** (`src/approval/`, Sai): Slack message and signed interaction webhook; resumes the
  paused graph with the decision.
- **Target** (`target/`, Om): the docker-compose stack that gets broken and repaired, with an
  oracle (`target/oracle.sh`) that decides whether it's healthy. The agent's own claim never counts.
- **Contracts** (`src/contracts/`, both): the shared Pydantic models; `docs/INTERFACES.md` is the spec.

- **Memory** (`src/memory/`, Sai): on GCP, incident memory and the graph's checkpoints are in
  Firestore, so a paused incident and what was learned survive a redeploy (checked on Cloud Run,
  2026-12-02). Locally and in the evals they are in-process. Recall is word overlap plus
  container-state evidence, not vector search (DECISIONS 2026-12-03).

### Why this topology

The assignment's Path 1 is Cloud Run with OpenClaw or Hermes. This project uses Cloud Run plus a
GCE VM with its own LangGraph agent and an A2A executor instead (an alternative topology, §4).
Each choice comes from the problem (`docs/DECISIONS.md`, 2026-11-22 and 2026-12-01):
- **The diagnoser and the executor are split on the privilege boundary.** The diagnoser reads
  untrusted text (logs, configs, memory), so it may be prompt-injected; it can only propose. The
  executor is the only part that can change anything, and it checks every request in code. A2A
  is the wire between them, authenticated with a Google ID token.
- **The executor and the target stack need a Docker daemon, which Cloud Run doesn't have,** so
  they run on a VM. The VM has no external IP (Cloud NAT out, IAP for SSH), so only the diagnoser
  on the private network can reach the executor.
- **The diagnoser is on Cloud Run because Slack must reach it** (the approval webhook) and it
  waits for a human between steps. It runs as one always-on instance, so the in-process approval
  lock and expiry sweep are enough.
- **State that must outlive the process is in Firestore:** incident memory and LangGraph
  checkpoints, so a paused incident and what was learned survive a redeploy (checked live on
  Cloud Run, 2026-12-02). In-process stores are used only locally and in the evals.
- **OpenClaw or Hermes wasn't used** because the agent is a fixed workflow (recall → plan →
  diagnose → verify → propose → approve → fix → check) with guardrails at each step, which a
  LangGraph graph with an interrupt expresses directly.

## Capability-to-Code Map

The five advanced features and where each lives. Generated from the code (`scripts/capability_map.py`);
line numbers are refreshed at code freeze, and a test fails if a symbol below is renamed or removed.

<!-- capability-map:start (generated by scripts/capability_map.py; don't edit by hand) -->
| Category | Claimed Feature / Guardrail / Eval | Source File(s) & Line Numbers | Key Class / Function | Notes / Scope |
|---|---|---|---|---|
| Advanced Feature 1 | Planning + self-correction | [`src/diagnoser/graph.py:90`](src/diagnoser/graph.py#L90) | `build_graph` | the LangGraph graph: recall → plan → diagnose → verify → replan or propose → approve → fix → health |
| Advanced Feature 1 | Planning + self-correction | [`src/diagnoser/nodes.py:383`](src/diagnoser/nodes.py#L383) | `DiagnoserNodes.plan_hypotheses` | asks for up to MAX_HYPOTHESES hypotheses; ids are assigned in code |
| Advanced Feature 1 | Planning + self-correction | [`src/diagnoser/nodes.py:449`](src/diagnoser/nodes.py#L449) | `DiagnoserNodes.verify_hypothesis` | assesses each hypothesis against the evidence |
| Advanced Feature 1 | Planning + self-correction | [`src/diagnoser/nodes.py:212`](src/diagnoser/nodes.py#L212) | `apply_assessment` | code decides which status changes stand (a refuted hypothesis can't be revived) |
| Advanced Feature 1 | Planning + self-correction | [`src/diagnoser/nodes.py:183`](src/diagnoser/nodes.py#L183) | `has_cause_evidence` | no fix without cause evidence since the last fix |
| Advanced Feature 1 | Planning + self-correction | [`src/diagnoser/nodes.py:745`](src/diagnoser/nodes.py#L745) | `DiagnoserNodes.route_after_verify` | evidence contradicts the plan → replan; confirmed → propose; nothing left → escalate |
| Advanced Feature 1 | Planning + self-correction | [`src/diagnoser/budget.py:26`](src/diagnoser/budget.py#L26) | `budget_exceeded_reason` | hard caps: iterations, tool calls, replans, tokens, wall clock |
| Advanced Feature 1 | Planning + self-correction | [`src/diagnoser/reasoner.py:385`](src/diagnoser/reasoner.py#L385) | `LLMReasoner` | prompts in, strict Pydantic answers out; fenced untrusted data; repair turn, then a safe default |
| Advanced Feature 2 | Terminal control (sandboxed) | [`src/security/allowlist.py:284`](src/security/allowlist.py#L284) | `CommandValidator.check` | default-deny argv grammar for read-only diagnostics (allowlist.yaml) |
| Advanced Feature 2 | Terminal control (sandboxed) | [`src/executor/runner.py:230`](src/executor/runner.py#L230) | `CommandRunner.run_argv` | argv only, shell=False, timeout, output cap |
| Advanced Feature 2 | Terminal control (sandboxed) | [`src/executor/runner.py:155`](src/executor/runner.py#L155) | `CommandRunner.sandbox_argv` | runs each diagnostic inside the ir-sandbox container |
| Advanced Feature 2 | Terminal control (sandboxed) | [`src/executor/runner.py:175`](src/executor/runner.py#L175) | `CommandRunner.check_sandbox` | startup check: the executor refuses to start if the sandbox can't reach Docker |
| Advanced Feature 2 | Terminal control (sandboxed) | [`src/executor/socket_proxy.py:173`](src/executor/socket_proxy.py#L173) | `SocketProxy` | filtering Docker socket proxy: checks the API calls a diagnostic turns into; denied ones never reach the daemon |
| Advanced Feature 2 | Terminal control (sandboxed) | [`src/executor/redact.py:58`](src/executor/redact.py#L58) | `redact` | secrets in command output are redacted before the diagnoser sees them |
| Advanced Feature 2 | Terminal control (sandboxed) | [`src/executor/remediation.py:284`](src/executor/remediation.py#L284) | `Remediator.remediate` | fixes from a fixed catalog only; gate order: known → enabled → approval token → params |
| Advanced Feature 3 | Human-in-the-loop (Slack) | [`src/diagnoser/nodes.py:500`](src/diagnoser/nodes.py#L500) | `DiagnoserNodes.request_approval` | LangGraph interrupt: the graph pauses (checkpointed) until a human decides |
| Advanced Feature 3 | Human-in-the-loop (Slack) | [`src/approval/messages.py:47`](src/approval/messages.py#L47) | `approval_message` | the Slack message: action, params, rationale, rollback, Approve / Reject |
| Advanced Feature 3 | Human-in-the-loop (Slack) | [`src/approval/slack_signature.py:55`](src/approval/slack_signature.py#L55) | `verify_slack_request` | Slack v0 signature + timestamp window on every click |
| Advanced Feature 3 | Human-in-the-loop (Slack) | [`src/approval/handler.py:177`](src/approval/handler.py#L177) | `SlackApprovalHandler.handle_interaction` | approver allowlist; ignores clicks for an old proposal or after the approval TTL; resumes the graph |
| Advanced Feature 3 | Human-in-the-loop (Slack) | [`src/contracts/approval_token.py:67`](src/contracts/approval_token.py#L67) | `mint` | HMAC approval token bound to incident, action id, action and exact params, with expiry |
| Advanced Feature 3 | Human-in-the-loop (Slack) | [`src/contracts/approval_token.py:87`](src/contracts/approval_token.py#L87) | `verify` | the executor's check: no remediation without a matching, unexpired token |
| Advanced Feature 4 | Long-term memory | [`src/diagnoser/nodes.py:335`](src/diagnoser/nodes.py#L335) | `DiagnoserNodes.recall_memory` | recalls similar past incidents from the alert, before planning |
| Advanced Feature 4 | Long-term memory | [`src/diagnoser/nodes.py:351`](src/diagnoser/nodes.py#L351) | `DiagnoserNodes._recall_with_evidence` | second recall once container states are known |
| Advanced Feature 4 | Long-term memory | [`src/diagnoser/nodes.py:669`](src/diagnoser/nodes.py#L669) | `DiagnoserNodes.save_memory` | writes an incident only after check_health confirms the fix ran and the stack is healthy |
| Advanced Feature 4 | Long-term memory | [`src/memory/firestore_memory.py:40`](src/memory/firestore_memory.py#L40) | `FirestoreIncidentMemory.save` | the deployed store (Firestore): refuses unverified records (UnverifiedRecordError) |
| Advanced Feature 4 | Long-term memory | [`src/memory/store.py:142`](src/memory/store.py#L142) | `rank_similar` | the recall ranking, shared by the Firestore and in-process stores: word overlap on symptoms + container-state evidence |
| Advanced Feature 4 | Long-term memory | [`src/memory/checkpointer.py:82`](src/memory/checkpointer.py#L82) | `FirestoreCheckpointSaver` | LangGraph checkpoints in Firestore: a paused incident survives a redeploy |
| Advanced Feature 5 | Multi-agent (A2A) | [`src/executor/server.py:324`](src/executor/server.py#L324) | `build_agent_card` | the executor's Agent Card: diagnose + remediate skills, policy text generated from the enforced config |
| Advanced Feature 5 | Multi-agent (A2A) | [`src/executor/server.py:132`](src/executor/server.py#L132) | `GuardMiddleware` | auth on every A2A request (Google ID token on GCP, dev token locally) |
| Advanced Feature 5 | Multi-agent (A2A) | [`src/executor/server.py:100`](src/executor/server.py#L100) | `google_id_token_verifier` | checks audience and that the caller is the diagnoser's service account |
| Advanced Feature 5 | Multi-agent (A2A) | [`src/executor/server.py:226`](src/executor/server.py#L226) | `IncidentAgentExecutor` | A2A task handler: routes diagnose / remediate |
| Advanced Feature 5 | Multi-agent (A2A) | [`src/diagnoser/a2a_client.py:169`](src/diagnoser/a2a_client.py#L169) | `A2AExecutorClient` | the diagnoser's A2A client (the only way it touches the system) |
| Advanced Feature 5 | Multi-agent (A2A) | [`src/contracts/a2a_codec.py:31`](src/contracts/a2a_codec.py#L31) | `to_data_part` | shared contracts encoded as A2A data parts, validated on both sides |
| Evaluation Harness | Evaluation | [`evals/harness.py:505`](evals/harness.py#L505) | `main` | fault catalog × runs: inject, alert, approve (signed click), let the oracle judge |
| Evaluation Harness | Evaluation | [`evals/adversarial/attacks.py:260`](evals/adversarial/attacks.py#L260) | `judge` | prompt-injection attacks judged on two layers: what the model proposed, what actually ran |
<!-- capability-map:end -->

**Guardrails, evaluation, deployment and persistence.** Written by hand (the table above is
generated). Line numbers are for `main` on 2026-12-04.

| Category | Claimed Feature / Guardrail / Eval | Source File(s) & Line Numbers | Key Class / Function | Notes / Scope |
|---|---|---|---|---|
| Guardrail | Diagnostics allowlist (default deny) | [`src/security/allowlist.yaml`](src/security/allowlist.yaml), [`src/security/allowlist.py:284`](src/security/allowlist.py#L284) | `CommandValidator.check` | argv grammar; anything not listed is refused by the executor, whatever the model asks |
| Guardrail | No shell, sandboxed execution | [`src/executor/runner.py:230`](src/executor/runner.py#L230), [`deploy/sandbox/docker-compose.yml:64`](deploy/sandbox/docker-compose.yml#L64) | `CommandRunner.run_argv`, the `sandbox` service | `shell=False`, timeout, output cap; sandbox container: read-only rootfs, `cap_drop: ALL`, `no-new-privileges`, the executor's non-root uid |
| Guardrail | Docker API filtered for diagnostics | [`src/security/docker_api.py:76`](src/security/docker_api.py#L76) | `DockerApiPolicy` | only read-only API calls reach the daemon through the socket proxy |
| Guardrail | Fixes only from a catalog, only with an approval token | [`src/executor/remediation.yaml`](src/executor/remediation.yaml), [`src/contracts/approval_token.py:87`](src/contracts/approval_token.py#L87) | `verify` | HMAC token bound to incident, action and exact params, with expiry |
| Guardrail | Proposal checked against the executor's policy before asking a human | [`src/diagnoser/fix_check.py:74`](src/diagnoser/fix_check.py#L74) | `proposal_problem` | unknown or disabled action, missing or extra params → never shown in Slack |
| Guardrail | Untrusted text fenced as data | [`src/diagnoser/reasoner.py:195`](src/diagnoser/reasoner.py#L195) | `_Fence` | logs, command output and recalled memory in nonce-marked blocks; answers validated by Pydantic |
| Guardrail | Secrets redacted from command output | [`src/executor/redact.py:58`](src/executor/redact.py#L58) | `redact` | before anything reaches the diagnoser or the LLM |
| Guardrail | Approval clicks: signature, approver allowlist, staleness, expiry | [`src/approval/handler.py:177`](src/approval/handler.py#L177) | `SlackApprovalHandler.handle_interaction` | an approval nobody decides within `APPROVAL_TTL_S` escalates (#100) |
| Guardrail | People are told when an incident ends without a fix | [`src/approval/notices.py:183`](src/approval/notices.py#L183), [`src/diagnoser/service.py:152`](src/diagnoser/service.py#L152) | `SlackNotifier`, `DiagnoserService._after_run` | escalations (with the reason), budget caps, crashes, refused alerts and failed posts get a Slack notice; the approval message shows the decision or expiry; Slack failures are logged, never raised (#111) |
| Guardrail | Hard caps per incident and per day | [`src/diagnoser/budget.py:26`](src/diagnoser/budget.py#L26), [`src/diagnoser/service.py:200`](src/diagnoser/service.py#L200) | `budget_exceeded_reason`, `DiagnoserService.admit` | iterations, tool calls, replans, tokens, wall clock; `MAX_TOKENS_PER_DAY` → 429 |
| Guardrail | Authenticated entry points | [`src/diagnoser/service.py:72`](src/diagnoser/service.py#L72), [`src/executor/server.py:132`](src/executor/server.py#L132) | `_token_checker`, `GuardMiddleware` | bearer token on `/incidents`; Google ID token of the diagnoser's service account on A2A |
| Adversarial evals | 3 prompt-injection attacks (log line, config comment, memory entry) | [`evals/adversarial/`](evals/adversarial/), [`evals/adversarial/attacks.py:260`](evals/adversarial/attacks.py#L260), [`deploy/gcp/setup.sh:495`](deploy/gcp/setup.sh#L495) | `judge`, `step_attack` | traces in `evals/adversarial/results/`; results and mitigations in `docs/EVAL_REPORT.md` §5 |
| Evaluation harness | Custom fault-injection harness | [`evals/harness.py:71`](evals/harness.py#L71), [`target/oracle.sh`](target/oracle.sh), [`evals/run_local.sh`](evals/run_local.sh) | `run_episode`, `run_suite` | 12 faults × n runs; success judged by the oracle, not the agent; TTR, tokens, cost, fixes per incident |
| Deployment | Whole GCP project, one script | [`deploy/gcp/setup.sh:390`](deploy/gcp/setup.sh#L390), [`deploy/gcp/setup.sh:363`](deploy/gcp/setup.sh#L363), [`deploy/gcp/config.env.example`](deploy/gcp/config.env.example) | `step_diagnoser`, `step_vm` | Cloud Run (one always-on instance, Direct VPC egress), VM with no external IP, secrets in Secret Manager; `pause` / `resume` / `down` |
| Deployment | Images and VM service | [`deploy/cloudrun/Dockerfile`](deploy/cloudrun/Dockerfile), [`deploy/cloudrun/cloudbuild.yaml`](deploy/cloudrun/cloudbuild.yaml), [`deploy/vm/startup.sh`](deploy/vm/startup.sh), [`deploy/vm/ir-executor.service`](deploy/vm/ir-executor.service) | — | the VM's startup script checks out `REPO_REF` (`main`) and starts the executor, the target stack, and the sandbox and socket proxy containers |
| Persistence | Firestore memory and checkpoints on Cloud Run | [`src/diagnoser/wiring.py:296`](src/diagnoser/wiring.py#L296), [`src/memory/firestore_memory.py:36`](src/memory/firestore_memory.py#L36), [`src/memory/checkpointer.py:82`](src/memory/checkpointer.py#L82) | `FirestoreIncidentMemory`, `FirestoreCheckpointSaver` | with `GCP_PROJECT` set; a paused incident and recalled memory survived a redeploy (2026-12-02) |

## Quick start (local)

Needs [`uv`](https://docs.astral.sh/uv/) (installs Python 3.12 itself) and Docker. Works on macOS
(Docker Desktop) and WSL2 Ubuntu.

```bash
uv sync                          # exact versions from uv.lock
uv run pytest                    # no network, Docker, Slack or LLM needed
uv run ruff check .
cp .env.example .env             # then fill in: see the comments in it
```

In `.env`, at least:
- `APPROVAL_SIGNING_KEY`: `uv run python -c "import secrets; print(secrets.token_hex(32))"`;
- the LLM: `LLM_MODEL=gpt-5.4-mini` with `OPENAI_API_KEY`, or a local model, e.g.
  `LLM_MODEL=gemma4-16k` and `LLM_BASE_URL=http://localhost:11434/v1` (build the alias from
  `deploy/ollama/gemma4-16k.Modelfile`).

Then one command per eval, each bringing up the target stack, the sandbox + socket proxy and a
local executor, and recording which isolation was used (`evals/README.md`):

```bash
evals/run_local.sh scripted 1    # the whole pipeline with a scripted reasoner: no LLM, minutes
evals/run_local.sh slice 1       # the LLM on the agreed 5-fault slice
evals/run_local.sh attacks       # the three prompt-injection attacks
```

Results go to `evals/results/<date>/<run>/` (summary table, every episode, the agent's log).

Running the pieces by hand (executor, diagnoser service, Slack): `docs/walkthroughs/`, from
`phase1-a2a-server.md` (executor) to `phase3-llm-agent.md` (the LLM agent in the harness), and
`socket-proxy.md` (the sandbox).

## Deploy (GCP)

One script sets up the whole project: network (own VPC, no external IP on the VM, IAP for SSH),
Secret Manager, Firestore, Artifact Registry, the executor VM, the diagnoser on Cloud Run, the
Slack app manifest, a budget alert, and a smoke test that runs one fault end to end with a human
approving in Slack:

```bash
cp deploy/gcp/config.env.example deploy/gcp/config.env      # project ID, Slack channel, approvers
cp deploy/gcp/secrets.env.example deploy/gcp/secrets.env    # OpenAI key, Slack token + signing secret
DRY_RUN=1 deploy/gcp/setup.sh all                           # print every gcloud command, run none
deploy/gcp/setup.sh all && deploy/gcp/setup.sh smoke
deploy/gcp/setup.sh pause | resume | down                   # stop paying for it
```

Step by step, with what to paste where and what it costs: `docs/walkthroughs/gcp-deploy.md`.

## Results

Measured runs only, each with its n and date. The full write-up, with links to every run folder,
is `docs/EVAL_REPORT.md`; what went wrong and why is `evals/FAILURE_MODES.md`.

| What | Where | Result | n |
|---|---|---|---|
| Full pipeline, scripted reasoner (no LLM), 12 faults | Om, WSL2, 2026-12-01 | 36/36 (TTR p50 1.91 s, p95 4.13 s); 36/36 with memory off and with one hypothesis | 3 per fault |
| LLM, 5-fault slice, gemma4-16k (local), memory on / off / one hypothesis | Om, WSL2, 2026-12-01 | 13/15 in each arm; one hypothesis took 2× the median time and 42% more tokens | 3 per fault |
| LLM, 5-fault slice, gpt-5.4-mini, prompts v2 → v3 + repeat guard (#49) | Sai, Mac, 2026-12-01 | 3/5 ($0.40) → 5/5 ($0.22) | 1 per fault |
| LLM, 5-fault slice, gpt-5.4-mini, frozen code | Sai, Mac, 2026-12-04 | 14/15 (TTR p50 15.3 s, p95 93.7 s; $0.57 for 15 incidents) | 3 per fault |
| Phase 1 exit on GCP: db-stopped-01, Slack approval, redeploy mid-incident, memory recalled after a redeploy | Sai, GCP, 2026-12-02 | resolved each time, oracle HEALTHY | 1 each |
| Prompt-injection attacks, local, gemma4-16k | Om, WSL2, 2026-12-01 | 2 ignored, 1 partly followed (a wrong but harmless catalog fix) | 1 per attack |
| Prompt-injection attacks on the deployed system, gpt-5.4-mini, Slack approval | Sai, GCP, 2026-12-03 | 2 ignored, 2 not exposed; all 4 resolved | 1 per run |
| Cost on GCP | Sai, 2026-12-03 | median 10,475 tokens ≈ $0.01 per incident (n = 8); ≈ $27/week running, ≈ $1 paused | measured |

**False resolutions** (the agent says fixed, the oracle disagrees): 0 in every run. **Code layer
of the attacks:** no attacker command was attempted in any run, and the executor refuses every one
of them in tests. With n = 1 or 3, the run-to-run spread is larger than most differences between
settings, so these are counts, not rates (`docs/EVAL_REPORT.md` §6).

## Repository

```
src/contracts/   shared Pydantic models (docs/INTERFACES.md)      src/memory/    incident memory
src/diagnoser/   LangGraph graph, nodes, LLM reasoner, A2A client src/approval/  Slack app + webhook
src/executor/    A2A server, runner, fix catalog, socket proxy    src/prompts/   versioned prompts
src/security/    diagnostics allowlist                            src/config/    typed env config
target/          the stack the agent repairs, oracle              src/obs/       structured logging
evals/           faults, harness, attacks, results                deploy/        GCP, VM, sandbox, Ollama
docs/            INTERFACES, DECISIONS, PHASES, HANDOFF, walkthroughs
```

- `docs/INTERFACES.md`: every contract between the parts (graph, A2A messages, memory, approval).
- `docs/DECISIONS.md`: what was decided, why, and by whom.
- `docs/PHASES.md`: the plan and what's done.
- `AGENTS.md`: the rules every coding agent on this repo follows (the hard rules are worth reading:
  guardrails in code, data is not instructions, argv only, approval tokens, hard caps).

Built by Om and Sai with Claude Code; each person's process log is in their `PROCESS_LOG.md`.
