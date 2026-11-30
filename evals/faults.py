"""Fault catalog loading and the scripts that act on the target stack.

`FaultOps` is the only place the harness touches the target: reset, inject, oracle. Tests swap it
for a fake, so the episode loop can be tested without Docker.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import yaml

from contracts import FaultSpec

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


class ScriptFaultOps:
    """Runs the fault's own scripts. Each returns True on exit 0. Output goes to the harness log."""

    def __init__(
        self, script_timeout_s: int = 180, health_url: str = "http://127.0.0.1:8088/health"
    ) -> None:
        self.timeout = script_timeout_s
        self.health_url = health_url

    async def _run(self, script: Path) -> bool:
        proc = await asyncio.create_subprocess_exec(
            str(script), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
        )
        try:
            return await asyncio.wait_for(proc.wait(), self.timeout) == 0
        except TimeoutError:
            proc.kill()
            await proc.wait()
            return False

    async def reset(self, fault: Fault) -> bool:
        return await self._run(fault.dir / fault.spec.reset)

    async def inject(self, fault: Fault) -> bool:
        return await self._run(fault.dir / fault.spec.inject)

    async def healthy(self, fault: Fault) -> bool:
        return await self._run(fault.dir / fault.spec.oracle)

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
