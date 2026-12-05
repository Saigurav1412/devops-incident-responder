"""Handle a human's Approve/Reject click from Slack and resume the paused incident.

This is the ONLY place in the system that mints approval tokens (AGENTS.md rule 4,
INTERFACES §4.3). Every check below runs before minting, in this order, and any failure means
"no decision": the graph stays paused and the Slack message stays pending.

  1. Slack signature on the raw body    - the click really came from our Slack app
  2. payload shape                      - a block_actions click on one of our two buttons
  3. approver allowlist                 - this Slack user may approve fixes (fails closed)
  4. incident is paused for approval    - looked up in the graph's checkpoint, not in the click
  5. click is for the CURRENT proposal  - action_id matches (a stale click on an older
                                          proposal can't approve a newer one)
  6. proposal not older than the TTL    - APPROVAL_TTL_S (INTERFACES §4.2). A click on an
                                          expired proposal mints nothing; the incident is
                                          escalated instead (see `expire_if_due`).

Only then: on Approve, mint the token over the action and params FROM THE CHECKPOINTED STATE
(never from text in the click), and resume the graph with Command(resume=ApprovalDecision).

The diagnoser re-checks action_id, allowlist and token presence itself (defense in depth), and
the executor verifies the token against the request it actually receives.

EXPIRY (INTERFACES §4.2): an approval nobody decided within APPROVAL_TTL_S ends the incident as
`escalated`. `expire_if_due` resumes the graph with an "expired" decision (no token, approver
APPROVAL_EXPIRED_BY), which routes to the escalate node. It is called by the diagnoser's
background sweep, by every status poll, and by a click that arrives too late. Expiry can only stop
a fix, never run one.

TELLING PEOPLE (#111): with a `notifier` (approval/notices.py), a decision or an expiry replaces the
approval message's buttons with what happened, and an ignored click gets an ephemeral reply that
only the clicker sees. After any resume, `on_result` gets the graph's result: the service posts the
next approval message, or a notice if the incident ended escalated or over budget.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal
from urllib.parse import parse_qs

from langgraph.graph.state import CompiledStateGraph
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from approval.messages import APPROVE_ACTION, REJECT_ACTION
from approval.notices import (
    MessageRef,
    SlackNotifier,
    mention,
    valid_channel_id,
    valid_message_ts,
)
from approval.slack_signature import SlackSignatureError, verify_slack_request
from config import Settings
from contracts import APPROVAL_EXPIRED_BY, ApprovalDecision, ProposedAction
from contracts.approval_token import mint
from diagnoser.graph import resume_with, thread_config
from diagnoser.nodes import APPROVAL_INTERRUPT_KIND
from obs.logging import get_logger

log = get_logger(__name__)

# Same character rules as contracts' Identifier: these values become a LangGraph thread_id and
# appear in logs, so anything odd is refused before it's used.
_ID = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")


class _ButtonValue(BaseModel):
    """What our buttons carry (messages.button_value). Unknown fields are an error: if someone
    edits the value to smuggle in an action or params, the click is refused, not half-used."""

    model_config = ConfigDict(extra="forbid")
    incident_id: str = _ID
    action_id: str = _ID


@dataclass(frozen=True)
class ApprovalClick:
    """A parsed, not-yet-authorised click."""

    user_id: str
    decision: Literal["approve", "reject"]
    incident_id: str
    action_id: str
    # Where the clicked message is (Slack's `container`), for updating it and for an ephemeral
    # reply. None when the payload doesn't say or the values don't look like Slack ids.
    channel_id: str | None = None
    message_ts: str | None = None

    def message_ref(self) -> MessageRef | None:
        if self.channel_id and self.message_ts:
            return MessageRef(self.channel_id, self.message_ts)
        return None


@dataclass(frozen=True)
class InteractionResult:
    """What happened. The web layer maps `status` to an HTTP response:
    unauthorized -> 401 (not from Slack); ignored / resumed -> 200 (Slack only needs an ack)."""

    status: Literal["unauthorized", "ignored", "resumed"]
    reason: str
    outcome: str | None = None  # the incident outcome after resuming, if it reached one


class MalformedClickError(ValueError):
    """The (correctly signed) payload isn't a click on one of our approval buttons."""


def parse_click(body: bytes) -> ApprovalClick:
    """Parse Slack's interaction body: form-encoded `payload=<json>`. Raises MalformedClickError.

    Only call this AFTER verify_slack_request has accepted the same raw bytes.
    """
    try:
        form = parse_qs(body.decode("utf-8"), strict_parsing=True)
        (raw_payload,) = form["payload"]
        payload = json.loads(raw_payload)
        if payload.get("type") != "block_actions":
            raise MalformedClickError("not_a_block_action")
        (action,) = payload["actions"]  # exactly one button per click
        user_id = payload["user"]["id"]
        action_name = action["action_id"]
        value = _ButtonValue.model_validate_json(action["value"])
    except MalformedClickError:
        raise
    except (KeyError, ValueError, TypeError, UnicodeDecodeError, ValidationError) as exc:
        # ValueError also covers json.JSONDecodeError and the 1-element unpacking above.
        raise MalformedClickError(f"malformed_payload: {type(exc).__name__}") from None

    decisions = {APPROVE_ACTION: "approve", REJECT_ACTION: "reject"}
    if action_name not in decisions or not isinstance(user_id, str):
        raise MalformedClickError("unknown_action")
    # Optional: used only to update the clicked message and reply to the clicker, never to
    # decide anything. Validated as Slack ids, so a value can't be anything else.
    container = payload.get("container")
    container = container if isinstance(container, dict) else {}
    return ApprovalClick(
        user_id=user_id,
        decision=decisions[action_name],
        incident_id=value.incident_id,
        action_id=value.action_id,
        channel_id=valid_channel_id(container.get("channel_id")),
        message_ts=valid_message_ts(container.get("message_ts")),
    )


class SlackApprovalHandler:
    """Turns a Slack click into ApprovalDecision + resumed graph. One instance per process."""

    def __init__(
        self,
        graph: CompiledStateGraph,
        settings: Settings,
        clock: Any,  # Callable[[], datetime]; Any keeps the tests' FakeClock simple
        on_result: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None,
        notifier: SlackNotifier | None = None,
    ) -> None:
        self.graph = graph
        self.settings = settings
        self.clock = clock
        # Called with (incident_id, the graph's result) after every resume, by a click or an
        # expiry. The service uses it to post the NEXT approval message when a resume ends in
        # another approval pause (the fix failed its health check, the graph proposed a new
        # one; without it the incident would wait for an approval nobody was asked for), and a
        # notice when it ended escalated or over budget (#111).
        self.on_result = on_result
        self.notifier = notifier
        # Serialises check-then-resume, so two approvers clicking at the same moment can't both
        # pass check 4 and resume the same incident twice. NOTE: only within one process; with
        # several Cloud Run instances this needs a Firestore transaction (not built yet).
        self._lock = asyncio.Lock()

    async def handle_interaction(self, headers: dict[str, str], body: bytes) -> InteractionResult:
        """Run checks 1-6, mint on approve, resume the graph. Never raises for bad input."""
        secret = self.settings.slack_signing_secret
        try:
            verify_slack_request(
                secret.get_secret_value() if secret else "",
                headers,
                body,
                now=self.clock().timestamp(),
            )
        except SlackSignatureError as exc:
            log.warning("slack request refused", extra={"reason": exc.reason})
            return InteractionResult("unauthorized", exc.reason)

        try:
            click = parse_click(body)
        except MalformedClickError as exc:
            return self._ignored(str(exc))

        if click.user_id not in self.settings.approver_ids:
            # Empty allowlist = nobody may approve (fails closed).
            await self._tell(click, "approver_not_allowed")
            return self._ignored("approver_not_allowed", click)

        expired: tuple[ProposedAction, dict[str, Any]] | None = None
        async with self._lock:
            proposed, problem = await self._pending_proposal(click)
            if problem == "approval_expired":
                # Too late to decide: mint nothing, and escalate so the incident doesn't wait
                # forever for a click that can no longer count.
                expired = await self._escalate_expired(click.incident_id)
            if proposed is not None:
                decision = self._decision(click, proposed)
                log.info(
                    "approval accepted",
                    extra={
                        "incident_id": click.incident_id,
                        "action_id": click.action_id,
                        "decision": decision.decision,
                        "approver": click.user_id,
                    },
                )
                if decision.decision == "approve":
                    # Before the fix runs (it can take a while): nobody else clicks meanwhile.
                    await self._close(
                        click.incident_id,
                        f"Approved by {mention(click.user_id)} · running the fix…",
                        proposed,
                        click.message_ref(),
                    )
                final = await self.graph.ainvoke(
                    resume_with(decision), thread_config(click.incident_id)
                )

        # Outside the lock: Slack calls are slow and don't touch the graph.
        if proposed is None:
            if expired is not None:
                await self._after_expiry(click.incident_id, *expired, ref=click.message_ref())
            elif problem == "stale_action_id" and click.message_ref() is not None:
                # Only the clicked (older) message; the current one stays open.
                await self._close(
                    click.incident_id,
                    "Replaced by a newer proposal: decide on the newest approval message.",
                    None,
                    click.message_ref(),
                )
            await self._tell(click, problem)
            return self._ignored(problem, click)

        verb = "Approved" if decision.decision == "approve" else "Rejected"
        status = f"{verb} by {mention(click.user_id)} · {self._result_words(final)}"
        await self._close(click.incident_id, status, proposed, click.message_ref())
        if self.on_result is not None:
            await self.on_result(click.incident_id, final)
        return InteractionResult("resumed", decision.decision, outcome=final.get("outcome"))

    @staticmethod
    def _result_words(final: dict[str, Any]) -> str:
        """What a resume ended in, for the closed approval message (our own words only)."""
        if "__interrupt__" in final:
            return "the fix didn't heal the service; a new fix is proposed below"
        return {
            "resolved": "fix applied and health check passed: *resolved*",
            "rejected": "no fix run; incident closed as *rejected*",
            "escalated": "*escalated* to a person (see the notice below)",
            "budget_exceeded": "stopped: a budget cap was hit (see the notice below)",
        }.get(final.get("outcome") or "", f"outcome: {final.get('outcome')}")

    async def _close(
        self,
        incident_id: str,
        status: str,
        proposed: ProposedAction | None,
        ref: MessageRef | None,
    ) -> None:
        if self.notifier is not None:
            await self.notifier.close_approval(incident_id, status, proposed, ref)

    async def _tell(self, click: ApprovalClick, reason: str) -> None:
        if self.notifier is not None:
            await self.notifier.tell_clicker(click.channel_id, click.user_id, reason)

    async def _after_expiry(
        self,
        incident_id: str,
        proposed: ProposedAction,
        final: dict[str, Any],
        ref: MessageRef | None = None,
    ) -> None:
        """Close the expired approval message, then let the service post its notice."""
        await self._close(
            incident_id,
            f"Expired: no decision within {self.settings.approval_ttl_s} s · *escalated*",
            proposed,
            ref,
        )
        if self.on_result is not None:
            await self.on_result(incident_id, final)

    async def expire_if_due(self, incident_id: str) -> Literal["expired", "waiting", "not_waiting"]:
        """Escalate `incident_id` if it has waited for approval longer than APPROVAL_TTL_S.

        Returns "expired" (it was escalated now), "waiting" (paused, still within the TTL) or
        "not_waiting" (unknown, running or finished). Safe to call at any time and from several
        places: it takes the same lock as a click, so a click and an expiry can't both resume.
        """
        async with self._lock:
            pause = await self._approval_pause(incident_id)
            if pause is None:
                return "not_waiting"
            if not self._is_expired(pause):
                return "waiting"
            expired = await self._escalate_expired(incident_id, pause)
        if expired is not None:  # outside the lock, like a click's Slack calls
            await self._after_expiry(incident_id, *expired)
        return "expired"

    async def _approval_pause(self, incident_id: str) -> dict[str, Any] | None:
        """The pending approval interrupt's payload, or None if the incident isn't waiting."""
        snapshot = await self.graph.aget_state(thread_config(incident_id))
        # `snapshot.interrupts` lists the interrupts the thread is paused on right now. It is
        # empty for an unknown incident, a running one, and a finished one, so "has a pending
        # interrupt of our kind" is the whole "is it waiting for approval?" check. (Also
        # comparing snapshot.next to request_approval was tried and is redundant: a mutation
        # test removing it changed no result.)
        pause = snapshot.interrupts[0].value if snapshot.interrupts else None
        if not isinstance(pause, dict) or pause.get("kind") != APPROVAL_INTERRUPT_KIND:
            return None
        return pause

    def _is_expired(self, pause: dict[str, Any]) -> bool:
        requested_at = datetime.fromisoformat(pause["requested_at"])
        return self.clock() - requested_at > timedelta(seconds=self.settings.approval_ttl_s)

    async def _escalate_expired(
        self, incident_id: str, pause: dict[str, Any] | None = None
    ) -> tuple[ProposedAction, dict[str, Any]] | None:
        """Resume the paused graph with an "expired" decision. Caller holds the lock.
        Returns (the expired proposal, the graph's result), or None if it wasn't waiting."""
        pause = pause or await self._approval_pause(incident_id)
        if pause is None:
            return None
        proposed = ProposedAction.model_validate(pause["proposed"])
        decision = ApprovalDecision(
            action_id=proposed.action_id,
            decision="expired",
            approver=APPROVAL_EXPIRED_BY,
            decided_at=self.clock(),
        )
        log.warning(
            "approval expired, incident escalated",
            extra={
                "incident_id": incident_id,
                "action_id": proposed.action_id,
                "requested_at": pause["requested_at"],
                "approval_ttl_s": self.settings.approval_ttl_s,
            },
        )
        final = await self.graph.ainvoke(resume_with(decision), thread_config(incident_id))
        return proposed, final

    async def _pending_proposal(self, click: ApprovalClick) -> tuple[ProposedAction | None, str]:
        """Checks 4-6, against the checkpoint. Returns (proposal, "") or (None, reason)."""
        pause = await self._approval_pause(click.incident_id)
        if pause is None:
            return None, "not_waiting_for_approval"

        proposed = ProposedAction.model_validate(pause["proposed"])
        if proposed.action_id != click.action_id:
            return None, "stale_action_id"

        if self._is_expired(pause):
            return None, "approval_expired"
        return proposed, ""

    def _decision(self, click: ApprovalClick, proposed: ProposedAction) -> ApprovalDecision:
        """Build the decision; on approve, mint a token bound to the checkpointed proposal."""
        token = None
        if click.decision == "approve":
            token = mint(
                self.settings.approval_key_bytes(),
                incident_id=click.incident_id,
                action_id=proposed.action_id,
                action=proposed.action,  # from the checkpoint, never from the click
                params=proposed.params,
                ttl_s=self.settings.approval_ttl_s,
                now=self.clock().timestamp(),
            )
        return ApprovalDecision(
            action_id=proposed.action_id,
            decision=click.decision,
            approver=click.user_id,
            decided_at=self.clock(),
            token=token,
        )

    @staticmethod
    def _ignored(reason: str, click: ApprovalClick | None = None) -> InteractionResult:
        extra: dict[str, Any] = {"reason": reason}
        if click:
            extra |= {"incident_id": click.incident_id, "approver": click.user_id}
        log.info("approval click ignored", extra=extra)
        return InteractionResult("ignored", reason)
