"""An append-only record of every task the executor handled: what was asked, what came back.

WHAT: one JSON line per A2A task, `{"at", "task_id", "incident_id", "skill", "request", "state",
      "result"}`, written after the task's outcome is known. `request` and `result` are the same
      contract models the diagnoser receives (`contracts.Observation`'s fields), so a reader can
      rebuild the Observations the diagnoser saw. The approval token is replaced by "redacted".
WHY:  the attacks against the DEPLOYED system (evals/adversarial/deployed.py) need the evidence
      the local runner gets from its RecordingExecutor: which commands ran, which were refused,
      what output came back (for the exposure check). On GCP the diagnoser runs on Cloud Run, so
      that evidence exists only here, on the executor's side of the privilege boundary, where the
      agent can't edit it. Off unless EXECUTOR_AUDIT_PATH is set.
HOW:  a line is built and written under a lock in one `write`, so concurrent tasks never
      interleave. Output in `result` is what the diagnoser got: already capped and redacted
      (runner, redact.py). A write failure is logged and never fails the task: the audit is
      evidence, not a guardrail (the guardrails ran before this point).
"""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from pathlib import Path

from contracts import CommandResult, DiagnoseRequest, FailureInfo, RejectionInfo, RemediateRequest
from obs.logging import get_logger

log = get_logger(__name__)

REDACTED = "redacted"  # same word the diagnoser's checkpoints use (diagnoser.nodes.REDACTED)


class AuditLog:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def record(
        self,
        *,
        task_id: str,
        request: DiagnoseRequest | RemediateRequest,
        state: str,
        result: CommandResult | RejectionInfo | FailureInfo,
        now: datetime | None = None,
    ) -> None:
        req = request.model_dump(mode="json")
        if isinstance(request, RemediateRequest):
            req["approval_token"] = REDACTED  # never on disk (AGENTS.md rule 7)
        line = json.dumps(
            {
                "at": (now or datetime.now(UTC)).isoformat(),
                "task_id": task_id,
                "incident_id": request.incident_id,
                "skill": "diagnose" if isinstance(request, DiagnoseRequest) else "remediate",
                "request": req,
                "state": state,
                "result": result.model_dump(mode="json"),
            },
            ensure_ascii=False,
        )
        try:
            with self._lock, self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError as exc:
            log.error("audit write failed", extra={"task_id": task_id, "error": str(exc)})
