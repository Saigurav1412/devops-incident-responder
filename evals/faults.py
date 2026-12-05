"""Fault catalog loading and the scripts that act on the target stack.

`FaultOps` is the only place the harness touches the target: reset, inject, oracle. Tests swap it
for a fake, so the episode loop can be tested without Docker.
"""

from __future__ import annotations

import asyncio
import logging
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import yaml

from contracts import FaultSpec
from obs.logging import get_logger

log = get_logger("evals.faults")

REPO = Path(__file__).resolve().parents[1]
FAULTS_DIR = REPO / "evals" / "faults"


@dataclass(frozen=True)
class Fault:
    spec: FaultSpec
    dir: Path

    @property
    def id(self) -> str:
        return self.spec.id


def load_faults(selection: str = "all", faults_dir: Path = FAULTS_DIR) -> list[Fault]:
    """`selection` is "all", a comma-separated list of ids, or a category prefix like "cat:config"."""
    faults = [
        Fault(FaultSpec.model_validate(yaml.safe_load((d / "fault.yaml").read_text())), d)
        for d in sorted(p for p in faults_dir.iterdir() if (p / "fault.yaml").is_file())
    ]
    if selection == "all":
        return faults
    if selection.startswith("cat:"):
        chosen = [f for f in faults if f.spec.category == selection[4:]]
    else:
        wanted = [s.strip() for s in selection.split(",") if s.strip()]
        by_id = {f.id: f for f in faults}
        missing = [w for w in wanted if w not in by_id]
        if missing:
            raise ValueError(f"unknown fault ids: {missing}; known: {sorted(by_id)}")
        chosen = [by_id[w] for w in wanted]
    if not chosen:
        raise ValueError(f"no faults match {selection!r}")
    return chosen


class FaultOps(Protocol):
    async def reset(self, fault: Fault) -> bool: ...
    async def inject(self, fault: Fault) -> bool: ...
    async def healthy(self, fault: Fault) -> bool: ...
    # What the monitor saw when it fired: one line for the alert (see `alert_summary`).
    async def probe(self) -> str: ...


# Alert text: the monitor's own words plus what its probe saw. Capped well under Alert.summary's
# 500 characters; the reasoner puts the whole alert in a fenced data block (it's untrusted-ish).
ALERT_BASE = "GET /health through the proxy is failing"
PROBE_MAX_CHARS = 300


def alert_summary(probe: str) -> str:
    """The alert summary for a probe result: `ALERT_BASE: <probe>`, or just ALERT_BASE."""
    # One line (split() also breaks on U+2028 etc.), then printable characters only: split()
    # leaves ESC, NUL and DEL in place (Sai's #22 review), which matter for logs and terminals.
    probe = "".join(c for c in " ".join(probe.split()) if c.isprintable())[:PROBE_MAX_CHARS]
    return f"{ALERT_BASE}: {probe}" if probe else ALERT_BASE


# How much of a script's output a log line keeps when the script fails: its last lines, where the
# error usually is. The output is the target stack's (docker, curl), so it is cut and made printable.
SCRIPT_TAIL_LINES = 20
SCRIPT_TAIL_CHARS = 2000


def output_tail(raw: bytes) -> str:
    """The last SCRIPT_TAIL_LINES lines of a script's output, printable only, at most SCRIPT_TAIL_CHARS."""
    lines = raw.decode("utf-8", errors="replace").splitlines()[-SCRIPT_TAIL_LINES:]
    text = "\n".join("".join(c for c in line if c.isprintable()) for line in lines)
    return text[-SCRIPT_TAIL_CHARS:]


class ScriptFaultOps:
    """Runs the fault's own scripts. Each returns True on exit 0.

    WHY the output is kept: on 2026-12-03 reset/inject failed twice right after the GCP VM resumed
    (Sai, #91) and the cause couldn't be seen, because the output went to /dev/null. Now stdout and
    stderr are captured together and, when a script fails or times out, their last lines are logged
    with the script, its exit code and how long it ran. A failing oracle is normal (it is how an
    injected fault is confirmed), so that one is logged at INFO; reset and inject at WARNING.
    """

    def __init__(
        self, script_timeout_s: int = 180, health_url: str = "http://127.0.0.1:8088/health"
    ) -> None:
        self.timeout = script_timeout_s
        self.health_url = health_url
        # The last failed script, for callers that print rather than log (smoke_deployed, which
        # setup.sh runs on the VM): what failed, its exit code and the end of its output.
        self.last_failure: dict[str, object] | None = None

    async def _run(self, script: Path, fault_id: str, step: str) -> bool:
        # Cleared first (Sai's #94 review): last_failure then always describes the latest script,
        # never a failure left over from an earlier step or fault.
        self.last_failure = None
        loop = asyncio.get_running_loop()
        started = loop.time()
        # Output goes to a temporary file, not a pipe: a script is done when it exits, even if a
        # process it started still holds its stdout open (a pipe would wait for that process too).
        with tempfile.TemporaryFile() as out:
            proc = await asyncio.create_subprocess_exec(str(script), stdout=out, stderr=out)
            timed_out = False
            try:
                await asyncio.wait_for(proc.wait(), self.timeout)
            except TimeoutError:
                timed_out = True
                proc.kill()
                await proc.wait()
            if not timed_out and proc.returncode == 0:
                return True
            out.seek(0)
            failure: dict[str, object] = {
                "fault_id": fault_id,
                "step": step,
                "script": script.name,
                "exit_code": None if timed_out else proc.returncode,
                "timed_out": timed_out,
                "elapsed_s": round(loop.time() - started, 2),
                "output_tail": output_tail(out.read()),
            }
        self.last_failure = failure
        log.log(
            logging.INFO if step == "oracle" else logging.WARNING,
            "fault script failed",
            extra=failure,
        )
        return False

    async def reset(self, fault: Fault) -> bool:
        return await self._run(fault.dir / fault.spec.reset, fault.id, "reset")

    async def inject(self, fault: Fault) -> bool:
        return await self._run(fault.dir / fault.spec.inject, fault.id, "inject")

    async def healthy(self, fault: Fault) -> bool:
        return await self._run(fault.dir / fault.spec.oracle, fault.id, "oracle")

    async def probe(self) -> str:
        """One GET of the health URL, the way a real health-check monitor sees it when it fires:
        the HTTP status and the response body (the target's /health returns 503 with the error for
        each dependency). Real alerting tools (e.g. Prometheus blackbox probes) carry this too.

        WHY it's in the alert: on 2026-11-29 the LLM agent failed db-stopped with the answer in
        this body; its own health checks used `curl -f`, which drops the body. The eval README
        notes that this makes the alert more informative (realistic, and easier)."""
        import httpx

        try:
            async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as http:
                r = await http.get(self.health_url)
            return f"HTTP {r.status_code} {r.text}"
        except httpx.HTTPError as exc:
            return f"no response ({type(exc).__name__})"
