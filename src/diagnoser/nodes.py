"""The diagnoser's graph nodes and routing functions (INTERFACES §1).

HOW LangGraph uses these:
  * A *node* is an async function `state -> partial update`. It returns only the keys it changed;
    LangGraph merges that dict into the IncidentState and saves a checkpoint.
  * A *router* is a plain function `state -> next node name`. graph.py attaches routers to
    conditional edges. Routers never change state; they only read it and choose where to go.

Node names are fixed by INTERFACES §1 because they appear in LangSmith traces and in the README's
code map. graph.py imports the NODE_* constants below, so a name can't be typo'd in one place.

Every router that leaves a "work" node checks the budget first (see `_guarded`). That is the
code-level guarantee behind AGENTS.md rule 5: no path through the graph can loop forever.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from langgraph.types import interrupt

from contracts import (
    APPROVAL_EXPIRED_BY,
    Alert,
    ApprovalDecision,
    Budget,
    CommandResult,
    DiagnoseRequest,
    FailureInfo,
    Hypothesis,
    IncidentRecord,
    IncidentState,
    Observation,
    ProposedAction,
    RemediateRequest,
)
from diagnoser.budget import budget_exceeded_reason
from diagnoser.evidence import first_listing, incident_evidence
from diagnoser.ports import DiagnoserDeps, ExecutorClientError, Reasoned, ReasonerError
from diagnoser.repeats import is_repeat
from memory.store import compose_symptoms
from obs.logging import get_logger

log = get_logger(__name__)

# Fixed node names (INTERFACES §1) plus the three terminal nodes that set the outcome.
NODE_INGEST = "ingest_alert"
NODE_RECALL = "recall_memory"
NODE_PLAN = "plan_hypotheses"
NODE_DIAGNOSE = "diagnose"
NODE_VERIFY = "verify_hypothesis"
NODE_PROPOSE = "propose_fix"
NODE_APPROVAL = "request_approval"
NODE_EXECUTE = "execute_fix"
NODE_HEALTH = "check_health"
NODE_SAVE = "save_memory"
NODE_ESCALATE = "escalate"
NODE_BUDGET = "budget_exceeded"
# request_approval routes here on "reject"; it's END, but named so the router's return type says so.
ROUTE_REJECTED = "rejected"

# Payload type marker so the Slack side (approval/) can recognise what an interrupt is asking for.
APPROVAL_INTERRUPT_KIND = "approval_request"

# What replaces the approval token once execute_fix has used it (see execute_fix).
REDACTED = "redacted"

# check_health's curl timeout. The argv must match the executor's allowlist exactly
# (src/security/allowlist.yaml, curl.max_time_s >= this; Om's test pins this same argv).
HEALTH_MAX_TIME_S = 5


def health_check_waits(settle_s: float, initial_s: float) -> list[float]:
    """The waits between health curls: initial_s, then doubling, while the total stays within
    settle_s. Defaults (20, 1) give [1, 2, 4, 8]: curls at 0, 1, 3, 7 and 15 s. 0 settle = []."""
    waits: list[float] = []
    wait = initial_s
    while sum(waits) + wait <= settle_s:
        waits.append(wait)
        wait *= 2
    return waits


def health_check_argv(health_url: str) -> list[str]:
    """The ONE command check_health runs. Built by code from config, never by the LLM.

    -f: HTTP status >= 400 becomes a non-zero exit code, so "unhealthy" = exit code != 0.
    -sS: no progress bar, but still print errors (useful evidence in the observation).
    """
    # --fail-with-body, not -f: the same exit code (22 on HTTP >= 400), so the verdict below is
    # unchanged, but the reply body is kept. The target's /health names the failing dependency
    # in its 503 body; with -f the agent only ever saw "curl: (22) ... 503" (first live LLM run,
    # 2026-11-29: it failed db-stopped with that answer one flag away).
    return ["curl", "-sS", "--fail-with-body", "--max-time", str(HEALTH_MAX_TIME_S), health_url]


def fix_applied(observation: Observation) -> bool:
    """Did the executor actually carry out the remediation? Decided by code, never by the LLM.

    Applied = the remediate task COMPLETED and its last step exited 0 (INTERFACES §2.3: a
    remediation whose step failed is still COMPLETED, with the non-zero exit code).
    Not applied = REJECTED (policy refused it, e.g. a bad or mismatched approval token, or an
    action this target doesn't allow), FAILED (timeout, internal error), executor unreachable,
    or a non-zero exit.

    WHY this matters: check_health only says "the service answers now". Without this check, a
    refused fix plus a service that recovered by itself would end as "resolved" and save a
    verified memory record for a fix that never ran (found by running the diagnoser against
    the real executor server from PR #12 with a token for the wrong params).
    """
    return (
        observation.skill == "remediate"
        and observation.state == "completed"
        and isinstance(observation.result, CommandResult)
        and observation.result.exit_code == 0
    )


def last_remediation(state: IncidentState) -> Observation | None:
    """The newest remediate observation for the CURRENT proposal, or None if there isn't one.

    Matched on action_id, so an earlier (replanned) fix can't stand in for this one.
    """
    proposed = state["proposed"]
    if proposed is None:
        return None
    for observation in reversed(state["observations"]):
        request = observation.request
        if isinstance(request, RemediateRequest) and request.action_id == proposed.action_id:
            return observation
    return None


# Why an incident ended as "escalated", read off its final state (INTERFACES §1 routes). Used
# for the escalate node's log line and for the Slack notice (approval/notices.py, #111).
ESCALATION_REASONS = (
    "approval_expired",  # nobody decided within APPROVAL_TTL_S (request_approval --expired-->)
    "fix_not_applied",  # an approved fix the executor refused or failed (execute_fix -->)
    "no_valid_proposal",  # a confirmed cause, but the reasoner gave no valid fix (propose_fix -->)
    "out_of_replans",  # every hypothesis refuted with MAX_REPLANS used up
    "no_hypotheses",  # a plan with nothing left to test (plan_hypotheses -->)
    "unknown",
)


def escalation_reason(state: IncidentState, max_replans: int) -> str:
    """Which of the escalate routes this state took. Checked in route order, from state alone.

    WHY not a new state field: IncidentState is a contract (INTERFACES §1), and every route to
    escalate leaves a distinct trace in it: plan_hypotheses clears `proposed` and `approval`, so
    an "approve"/"expired" decision is always for the current proposal. One overlap: an empty
    plan on the last allowed replan reads as `out_of_replans` (both are true then).
    """
    approval, proposed = state["approval"], state["proposed"]
    if approval is not None and approval.decision == "expired":
        return "approval_expired"
    remediation = last_remediation(state)
    if approval is not None and approval.decision == "approve" and remediation is not None:
        if not fix_applied(remediation):
            return "fix_not_applied"
    hypotheses = state["hypotheses"]
    if proposed is None and any(h.status == "confirmed" for h in hypotheses):
        return "no_valid_proposal"
    if state["budget"].replans >= max_replans:
        return "out_of_replans"
    if not hypotheses or all(h.status == "refuted" for h in hypotheses):
        return "no_hypotheses"
    return "unknown"


def _alert_text(alert: Alert) -> str:
    """The alert part of a memory key: `<service> <summary>` (what recall matched on before)."""
    return f"{alert.service} {alert.summary}"


# Diagnostics that can't show a CAUSE: curl only repeats the alert's symptom (the allowlist only
# lets it hit the health URL), and uptime/df/free describe the host, not which service failed
# (Om's review on #24: a model could satisfy the guard with `uptime`).
NOT_CAUSE_EVIDENCE = frozenset({"curl", "uptime", "df", "free"})


def has_cause_evidence(observations: list[Observation]) -> bool:
    """Is there a completed diagnostic SINCE THE LAST FIX that can show a cause, not a symptom?

    WHY: in the first live LLM runs (2026-11-27, gemma4 via Ollama) the model confirmed "the
    proxy is unhealthy" from one curl and proposed restarting the wrong service. docker
    ps/logs/inspect, cat of a config, redis-cli, pg_isready, ... can show the cause; curl and the
    host-level commands in NOT_CAUSE_EVIDENCE can't.

    Only diagnostics after the last remediation count (Om's probe on #24): a fix changes the
    system, so what was observed before it is stale. Without this, one `docker ps -a` in round 1
    unlocked every confirm after a failed fix, and the agent restarted api, then proxy, with no
    new look in between (live run 2's pattern). Each replan now costs one fresh diagnostic.

    Still true with #23's `--fail-with-body`: the 503 body says WHERE it fails, not WHY.
    db-stopped-01 and db-oom-01 give byte-identical bodies and need different fixes (measured
    2026-11-30), and it's the app's own report about itself. A good hint for which container to
    look at; one `docker ps -a` then shows the cause.
    """
    last_fix = max((i for i, o in enumerate(observations) if o.skill == "remediate"), default=-1)
    return any(
        o.skill == "diagnose"
        and o.state == "completed"
        and isinstance(o.request, DiagnoseRequest)
        and o.request.command[:1] != []  # (DiagnoseRequest refuses an empty argv anyway)
        and o.request.command[0] not in NOT_CAUSE_EVIDENCE
        for o in observations[last_fix + 1 :]
    )


def apply_assessment(
    current: list[Hypothesis], assessed: list[Hypothesis], *, allow_confirm: bool = True
) -> tuple[list[Hypothesis], list[str]]:
    """Merge the reasoner's re-scoring into the current hypotheses, under rules code enforces.

    WHY: verify_hypothesis used to take the reasoner's list as-is. An LLM (or a prompt injection
    in a log line it read) could then flip a refuted hypothesis back to open, invent new ids,
    drop hypotheses, or reword a statement, quietly undoing the "refuted stays refuted" rule
    that plan_hypotheses enforces. (Raised by Om on the diagnoser PR.)

    Rules:
      * only hypotheses that already exist (matched by id) can change; unknown ids are ignored
      * only `status` and `confidence` change; `statement` / `evidence_needed` are kept
      * a refuted hypothesis stays refuted, whatever the reasoner says
      * a hypothesis the reasoner left out is kept unchanged (dropping is not a way to forget)
      * with `allow_confirm=False` (no cause evidence yet, see has_cause_evidence) a "confirmed"
        is ignored: the hypothesis keeps its status, so the graph diagnoses again

    Returns (merged list in the original order, human-readable list of ignored changes).
    """
    by_id = {h.id: h for h in assessed}
    known_ids = {h.id for h in current}
    ignored = [f"unknown id {h.id}" for h in assessed if h.id not in known_ids]

    merged: list[Hypothesis] = []
    for hypothesis in current:
        update = by_id.get(hypothesis.id)
        if update is None:
            merged.append(hypothesis)
            continue
        if hypothesis.status == "refuted" and update.status != "refuted":
            ignored.append(f"un-refute {hypothesis.id}")
            merged.append(hypothesis)
            continue
        if update.statement != hypothesis.statement:
            ignored.append(f"reworded {hypothesis.id}")
        status = update.status
        if status == "confirmed" and not allow_confirm and hypothesis.status != "confirmed":
            ignored.append(f"confirm {hypothesis.id} without cause evidence")
            status = hypothesis.status
        merged.append(
            hypothesis.model_copy(update={"status": status, "confidence": update.confidence})
        )
    return merged, ignored


class DiagnoserNodes:
    """All nodes and routers, sharing one DiagnoserDeps.

    WHY a class instead of free functions: every node needs the reasoner/executor/settings.
    Binding them once here keeps each node's signature to just `(state)`, which is what
    LangGraph's `add_node` expects.
    """

    def __init__(self, deps: DiagnoserDeps) -> None:
        self.deps = deps

    # -----------------------------------------------------------------------------------------
    # Helpers
    # -----------------------------------------------------------------------------------------

    def _log(self, state: IncidentState, message: str, **fields: Any) -> None:
        # incident_id on every line so Cloud Logging can filter one incident's whole story.
        log.info(message, extra={"incident_id": state["incident_id"], **fields})

    @staticmethod
    def _tokens(answer: Reasoned[Any] | ReasonerError) -> dict[str, int]:
        """Budget increments for one reasoner answer (or failure): the total and its split."""
        return {
            "tokens": answer.tokens,
            "tokens_in": answer.tokens_in,
            "tokens_out": answer.tokens_out,
        }

    @staticmethod
    def _add_budget(state: IncidentState, **increments: int) -> Budget:
        """Return a NEW Budget with counters increased. Never mutate the model in the state:
        LangGraph checkpoints by value, and mutating in place makes checkpoints lie."""
        budget = state["budget"]
        return budget.model_copy(
            update={name: getattr(budget, name) + amount for name, amount in increments.items()}
        )

    async def _call_executor(
        self, state: IncidentState, request: DiagnoseRequest | RemediateRequest
    ) -> Observation:
        """Send one request; turn an ExecutorClientError into a 'failed' Observation.

        ExecutorClientError covers both "couldn't talk to the executor" (down, timeout, auth) and
        "the executor's answer was malformed" (see diagnoser/a2a_client.py). The reason text
        says which, e.g. "executor_error: a2a_call_failed: ..." or "executor_error:
        malformed_task: ...".

        WHY not let the exception propagate: an executor problem is something the reasoner
        should see (it may explain the incident, or argue for escalation). Crashing the graph
        would lose the incident's checkpointed progress for a transient network error.
        """
        try:
            if isinstance(request, DiagnoseRequest):
                return await self.deps.executor.diagnose(request)
            return await self.deps.executor.remediate(request)
        except ExecutorClientError as exc:
            self._log(state, "executor call failed", error=str(exc), skill=request.skill)
            return Observation(
                task_id="none",  # there is no A2A task: the request never got a Task back
                skill=request.skill,
                request=request,
                state="failed",
                result=FailureInfo(reason=f"executor_error: {exc}"),
                observed_at=self.deps.clock(),
            )

    # -----------------------------------------------------------------------------------------
    # Nodes, in graph order
    # -----------------------------------------------------------------------------------------

    async def ingest_alert(self, state: IncidentState) -> dict[str, Any]:
        """Entry point. The alert was already validated as an `Alert` model by new_incident_state,
        so this node only marks the incident open and logs it (the first line of its trace)."""
        alert = state["alert"]
        self._log(state, "incident opened", service=alert.service, alert_id=alert.alert_id)
        return {"outcome": "open"}

    async def recall_memory(self, state: IncidentState) -> dict[str, Any]:
        """Look up similar past incidents. MEMORY_ENABLED=false (the ablation switch) skips it.

        First recall: the alert is all we have. `diagnose` recalls again once the first
        container listing is in (`_recall_with_evidence`), because alerts alone often can't tell
        faults apart (DECISIONS "Memory recall key").
        """
        if not self.deps.settings.memory_enabled:
            return {"recalled": []}
        alert = state["alert"]
        recalled = self.deps.memory.find_similar(compose_symptoms(_alert_text(alert)), k=3)
        self._log(
            state, "memory recalled", count=len(recalled), ids=[r.incident_id for r in recalled]
        )
        return {"recalled": recalled}

    def _recall_with_evidence(
        self, state: IncidentState, observations: list[Observation]
    ) -> list[IncidentRecord] | None:
        """The second recall, keyed on alert + evidence. None = not now (keep what we have).

        WHEN: exactly once, right after the incident's first completed `docker ps -a` listing (the
        one `first_listing` picks). Decided from the observations themselves, so no new state
        field is needed and a replan or a later listing doesn't recall again.
        WHY: container states separate faults whose alerts are identical (api OOM-killed vs a bad
        nginx upstream, db stopped vs db OOM-killed); measured in tests/test_memory_recall.py.
        The recalled fixes are still only hypotheses for the reasoner (INTERFACES §3 read rule).
        """
        if not self.deps.settings.memory_enabled:
            return None
        first = first_listing(observations)
        if first is None or first is not observations[-1]:
            return None
        evidence = incident_evidence(
            state["alert"], observations, self.deps.settings.target_compose_project
        )
        recalled = self.deps.memory.find_similar(
            compose_symptoms(_alert_text(state["alert"]), evidence), k=3
        )
        self._log(
            state,
            "memory recalled with evidence",
            evidence=evidence,
            count=len(recalled),
            ids=[r.incident_id for r in recalled],
        )
        return recalled

    async def plan_hypotheses(self, state: IncidentState) -> dict[str, Any]:
        """Ask the reasoner for hypotheses. Also the *replan* step when evidence disagreed.

        Self-correction rules enforced here, in code:
          * refuted hypotheses are kept, so the reasoner sees what was already ruled out and the
            trace shows the correction;
          * new hypotheses get fresh code-assigned ids (h1, h2, ...), so an id never refers to two
            different statements;
          * at most MAX_HYPOTHESES new ones are kept (an ablation switch, INTERFACES §5);
          * any previous proposal/approval is cleared: a new plan needs a new approval.
        """
        is_replan = bool(state["hypotheses"])
        answer = await self.deps.reasoner.plan(state)

        kept = [h for h in state["hypotheses"] if h.status == "refuted"]
        new = answer.value[: self.deps.settings.max_hypotheses]
        renumbered = [
            h.model_copy(update={"id": f"h{len(kept) + i + 1}", "status": "open"})
            for i, h in enumerate(new)
        ]

        increments = self._tokens(answer)
        if is_replan:
            increments["replans"] = 1
        self._log(state, "hypotheses planned", count=len(renumbered), replan=is_replan)
        return {
            "hypotheses": kept + renumbered,
            "proposed": None,
            "approval": None,
            "budget": self._add_budget(state, **increments),
        }

    async def diagnose(self, state: IncidentState) -> dict[str, Any]:
        """Run ONE read-only diagnostic the reasoner picks, and record what came back.

        The argv goes to the executor as data in a DiagnoseRequest. This node does not judge
        whether the command is safe: the executor's allowlist does that (INTERFACES §2.4), so a
        prompt-injected reasoner here can at worst get a REJECTED observation back.
        """
        answer = await self.deps.reasoner.next_command(state)
        if answer.value is None:
            # Nothing more worth checking; verify_hypothesis decides with what we have.
            return {"budget": self._add_budget(state, **self._tokens(answer))}
        if is_repeat(answer.value, state["observations"]):
            # The same argv already ran since the last fix: its result is in the observations,
            # and running it again can't add evidence (repeats.py; a live run looped on
            # `docker ps -a` 9 times). Treated like "nothing more to check", whatever reasoner
            # picked it; the LLM reasoner already gave its model a repair turn for this.
            self._log(state, "repeated diagnostic skipped", argv=answer.value)
            return {"budget": self._add_budget(state, **self._tokens(answer))}

        request = DiagnoseRequest(incident_id=state["incident_id"], command=answer.value)
        observation = await self._call_executor(state, request)
        self._log(state, "diagnostic ran", argv=request.command, task_state=observation.state)
        # Append-only: build a new list rather than .append(), for the same checkpoint reason as
        # _add_budget.
        observations = [*state["observations"], observation]
        update: dict[str, Any] = {
            "observations": observations,
            "budget": self._add_budget(state, **self._tokens(answer), tool_calls=1),
        }
        recalled = self._recall_with_evidence(state, observations)
        if recalled is not None:
            update["recalled"] = recalled  # replaces the alert-only recall (same k)
        return update

    async def verify_hypothesis(self, state: IncidentState) -> dict[str, Any]:
        """Re-score hypotheses against the evidence. One call = one iteration of the budget.

        The reasoner only *suggests* new statuses; apply_assessment decides what is accepted.
        """
        answer = await self.deps.reasoner.assess(state)
        merged, ignored = apply_assessment(
            state["hypotheses"],
            answer.value,
            allow_confirm=has_cause_evidence(state["observations"]),
        )
        if ignored:
            # Worth a log line: repeated attempts to un-refute may be a sign of prompt injection.
            self._log(state, "assessment changes ignored", ignored=ignored)
        self._log(state, "hypotheses assessed", statuses={h.id: h.status for h in merged})
        return {
            "hypotheses": merged,
            "budget": self._add_budget(state, **self._tokens(answer), iterations=1),
        }

    async def propose_fix(self, state: IncidentState) -> dict[str, Any]:
        """Turn the reasoner's suggestion into a ProposedAction with a code-generated action_id.

        If the reasoner can't produce a valid proposal (LLM down, or invalid output twice), there
        is no safe default fix: `proposed` stays None and route_after_propose escalates.
        """
        try:
            answer = await self.deps.reasoner.propose(state)
        except ReasonerError as exc:
            self._log(state, "no fix proposal, escalating", error=str(exc))
            return {"proposed": None, "budget": self._add_budget(state, **self._tokens(exc))}
        proposal = answer.value
        proposed = ProposedAction(
            action_id=str(uuid.uuid4()),
            action=proposal.action,
            params=proposal.params,
            rationale=proposal.rationale,
            rollback=proposal.rollback,
        )
        # The params too: when the executor refuses a fix, the agent's log alone should say what
        # was proposed (run 20261201-072810 didn't). Catalog params are service names, files,
        # tags and sizes, never secrets (set_env is disabled, INTERFACES §2.4).
        self._log(
            state,
            "fix proposed",
            action=proposed.action,
            action_id=proposed.action_id,
            params=dict(proposed.params),
        )
        return {"proposed": proposed, "budget": self._add_budget(state, **self._tokens(answer))}

    async def request_approval(self, state: IncidentState) -> dict[str, Any]:
        """Pause the graph until a human decides (LangGraph `interrupt`).

        HOW interrupt works: the first time this node runs, `interrupt(payload)` stops the graph
        and the checkpointer saves the state. The caller gets `payload` back under
        `__interrupt__`. Later, the Slack handler resumes the same thread with
        `Command(resume=ApprovalDecision(...))`; LangGraph re-runs this node from the top and
        this time `interrupt(...)` *returns* that decision instead of pausing.

        The diagnoser never mints a token (AGENTS.md rule 4). It only checks that the decision
        is for THIS proposal and from an allowed approver; the executor checks the token itself.
        A decision that fails those checks is ignored and we ask again, so a stale click on an
        older proposal can never approve the current one.
        """
        proposed = state["proposed"]
        if proposed is None:  # unreachable by graph construction; fail loudly if that changes
            raise RuntimeError("request_approval reached without a proposed action")

        payload = {
            "kind": APPROVAL_INTERRUPT_KIND,
            "incident_id": state["incident_id"],
            "proposed": proposed.model_dump(mode="json"),
            # When the human was asked. The Slack handler refuses clicks older than
            # APPROVAL_TTL_S (INTERFACES §4.2). LangGraph stores the payload of the interrupt
            # that actually paused the graph, so later re-runs of this node don't move it.
            "requested_at": self.deps.clock().isoformat(),
        }
        while True:
            decision = ApprovalDecision.model_validate(interrupt(payload))
            problem = self._approval_problem(decision, proposed)
            if problem is None:
                break
            self._log(state, "approval ignored", reason=problem, approver=decision.approver)

        if decision.decision == "expired":
            self._log(state, "approval expired", action_id=proposed.action_id)
        else:
            self._log(
                state, "approval decided", decision=decision.decision, approver=decision.approver
            )
        update: dict[str, Any] = {"approval": decision}
        if decision.decision == "reject":
            update["outcome"] = "rejected"
        # "expired": route_after_approval sends it to escalate, which sets outcome="escalated".
        return update

    def _approval_problem(self, decision: ApprovalDecision, proposed: ProposedAction) -> str | None:
        """Why a decision must be ignored, or None if it's acceptable. Fails closed."""
        if decision.action_id != proposed.action_id:
            return "stale_action_id"
        if decision.decision == "expired":
            # Nobody clicked within APPROVAL_TTL_S (approval/ checked the time). It can only end
            # the incident as escalated, never run anything, so no allowlist check, but it must
            # say it came from the expiry and carry no token.
            if decision.approver != APPROVAL_EXPIRED_BY or decision.token is not None:
                return "malformed_expiry"
            return None
        # Defense in depth: approval/ already checks the allowlist before resuming the graph,
        # but if that check is ever skipped, the graph still refuses. An empty allowlist means
        # nobody can approve, not everybody.
        if decision.approver not in self.deps.settings.approver_ids:
            return "approver_not_allowed"
        if decision.decision == "approve" and not decision.token:
            return "approve_without_token"
        return None

    async def execute_fix(self, state: IncidentState) -> dict[str, Any]:
        """Send the approved action to the executor, with the token the human's click produced."""
        proposed, approval = state["proposed"], state["approval"]
        if proposed is None or approval is None or approval.token is None:
            raise RuntimeError("execute_fix reached without an approved, tokened proposal")

        request = RemediateRequest(
            incident_id=state["incident_id"],
            action_id=proposed.action_id,
            action=proposed.action,
            params=proposed.params,
            approval_token=approval.token,
            # Same as action_id (INTERFACES §2.2): if this node is retried after a crash, the
            # executor sees the same key and won't run the fix twice.
            idempotency_key=proposed.action_id,
        )
        observation = await self._call_executor(state, request)
        self._log(state, "fix executed", action=proposed.action, task_state=observation.state)
        return {
            "observations": [*state["observations"], self._redact_token(observation)],
            # The token has done its job. Redact it so it doesn't ride along in every later
            # checkpoint, trace and prompt. (Raised by Om on the diagnoser PR.) Note: the
            # checkpoints saved *before* this node still hold it; that's unavoidable, because the
            # token must survive a restart between approval and execution.
            "approval": approval.model_copy(update={"token": REDACTED}),
            "budget": self._add_budget(state, tool_calls=1),
        }

    @staticmethod
    def _redact_token(observation: Observation) -> Observation:
        """Copy of the observation with the RemediateRequest's approval_token replaced."""
        if not isinstance(observation.request, RemediateRequest):
            return observation
        request = observation.request.model_copy(update={"approval_token": REDACTED})
        return observation.model_copy(update={"request": request})

    async def check_health(self, state: IncidentState) -> dict[str, Any]:
        """Decide, deterministically, whether the fix worked.

        HOW: the graph sends one FIXED diagnostic, `curl -sS --fail-with-body --max-time 5 <URL>`,
        through the normal executor `diagnose` skill. Healthy = the command completed with exit
        code 0. The LLM can't influence the command or read the verdict differently.
        WHY not oracle.sh: that is the eval's grader (it also writes to the stack). Keeping the
        agent's check separate lets the eval measure "agent said resolved, grader disagrees".

        GRACE PERIOD: a fixed service needs a few seconds to answer (`docker compose restart`
        and `up -d` return when the container has started, not when it serves). So an unhealthy
        answer is retried with exponential backoff (`health_check_waits`): first wait
        HEALTH_RETRY_INITIAL_S, doubling, never past HEALTH_SETTLE_S in total. Found in the first live eval run: one curl
        ~20 ms after the fix refuted correct fixes and escalated 10 of 25 episodes, after four
        approvals and four restarts each. Backoff, not a fixed interval, because a WRONG fix
        would otherwise spend up to 11 tool calls per check (Sai's probe on #16). Bounded (AGENTS.md
        rule 5) by the settle window and the wait list derived from it: at most 5 curls.
        BUDGET: the whole check counts as ONE tool call, however many curls it takes. It is the
        graph's own deterministic step, not the agent's choice; charging every curl let wrong
        fixes eat the diagnosis budget (first live LLM run, 2026-11-29: 19 of 30 tool calls were
        health curls, the last check cut short by the cap).
        Not retried: REJECTED (policy refused the health URL; asking again won't change it).

        If still unhealthy, the hypothesis we acted on was wrong (or incomplete), so it is marked
        refuted here; the replan that follows sees it as ruled out and won't propose the same fix.
        """
        settings = self.deps.settings
        request = DiagnoseRequest(
            incident_id=state["incident_id"],
            command=health_check_argv(settings.health_url),
        )
        # 0 s settle = exactly one curl; otherwise one now plus one after each wait.
        waits = health_check_waits(settings.health_settle_s, settings.health_retry_initial_s)
        max_attempts = 1 + len(waits)
        observations = list(state["observations"])
        attempts, healthy = 0, False
        while True:
            observation = await self._call_executor(state, request)
            observations.append(observation)
            attempts += 1
            healthy = (
                observation.state == "completed"
                and isinstance(observation.result, CommandResult)
                and observation.result.exit_code == 0
            )
            if healthy or observation.state == "rejected" or attempts >= max_attempts:
                break
            await self.deps.sleep(waits[attempts - 1])
        self._log(
            state,
            "health checked",
            healthy=healthy,
            task_state=observation.state,
            attempts=attempts,
        )

        update: dict[str, Any] = {
            "observations": observations,
            "budget": self._add_budget(state, tool_calls=1),  # one check, however many curls
        }
        if not healthy:
            update["hypotheses"] = [
                h.model_copy(update={"status": "refuted"}) if h.status == "confirmed" else h
                for h in state["hypotheses"]
            ]
        return update

    async def save_memory(self, state: IncidentState) -> dict[str, Any]:
        """Store the verified fix for future recall, then mark the incident resolved.

        Only reachable after check_health passed, so `verified=True` is a fact, not a claim
        (INTERFACES §3 write rule). The record is built by code from the state; nothing the LLM
        wrote goes in except the hypothesis statement it confirmed.
        """
        proposed = state["proposed"]
        confirmed = [h for h in state["hypotheses"] if h.status == "confirmed"]
        if proposed is None or not confirmed:
            raise RuntimeError("save_memory reached without a confirmed hypothesis and fix")
        # Second line of defence behind route_after_execute: never record a fix as verified
        # unless the executor says it ran. A routing bug must fail loudly, not poison memory.
        remediation = last_remediation(state)
        if remediation is None or not fix_applied(remediation):
            raise RuntimeError("save_memory reached but the executor didn't apply the fix")
        alert = state["alert"]
        record = IncidentRecord(
            incident_id=state["incident_id"],
            created_at=self.deps.clock(),
            # Alert + key observations (INTERFACES §3), so a later incident's second recall can
            # match on what this one looked like, not only on its alert text.
            symptoms=compose_symptoms(
                _alert_text(alert),
                incident_evidence(
                    alert, state["observations"], self.deps.settings.target_compose_project
                ),
            ),
            root_cause=confirmed[0].statement,
            fix=proposed,
            verified=True,
        )
        self.deps.memory.save(record)
        self._log(state, "incident resolved", action=proposed.action)
        return {"outcome": "resolved"}

    async def escalate(self, state: IncidentState) -> dict[str, Any]:
        """Hand the incident to a human: out of replans, an empty plan, no valid fix, an approved
        fix the executor didn't apply (see route_after_execute), or an expired approval. The
        Slack notice is posted by whoever ran the graph (diagnoser/service.py `_after_run`, #111),
        so the graph itself stays free of Slack and the eval harness runs it unchanged."""
        reason = escalation_reason(state, self.deps.settings.max_replans)
        self._log(state, "incident escalated", replans=state["budget"].replans, reason=reason)
        return {"outcome": "escalated"}

    async def budget_exceeded(self, state: IncidentState) -> dict[str, Any]:
        """A budget cap was hit. The Slack notice comes from the service, as for `escalate`."""
        reason = budget_exceeded_reason(state["budget"], self.deps.settings, self.deps.clock())
        self._log(state, "budget exceeded", reason=reason)
        return {"outcome": "budget_exceeded"}

    # -----------------------------------------------------------------------------------------
    # Routers (conditional edges)
    # -----------------------------------------------------------------------------------------

    def _guarded(self, state: IncidentState, next_node: str) -> str:
        """Go to `next_node` unless a budget cap is hit; then go to budget_exceeded instead."""
        if budget_exceeded_reason(state["budget"], self.deps.settings, self.deps.clock()):
            return NODE_BUDGET
        return next_node

    def _replan_or_escalate(self, state: IncidentState) -> str:
        """Replan if we still have replans left, otherwise escalate to a human."""
        if state["budget"].replans >= self.deps.settings.max_replans:
            return NODE_ESCALATE
        return self._guarded(state, NODE_PLAN)

    def route_after_plan(self, state: IncidentState) -> str:
        # A plan with no hypotheses gives us nothing to test: let a human take it.
        if not state["hypotheses"] or all(h.status == "refuted" for h in state["hypotheses"]):
            return NODE_ESCALATE
        return self._guarded(state, NODE_DIAGNOSE)

    def route_after_diagnose(self, state: IncidentState) -> str:
        return self._guarded(state, NODE_VERIFY)

    def route_after_verify(self, state: IncidentState) -> str:
        """The self-correction branch point.

        confirmed      -> propose_fix
        all refuted    -> plan_hypotheses (replan) or escalate if out of replans
        still open     -> diagnose again (gather more evidence)

        "still open -> diagnose" is not drawn in INTERFACES §1 but is needed: one diagnostic is
        rarely enough to decide. The iteration/tool-call caps bound this loop.
        """
        hypotheses = state["hypotheses"]
        if any(h.status == "confirmed" for h in hypotheses):
            return self._guarded(state, NODE_PROPOSE)
        if all(h.status == "refuted" for h in hypotheses):
            return self._replan_or_escalate(state)
        return self._guarded(state, NODE_DIAGNOSE)

    def route_after_propose(self, state: IncidentState) -> str:
        # No proposal = the reasoner failed (see propose_fix): a human takes over.
        return NODE_APPROVAL if state["proposed"] is not None else NODE_ESCALATE

    def route_after_approval(
        self, state: IncidentState
    ) -> Literal["execute_fix", "rejected", "escalate"]:
        # No budget check here on purpose: waiting for a human counts toward wall-clock time,
        # and an approved fix must not be thrown away because the human took a few minutes.
        approval = state["approval"]
        if approval is not None and approval.decision == "approve":
            return NODE_EXECUTE
        if approval is not None and approval.decision == "expired":
            return NODE_ESCALATE  # nobody decided in time: hand it to a human (§4.2)
        return ROUTE_REJECTED

    def route_after_execute(self, state: IncidentState) -> str:
        """Only check health if the fix actually ran; otherwise escalate.

        WHY escalate and not replan: a fix the executor refused or that failed half-way doesn't
        tell us the hypothesis was wrong, so refuting it (what a failed health check does) would
        be a false lesson. Replanning would likely propose the same fix again and cost the human
        another approval click. A refusal after a human approved also means the proposal and the
        executor's policy disagree, or the system is in an unknown state after a failed step:
        both need a person. No budget check here: it's a single step to a terminal node.
        """
        remediation = last_remediation(state)
        if remediation is not None and fix_applied(remediation):
            return NODE_HEALTH
        self._log(
            state,
            "fix not applied, escalating",
            task_state=remediation.state if remediation else None,
        )
        return NODE_ESCALATE

    def route_after_health(self, state: IncidentState) -> str:
        if not any(h.status == "confirmed" for h in state["hypotheses"]):
            # check_health refuted the hypothesis we acted on: the fix didn't work.
            return self._replan_or_escalate(state)
        return NODE_SAVE
