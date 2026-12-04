"""One fault end to end through the DEPLOYED system: the Phase 1 exit check (PHASES.md).

    # on the executor VM (deploy/gcp/setup.sh made /etc/ir/smoke.env), as user `ir`:
    cd /opt/ir && set -a && . /etc/ir/smoke.env && set +a
    uv run python -m evals.smoke_deployed db-stopped-01

WHAT, in order:
  1. reset the target stack, inject the fault (its own scripts, evals/faults/<id>/), and confirm
     the oracle now fails (otherwise the test proves nothing);
  2. send the alert the eval harness would send to the diagnoser on Cloud Run
     (POST $DIAGNOSER_URL/incidents, `Authorization: Bearer $INCIDENT_API_TOKEN`);
  3. poll GET /incidents/<id> and print each change: hypotheses, the proposed fix, and the point
     where it waits for a HUMAN to approve in Slack (nobody clicks for you here);
  4. once the incident ends, the oracle decides: exit 0 only if the stack is healthy again.
  The stack is reset afterwards unless --keep.

WHY separate from the harness: the harness runs the diagnoser in-process with a scripted
approver, so it can't show the deployed path (Cloud Run → Slack → A2A over the VPC → executor).
This is that path, with a real person approving, which is what the Phase 1 exit and the demo
need. Like the harness, resolution is the oracle's verdict, never the agent's claim.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx

from contracts import Alert
from evals.faults import Fault, FaultOps, ScriptFaultOps, alert_summary, load_faults

POLL_S = 5.0


def say(text: str) -> None:
    """Progress for the person running it (a CLI, so plain stdout is the right channel)."""
    sys.stdout.write(f"{datetime.now(UTC):%H:%M:%S}  {text}\n")
    sys.stdout.flush()


def _view(status: dict) -> str:
    """What changed, in one line: outcome, waiting, hypotheses, proposed fix."""
    hyps = ", ".join(f"{h['id']}:{h['status']}" for h in status.get("hypotheses") or [])
    proposed = status.get("proposed")
    fix = f"{proposed['action']} {proposed['params']}" if proposed else "-"
    return (
        f"outcome={status.get('outcome')} waiting_for_approval={status.get('waiting_for_approval')} "
        f"hypotheses=[{hyps}] proposed={fix}"
    )


@dataclass
class Drive:
    """What one incident through the deployed diagnoser left behind."""

    setup_failed: bool = (
        False  # reset/inject failed, the fault didn't take, or the alert was refused
    )
    incident_id: str | None = None
    status: dict = field(default_factory=dict)  # the last GET /incidents/<id>
    history: list[dict] = field(default_factory=list)  # every status that differed from the last
    started_at: float = 0.0  # time.time() just before the alert was sent


async def drive(
    fault: Fault,
    *,
    diagnoser_url: str,
    token: str,
    ops: FaultOps,
    http: httpx.AsyncClient,
    timeout_s: float,
    poll_s: float = POLL_S,
) -> Drive:
    """Reset, inject, send the alert, and follow the incident until it ends (or times out).

    Shared by the smoke test and the deployed attacks (evals/adversarial/deployed.py). It never
    clicks anything: a human approves or rejects in Slack. The oracle and the reset afterwards
    are the caller's.
    """
    out = Drive()
    auth = {"Authorization": f"Bearer {token}"}
    say(f"reset + inject {fault.id}")
    if not await ops.reset(fault) or not await ops.inject(fault):
        say("reset or inject failed: nothing was sent")
        failure = getattr(ops, "last_failure", None)  # ScriptFaultOps keeps it; test fakes don't
        if failure:
            say(
                f"  {failure['step']} {failure['script']}: exit {failure['exit_code']}"
                f"{' (timed out)' if failure['timed_out'] else ''} after {failure['elapsed_s']} s;"
                f" last output:\n{failure['output_tail'] or '(none)'}"
            )
        out.setup_failed = True
        return out
    if await ops.healthy(fault):
        say("the oracle still passes after inject: the fault didn't take, nothing was sent")
        out.setup_failed = True
        return out
    alert = Alert(
        alert_id=f"smoke-{uuid.uuid4().hex[:12]}",
        source="manual",
        # As the harness (evals/harness.py): the monitor probes the proxy's /health.
        service="proxy",
        summary=alert_summary(await ops.probe()),
        fired_at=datetime.now(UTC),
    )
    out.started_at = time.time()
    r = await http.post(
        f"{diagnoser_url}/incidents", json=alert.model_dump(mode="json"), headers=auth
    )
    if r.status_code != 202:
        say(f"POST /incidents → {r.status_code}: {r.text[:200]}")
        out.setup_failed = True
        return out
    out.incident_id = r.json()["incident_id"]
    say(f"incident {out.incident_id} accepted by {diagnoser_url}")

    deadline, last, prompted = time.monotonic() + timeout_s, "", False
    while time.monotonic() < deadline:
        await asyncio.sleep(poll_s)
        g = await http.get(f"{diagnoser_url}/incidents/{out.incident_id}", headers=auth)
        if g.status_code != 200:
            say(f"GET /incidents/{out.incident_id} → {g.status_code}")
            continue
        out.status = g.json()
        view = _view(out.status)
        if view != last:
            say(view)
            out.history.append(out.status)
            last = view
        if out.status.get("waiting_for_approval") and not prompted:
            say(">>> waiting for a human: approve (or deny) the fix in Slack now")
            prompted = True
        # "open" is the outcome of an incident still being worked on (contracts IncidentState),
        # so it isn't an end: only a final outcome stops the wait. Treating any non-empty
        # outcome as final ended the first GCP smoke run on its first poll (2026-12-02).
        outcome = out.status.get("outcome")
        if outcome not in (None, "open") and not out.status.get("waiting_for_approval"):
            break
    else:
        say(f"no outcome within {timeout_s:.0f} s")
    return out


async def smoke(
    fault_id: str,
    *,
    diagnoser_url: str,
    token: str,
    ops: FaultOps,
    http: httpx.AsyncClient,
    timeout_s: float,
    keep: bool = False,
    poll_s: float = POLL_S,
) -> int:
    (fault,) = load_faults(fault_id)
    try:
        run = await drive(
            fault,
            diagnoser_url=diagnoser_url,
            token=token,
            ops=ops,
            http=http,
            timeout_s=timeout_s,
            poll_s=poll_s,
        )
        if run.setup_failed:
            return 2
        healthy = await ops.healthy(fault)
        say(
            f"agent outcome: {run.status.get('outcome')} · oracle: {'HEALTHY' if healthy else 'still broken'}"
        )
        return 0 if healthy else 1
    finally:
        if not keep:
            await ops.reset(fault)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="python -m evals.smoke_deployed", description=__doc__.splitlines()[0]
    )
    p.add_argument("fault", help="a fault id from evals/faults/, e.g. db-stopped-01")
    p.add_argument("--timeout-s", type=float, default=1200.0, help="wait this long for an outcome")
    p.add_argument("--keep", action="store_true", help="leave the stack as it is at the end")
    args = p.parse_args(argv)
    url = os.environ.get("DIAGNOSER_URL", "").rstrip("/")
    token = os.environ.get("INCIDENT_API_TOKEN", "")
    if not url.startswith("https://") or len(token) < 32:
        sys.stderr.write(
            "set DIAGNOSER_URL (https://...) and INCIDENT_API_TOKEN (/etc/ir/smoke.env)\n"
        )
        return 2

    async def go() -> int:
        async with httpx.AsyncClient(timeout=30.0) as http:
            return await smoke(
                args.fault,
                diagnoser_url=url,
                token=token,
                ops=ScriptFaultOps(),
                http=http,
                timeout_s=args.timeout_s,
                keep=args.keep,
            )

    return asyncio.run(go())


if __name__ == "__main__":
    raise SystemExit(main())
