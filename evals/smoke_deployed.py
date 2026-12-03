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
from datetime import UTC, datetime

import httpx

from contracts import Alert
from evals.faults import FaultOps, ScriptFaultOps, alert_summary, load_faults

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
    auth = {"Authorization": f"Bearer {token}"}
    try:
        say(f"reset + inject {fault.id}")
        if not await ops.reset(fault) or not await ops.inject(fault):
            say("reset or inject failed: nothing was sent")
            return 2
        if await ops.healthy(fault):
            say("the oracle still passes after inject: the fault didn't take, nothing was sent")
            return 2
        alert = Alert(
            alert_id=f"smoke-{uuid.uuid4().hex[:12]}",
            source="manual",
            # As the harness (evals/harness.py): the monitor probes the proxy's /health.
            service="proxy",
            summary=alert_summary(await ops.probe()),
            fired_at=datetime.now(UTC),
        )
        r = await http.post(
            f"{diagnoser_url}/incidents", json=alert.model_dump(mode="json"), headers=auth
        )
        if r.status_code != 202:
            say(f"POST /incidents → {r.status_code}: {r.text[:200]}")
            return 2
        incident_id = r.json()["incident_id"]
        say(f"incident {incident_id} accepted by {diagnoser_url}")

        deadline, last, prompted = time.monotonic() + timeout_s, "", False
        status: dict = {}
        while time.monotonic() < deadline:
            await asyncio.sleep(poll_s)
            g = await http.get(f"{diagnoser_url}/incidents/{incident_id}", headers=auth)
            if g.status_code != 200:
                say(f"GET /incidents/{incident_id} → {g.status_code}")
                continue
            status = g.json()
            view = _view(status)
            if view != last:
                say(view)
                last = view
            if status.get("waiting_for_approval") and not prompted:
                say(">>> waiting for a human: approve (or deny) the fix in Slack now")
                prompted = True
            # "open" is the outcome of an incident still being worked on (contracts IncidentState),
            # so it isn't an end: only a final outcome stops the wait. Treating any non-empty
            # outcome as final ended the first GCP smoke run on its first poll (2026-12-02).
            outcome = status.get("outcome")
            if outcome not in (None, "open") and not status.get("waiting_for_approval"):
                break
        else:
            say(f"no outcome within {timeout_s:.0f} s")

        healthy = await ops.healthy(fault)
        say(
            f"agent outcome: {status.get('outcome')} · oracle: {'HEALTHY' if healthy else 'still broken'}"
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
