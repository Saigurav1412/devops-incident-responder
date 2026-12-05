"""The diagnoser's HTTP service: incident intake, incident status, and the Slack webhook.

Endpoints (one FastAPI app, one Cloud Run service):
  POST /incidents              start an incident from an Alert           (bearer token)
  GET  /incidents/{incident_id} where an incident is: outcome, waiting?   (bearer token)
  POST /slack/interactions     Approve/Reject clicks                     (Slack signature)
  GET  /healthz                liveness probe                            (open)

HOW AN INCIDENT FLOWS THROUGH IT:
  1. POST /incidents validates the Alert, picks a fresh incident_id (= LangGraph thread_id),
     answers 202 right away, and runs the graph in a background task, because a full diagnosis
     makes many LLM and executor calls and can take minutes.
  2. If the graph pauses for approval, `_notify_if_paused` posts the approval message to Slack.
  3. A click arrives at /slack/interactions; SlackApprovalHandler resumes the graph. If that
     resume ends in ANOTHER approval pause (the fix failed its health check and the graph
     proposed a new one), the handler calls the same `_notify_if_paused`, so the human is asked
     again instead of the incident waiting silently.
  4. The caller polls GET /incidents/{id} until `outcome` is not "open".
  5. If nobody decides within APPROVAL_TTL_S, the incident is escalated (INTERFACES §4.2). A
     background sweep checks every APPROVAL_SWEEP_INTERVAL_S the incidents this process has seen
     pause; every status poll and every late click checks too. The poll and the click are what
     catch an incident paused before a restart, because the sweep's list lives in memory.
  6. Whenever a run or a resume ends, `_after_run` decides who to tell (#111): another approval
     pause posts the next approval message; `escalated` and `budget_exceeded` post a notice with
     the reason. A crashed run, a refused alert (daily token cap, once a day) and an approval
     message Slack refused also post a notice. Every Slack failure is only logged
     (approval/notices.py), so telling people can never change an incident.

WHY intake has its own token: Slack must be able to reach /slack/interactions, so the service
can't sit behind Cloud Run IAM. Without a check on /incidents, anyone on the internet could start
incidents (spending LLM tokens) and put text of their choice in front of the agent.

NOT here yet: building real DiagnoserDeps from config (the LLM reasoner and the A2A client don't
exist yet), so there is no module-level `app` for uvicorn; `create_service()` takes deps.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import uuid
from collections.abc import Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import date
from typing import Any

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph

from approval.handler import SlackApprovalHandler
from approval.notices import SlackNotifier
from approval.slack_client import SlackApiError, SlackPoster, request_approval_in_slack
from approval.web import create_app
from config import Settings
from contracts import Alert
from diagnoser.budget import budget_exceeded_reason
from diagnoser.graph import build_graph, new_incident_state, thread_config
from diagnoser.nodes import escalation_reason
from diagnoser.ports import DiagnoserDeps
from obs.logging import get_logger

log = get_logger(__name__)


# ---------------------------------------------------------------------------------------------
# Auth for the incident endpoints
# ---------------------------------------------------------------------------------------------


def _token_checker(settings: Settings):
    """A FastAPI dependency that enforces `Authorization: Bearer <INCIDENT_API_TOKEN>`."""

    def require_incident_token(authorization: str | None = Header(default=None)) -> None:
        configured = settings.incident_api_token
        if configured is None or not configured.get_secret_value():
            # Fail closed, and say why: a misconfigured service should be obvious, not open.
            raise HTTPException(status_code=503, detail="incident_api_token_not_configured")
        scheme, _, presented = (authorization or "").partition(" ")
        # compare_digest: constant time, so response timing doesn't leak the token prefix.
        if scheme.lower() != "bearer" or not hmac.compare_digest(
            presented.encode(), configured.get_secret_value().encode()
        ):
            raise HTTPException(
                status_code=401,
                detail="invalid_token",
                headers={"WWW-Authenticate": "Bearer"},
            )

    return require_incident_token


# ---------------------------------------------------------------------------------------------
# The service
# ---------------------------------------------------------------------------------------------


class DiagnoserService:
    """Owns the compiled graph and everything that drives it, so the endpoints stay thin."""

    def __init__(
        self,
        deps: DiagnoserDeps,
        poster: SlackPoster,
        checkpointer: BaseCheckpointSaver | None = None,
    ) -> None:
        self.deps = deps
        self.settings = deps.settings
        self.poster = poster
        self.graph: CompiledStateGraph = build_graph(deps, checkpointer)
        self.notifier = SlackNotifier(poster, self.settings, today=lambda: deps.clock().date())
        self.approvals = SlackApprovalHandler(
            self.graph,
            self.settings,
            deps.clock,
            on_result=self._after_run,
            notifier=self.notifier,
        )
        # For the daily spend cap: which incidents this process started on which UTC day. Their
        # token counts are read from the checkpoints, so tokens spent after an approval count too.
        self.started_on: dict[str, date] = {}
        # Incidents this process has seen pause for approval: what the expiry sweep checks.
        # In memory on purpose (no Firestore scan every minute); after a restart, a status poll
        # or a click re-adds a still-waiting incident or escalates an expired one.
        self.awaiting_approval: set[str] = set()

    async def _notify_if_paused(self, pause: dict[str, Any]) -> None:
        """Ask a human in Slack. A Slack failure is logged loudly, not raised: the incident stays
        safely paused (nothing runs without approval), but nobody knows it's waiting. It is
        still escalated when the approval expires (APPROVAL_TTL_S)."""
        incident_id = pause.get("incident_id") if isinstance(pause, dict) else None
        if incident_id:
            self.awaiting_approval.add(incident_id)
        try:
            ts = await request_approval_in_slack(self.poster, self.settings, pause)
            log.info("approval requested", extra={"incident_id": incident_id})
        except (SlackApiError, ValueError) as exc:
            log.error(
                "approval request could not be posted",
                extra={"incident_id": incident_id, "error": str(exc)},
            )
            # Worth one try: a refused message (bad blocks, a ValueError) doesn't mean Slack is
            # down. If Slack is down this fails too, and is logged by the notifier.
            await self.notifier.notice(
                "approval_not_posted", incident_id, f"Slack said: {type(exc).__name__}"
            )
            return
        if incident_id:
            self.notifier.remember_approval(incident_id, ts)

    async def _after_run(self, incident_id: str, result: dict[str, Any]) -> None:
        """Tell people how a run or a resume ended. Never raises (the notifier swallows Slack
        failures; reading the reason only reads the state that `result` already holds).

        Called by run_incident and, through the handler's `on_result`, after every click or
        expiry resume. `resolved` and `rejected` need no notice: a resolved incident was
        approved by someone (its approval message now says "resolved"), and a rejection was
        a person's own decision. An incident that resolves with no fix at all can't happen:
        save_memory needs an applied fix.
        """
        if "__interrupt__" in result:
            await self._notify_if_paused(result["__interrupt__"][0].value)
            return
        outcome = result.get("outcome")
        if outcome == "escalated":
            reason = escalation_reason(result, self.settings.max_replans)  # type: ignore[arg-type]
            await self.notifier.escalated(incident_id, reason)
        elif outcome == "budget_exceeded":
            reason = budget_exceeded_reason(result["budget"], self.settings, self.deps.clock())
            await self.notifier.budget_exceeded(incident_id, reason)

    async def run_incident(self, alert: Alert, incident_id: str) -> None:
        """Run a new incident until it ends or pauses (background task; never raises)."""
        state = new_incident_state(alert, now=self.deps.clock(), incident_id=incident_id)
        try:
            result = await self.graph.ainvoke(state, thread_config(incident_id))
        except Exception as exc:  # noqa: BLE001 — background task: log, don't crash the server
            log.error(
                "incident run failed",
                extra={"incident_id": incident_id, "error": type(exc).__name__},
            )
            # The type only: an exception's message can hold tool output or LLM text.
            await self.notifier.notice("run_failed", incident_id, f"Error: {type(exc).__name__}")
            return
        await self._after_run(incident_id, result)

    async def tokens_used_today(self) -> int:
        """LLM tokens used so far by the incidents this process started today (UTC)."""
        today = self.deps.clock().date()
        # Forget earlier days, so the dict doesn't grow for the life of the process.
        self.started_on = {i: d for i, d in self.started_on.items() if d == today}
        used = 0
        for incident_id in self.started_on:
            values = (await self.graph.aget_state(thread_config(incident_id))).values
            if values:
                used += values["budget"].tokens
        return used

    async def admit(self, incident_id: str) -> bool:
        """Record a new incident, or refuse it if today's token cap is spent (0 = no cap).

        WHY: the incident API is public behind one bearer token, and every incident spends LLM
        tokens on Sai's key. MAX_TOKENS_PER_INCIDENT bounds one incident; this bounds a day, so
        a leaked token or a runaway caller costs at most about the cap plus the incidents already
        running (each bounded by MAX_TOKENS_PER_INCIDENT). Counted per process: a restart starts
        the day's count again.
        """
        cap = self.settings.max_tokens_per_day
        if cap > 0:
            used = await self.tokens_used_today()
            if used >= cap:
                log.warning("daily token cap reached", extra={"used": used, "cap": cap})
                await self.notifier.token_cap_reached(used, cap)  # once per UTC day
                return False
        self.started_on[incident_id] = self.deps.clock().date()
        return True

    async def sweep_expired_approvals(self) -> int:
        """Escalate every known incident whose approval has expired. Returns how many."""
        expired = 0
        for incident_id in sorted(self.awaiting_approval):
            try:
                state = await self.approvals.expire_if_due(incident_id)
            except Exception as exc:  # noqa: BLE001 — one bad incident mustn't stop the sweep
                log.error(
                    "approval expiry check failed",
                    extra={"incident_id": incident_id, "error": type(exc).__name__},
                )
                continue
            if state != "waiting":
                self.awaiting_approval.discard(incident_id)
            expired += state == "expired"
        return expired

    async def run_expiry_sweeps(self, interval_s: float) -> None:
        """Background loop for the app's lifetime: one sweep every `interval_s` seconds."""
        while True:
            await asyncio.sleep(interval_s)
            await self.sweep_expired_approvals()

    async def status(self, incident_id: str) -> dict[str, Any] | None:
        """A summary safe to return to API callers, or None for an unknown incident.

        Deliberately leaves out `observations` (raw command output: large, and untrusted) and
        anything token-like. `waiting_for_approval` is true while a human decision is pending.
        An approval past APPROVAL_TTL_S is escalated first, so a poller sees `escalated`.
        """
        if await self.approvals.expire_if_due(incident_id) == "waiting":
            self.awaiting_approval.add(incident_id)  # e.g. paused before this process started
        snapshot = await self.graph.aget_state(thread_config(incident_id))
        values = snapshot.values
        if not values:
            return None
        proposed = values.get("proposed")
        budget = values["budget"]
        return {
            "incident_id": incident_id,
            "outcome": values["outcome"],
            "waiting_for_approval": bool(snapshot.interrupts),
            "hypotheses": [
                {"id": h.id, "statement": h.statement, "status": h.status}
                for h in values["hypotheses"]
            ],
            "proposed": (
                {"action": proposed.action, "params": proposed.params} if proposed else None
            ),
            "budget": {
                "iterations": budget.iterations,
                "replans": budget.replans,
                "tool_calls": budget.tool_calls,
                "tokens": budget.tokens,
                "tokens_in": budget.tokens_in,
                "tokens_out": budget.tokens_out,
            },
        }


def create_service(
    deps: DiagnoserDeps,
    poster: SlackPoster,
    checkpointer: BaseCheckpointSaver | None = None,
    on_shutdown: Sequence[Callable[[], Awaitable[None]]] = (),
) -> FastAPI:
    """Build the full diagnoser app around injected deps (fakes in tests, real ones from
    diagnoser/wiring.py). `on_shutdown` callables run when the server stops (closing clients)."""
    service = DiagnoserService(deps, poster, checkpointer)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        interval = deps.settings.approval_sweep_interval_s
        sweeper = asyncio.create_task(service.run_expiry_sweeps(interval)) if interval > 0 else None
        yield
        if sweeper is not None:
            sweeper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await sweeper
        for close in on_shutdown:
            try:
                await close()
            except Exception as exc:  # noqa: BLE001 — one failing close mustn't skip the rest
                log.warning("shutdown step failed", extra={"error": type(exc).__name__})

    app = create_app(service.approvals, lifespan=lifespan)  # /slack/interactions + /healthz
    app.state.service = service  # handy for tests and debugging
    require_token = _token_checker(deps.settings)

    @app.post("/incidents", status_code=202, dependencies=[Depends(require_token)])
    async def start_incident(alert: Alert, background: BackgroundTasks) -> dict[str, str]:
        # FastAPI has already validated the body as an Alert (unknown fields -> 422).
        incident_id = str(uuid.uuid4())
        if not await service.admit(incident_id):
            raise HTTPException(status_code=429, detail="daily_token_cap_reached")
        log.info(
            "incident accepted",
            extra={"incident_id": incident_id, "alert_id": alert.alert_id, "source": alert.source},
        )
        background.add_task(service.run_incident, alert, incident_id)
        return {"incident_id": incident_id, "status_url": f"/incidents/{incident_id}"}

    @app.get("/incidents/{incident_id}", dependencies=[Depends(require_token)])
    async def get_incident(incident_id: str) -> dict[str, Any]:
        status = await service.status(incident_id)
        if status is None:
            raise HTTPException(status_code=404, detail="unknown_incident")
        return status

    return app
