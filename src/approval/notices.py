"""Telling people in Slack when an incident ends without a fix, or a request dies (#111).

WHAT: `SlackNotifier` is the one place the diagnoser tells humans what happened after the approval
      message went out:
        * `notice(kind, ...)`  a new message in the approval channel: an incident escalated or hit
                               a budget cap, a run crashed, alerts are being refused by the daily
                               token cap, a click couldn't be processed, an approval message
                               couldn't be posted.
        * `close_approval(...)` replaces the approval message's buttons with what happened
                               ("Approved by @x → resolved", "Expired → escalated"), so the message
                               itself is the record and nobody clicks a dead button.
        * `tell_clicker(...)`  an ephemeral reply (only the clicker sees it) when a click was
                               ignored: not on the approver list, already decided, a newer proposal
                               replaced it, or too late.
WHY one class: every Slack failure here is logged and swallowed (`_safely`), the same way
      `_notify_if_paused` treats a failed approval post. A notice must never change an incident's
      outcome or crash the background task that sends it.
SAFETY of the text: only our own fixed strings, the incident/action ids (validated identifiers),
      reason codes this codebase defines, catalog action names, numbers, and Slack user ids
      (validated, shown as <@U…> mentions). Never LLM text and never alert text: those could carry
      an attacker's words (INTERFACES §4.2). LLM text still appears only in the original approval
      message, as plain_text (approval/messages.py).
LIMITS: which message to update is remembered in memory per process (`_posted`). After a restart
      an expiry from the sweep or a poll can't update the old message; it still posts the
      escalation notice, and a later click updates the message from the click's own channel/ts.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date
from typing import Any

from approval.messages import APPROVAL_BLOCK_ID, approval_message
from approval.slack_client import SlackPoster
from config import Settings
from contracts import ProposedAction
from obs.logging import get_logger

log = get_logger(__name__)

# Slack ids as Slack issues them. Anything else is not used (no mention, no update target).
_USER_ID = re.compile(r"^[UW][A-Z0-9]{2,30}$")
_CHANNEL_ID = re.compile(r"^[CDG][A-Z0-9]{2,30}$")
_MESSAGE_TS = re.compile(r"^\d{1,12}\.\d{1,9}$")


def valid_user_id(value: Any) -> str | None:
    return value if isinstance(value, str) and _USER_ID.match(value) else None


def valid_channel_id(value: Any) -> str | None:
    return value if isinstance(value, str) and _CHANNEL_ID.match(value) else None


def valid_message_ts(value: Any) -> str | None:
    return value if isinstance(value, str) and _MESSAGE_TS.match(value) else None


@dataclass(frozen=True)
class MessageRef:
    """Where a posted approval message is: enough for chat.update."""

    channel: str
    ts: str


# ---------------------------------------------------------------------------------------------
# Wording. Reason codes come from diagnoser/nodes.py (ESCALATION_REASONS), diagnoser/budget.py
# (budget_exceeded_reason) and approval/handler.py (ignored-click reasons).
# ---------------------------------------------------------------------------------------------

ESCALATION_TEXT = {
    "approval_expired": "Nobody approved or rejected the proposed fix in time.",
    "fix_not_applied": "A fix was approved, but the executor did not apply it.",
    "no_valid_proposal": "The agent confirmed a cause but couldn't propose a valid fix.",
    "out_of_replans": "Every hypothesis was refuted and no replans are left.",
    "no_hypotheses": "The agent had no hypothesis left to test.",
    "unknown": "The agent stopped without a fix.",
}

BUDGET_TEXT = {
    "max_iterations": "the iteration cap (MAX_ITERATIONS)",
    "max_tool_calls": "the tool-call cap (MAX_TOOL_CALLS)",
    "max_tokens": "the per-incident token cap (MAX_TOKENS_PER_INCIDENT)",
    "max_wall_clock": "the wall-clock cap (MAX_WALL_CLOCK_S)",
}

IGNORED_CLICK_TEXT = {
    "approver_not_allowed": "You're not on the approver list (APPROVER_ALLOWLIST), so your click "
    "wasn't counted. The fix is still waiting for an approver.",
    "not_waiting_for_approval": "This incident isn't waiting for a decision any more (already "
    "decided, expired or finished). Your click changed nothing.",
    "stale_action_id": "A newer fix replaced this proposal. Your click changed nothing; decide "
    "on the newest approval message.",
    "approval_expired": "Too late: this approval expired, so the incident was escalated. Your "
    "click changed nothing.",
}

# kind -> (header, opening line). Every notice also names the incident.
NOTICE_KINDS = {
    "escalated": ("Incident escalated: needs a person", "The agent handed this incident over."),
    "budget_exceeded": (
        "Incident stopped: budget cap hit",
        "The agent stopped before finding a fix.",
    ),
    "run_failed": (
        "Incident run failed",
        "The diagnosis crashed. The incident is left where it stopped; see the diagnoser logs.",
    ),
    "approval_not_posted": (
        "Approval request could not be posted",
        "A fix is waiting for approval, but its approval message didn't reach Slack. It will "
        "expire and escalate unless someone acts.",
    ),
    "token_cap_reached": (
        "New alerts refused: daily token cap reached",
        "The diagnoser is refusing new incidents (HTTP 429) until the next UTC day "
        "(MAX_TOKENS_PER_DAY). Shown once per day.",
    ),
    "resume_failed": (
        "An approval click could not be processed",
        "Processing a click failed after Slack got its reply. See the diagnoser logs; the "
        "incident may still be waiting.",
    ),
}


def _plain(text: str) -> dict[str, Any]:
    return {"type": "plain_text", "text": text or " ", "emoji": False}


def notice_message(kind: str, incident_id: str | None, detail: str) -> dict[str, Any]:
    """chat.postMessage arguments (minus channel) for one notice. All parts are our own text."""
    header, opening = NOTICE_KINDS[kind]
    lines = [opening]
    if detail:
        lines.append(detail)
    if incident_id:
        lines.append(f"Incident: {incident_id}")
    return {
        "text": f"{header}" + (f" (incident {incident_id})" if incident_id else ""),
        "blocks": [
            {"type": "header", "text": _plain(header)},
            {"type": "section", "text": _plain("\n".join(lines))},
        ],
    }


def closed_approval_message(
    incident_id: str, proposed: ProposedAction | None, status: str
) -> dict[str, Any]:
    """The approval message with its buttons replaced by `status` (chat.update arguments).

    With the proposal (from the checkpoint) the details stay as they were; without it (a click on
    an older, replaced proposal) only the status is shown. `status` is mrkdwn built here, from
    fixed words and validated ids only.
    """
    if proposed is not None:
        original = approval_message(incident_id, proposed)
        blocks = [b for b in original["blocks"] if b.get("block_id") != APPROVAL_BLOCK_ID]
        text = f"{proposed.action} for incident {incident_id}: decided"
    else:
        blocks = [{"type": "section", "text": _plain(f"Incident: {incident_id}")}]
        text = f"Incident {incident_id}: proposal closed"
    blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": status}]})
    return {"text": text, "blocks": blocks}


def mention(user_id: str | None) -> str:
    """A Slack mention for a validated user id, or a neutral word."""
    valid = valid_user_id(user_id)
    return f"<@{valid}>" if valid else "someone"


# ---------------------------------------------------------------------------------------------
# The notifier
# ---------------------------------------------------------------------------------------------


class SlackNotifier:
    """Posts notices and closes approval messages. No method ever raises."""

    def __init__(self, poster: SlackPoster, settings: Settings, today: Callable[[], date]) -> None:
        self.poster = poster
        self.settings = settings
        self.today = today
        # incident_id -> where its newest approval message is (this process only; see LIMITS).
        self._posted: dict[str, MessageRef] = {}
        self._token_cap_noticed_on: date | None = None

    async def _safely(self, what: str, call: Callable[[], Awaitable[Any]], **context: Any) -> bool:
        """Run one Slack call; log and swallow any failure. True if it went through."""
        try:
            await call()
        except Exception as exc:  # noqa: BLE001 — a notice must never break an incident
            log.error(
                "slack notice failed",
                extra={"what": what, "error": type(exc).__name__, "detail": str(exc)[:200]}
                | context,
            )
            return False
        return True

    # -- approval messages -------------------------------------------------------------------

    def remember_approval(self, incident_id: str, ts: str | None) -> None:
        """Record where an incident's approval message went (the ts chat.postMessage returned)."""
        channel = valid_channel_id(self.settings.slack_channel_id)
        if channel and valid_message_ts(ts):
            self._posted[incident_id] = MessageRef(channel, ts)

    def where(self, incident_id: str, ref: MessageRef | None = None) -> MessageRef | None:
        """The message to update: the click's own (if given), else the one this process posted."""
        return ref or self._posted.get(incident_id)

    async def close_approval(
        self,
        incident_id: str,
        status: str,
        proposed: ProposedAction | None = None,
        ref: MessageRef | None = None,
    ) -> bool:
        """Replace an approval message's buttons with `status`. False if it couldn't be."""
        target = self.where(incident_id, ref)
        update = getattr(self.poster, "update_message", None)
        if target is None or update is None:
            log.info(
                "approval message not updated",
                extra={
                    "incident_id": incident_id,
                    "why": "message unknown" if target is None else "poster can't update",
                },
            )
            return False
        message = closed_approval_message(incident_id, proposed, status)
        return await self._safely(
            "close_approval",
            lambda: update(target.channel, target.ts, message),
            incident_id=incident_id,
        )

    async def tell_clicker(self, channel: str | None, user: str | None, reason: str) -> bool:
        """An ephemeral reply to someone whose click was ignored. False if not sent."""
        text = IGNORED_CLICK_TEXT.get(reason)
        ephemeral = getattr(self.poster, "post_ephemeral", None)
        channel, user = valid_channel_id(channel), valid_user_id(user)
        if text is None or ephemeral is None or channel is None or user is None:
            return False
        message = {"text": text, "blocks": [{"type": "section", "text": _plain(text)}]}
        return await self._safely(
            "tell_clicker", lambda: ephemeral(channel, user, message), reason=reason
        )

    # -- notices -----------------------------------------------------------------------------

    async def notice(self, kind: str, incident_id: str | None = None, detail: str = "") -> bool:
        """Post one notice to the approval channel. False if it couldn't be posted."""
        channel = self.settings.slack_channel_id
        if not channel:
            log.error("slack notice failed", extra={"what": kind, "error": "no_channel"})
            return False
        message = notice_message(kind, incident_id, detail)
        sent = await self._safely(
            kind, lambda: self.poster.post_message(channel, message), incident_id=incident_id
        )
        if sent:
            log.info("slack notice posted", extra={"kind": kind, "incident_id": incident_id})
        return sent

    async def escalated(self, incident_id: str, reason: str) -> bool:
        text = ESCALATION_TEXT.get(reason, ESCALATION_TEXT["unknown"])
        if reason == "approval_expired":
            text += f" (APPROVAL_TTL_S = {self.settings.approval_ttl_s} s)"
        return await self.notice("escalated", incident_id, text)

    async def budget_exceeded(self, incident_id: str, reason: str | None) -> bool:
        cap = BUDGET_TEXT.get(reason or "", "a budget cap")
        return await self.notice("budget_exceeded", incident_id, f"It hit {cap}.")

    async def token_cap_reached(self, used: int, cap: int) -> bool:
        """Once per UTC day: a refused alert after the first says nothing new.

        The day is marked only once a notice went through (Om, #112 review): if Slack is down at
        the first refusal, the next refused alert tries again instead of staying silent all day.
        Two refusals racing over the same post could both send one; harmless.
        """
        today = self.today()
        if self._token_cap_noticed_on == today:
            return False
        detail = f"Tokens used today: {used:,} of {cap:,}."
        sent = await self.notice("token_cap_reached", None, detail)
        if sent:
            self._token_cap_noticed_on = today
        return sent
