"""Run one validated diagnostic command and turn the result into a contract model.

WHAT: `CommandRunner.diagnose(request)` -> `RunOutcome(state, result)`, where state/result are
exactly what INTERFACES §2.3 puts on the A2A task:

    completed  -> CommandResult   the command ran (ANY exit code: a failing curl is evidence)
    rejected   -> RejectionInfo   the validator refused it; never executed
    failed     -> FailureInfo     we tried and couldn't (binary missing, timeout, OS error)

HOW, step by step (each step is a guardrail; the order matters):
  1. `CommandValidator.check(argv)`. Refused -> REJECTED, nothing runs.
  2. Resolve the binary on a FIXED search path (`SAFE_PATH`), never the inherited $PATH, so an
     attacker who managed to drop an executable called `docker` somewhere on $PATH can't get it run.
  3. Start it with `create_subprocess_exec` (argv, no shell, AGENTS.md rule 3), stdin closed,
     a minimal environment, cwd = the target directory, in its own process group.
  4. Read stdout/stderr through rolling buffers that keep only the last `max_output_bytes` of each:
     memory stays bounded even if a command spews gigabytes before the timeout.
  5. Kill the whole process group on timeout (docker CLI can spawn children).
  6. Redact secret-looking values, then return.

WHY async: the A2A server (next PR) is an async web app; a blocking subprocess call would stall
every other request while one `docker logs` runs.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from contracts import CommandResult, DiagnoseRequest, FailureInfo, RejectionInfo
from executor.redact import redact
from obs.logging import get_logger
from security.allowlist import Decision

log = get_logger(__name__)

# Where allowed binaries may live. Deliberately short and system-owned.
SAFE_PATH = "/usr/local/bin:/usr/bin:/bin"

# Environment variables the executor passes through to commands, if set on the executor itself.
# Set by whoever deploys the executor, never by the agent: e.g. DOCKER_HOST to point at a
# read-only socket proxy (INTERFACES §2.4 sandbox), HOME so the docker CLI finds its config.
PASSTHROUGH_ENV = ("HOME", "DOCKER_HOST", "DOCKER_CONFIG")

# The sandbox container (deploy/sandbox/): where diagnostics run when Settings.diagnose_sandbox is
# set. Its working directory has target/runtime/ mounted read-only at runtime/, so `cat
# runtime/nginx.conf` means the same file inside and outside.
SANDBOX_WORKDIR = "/target"
# Seconds the in-container `timeout` waits beyond the executor's own timeout. The executor kills
# the `docker exec` client at timeout_s (the result is FAILED "timeout", as without a sandbox);
# killing the client doesn't stop the process inside the container, so `timeout -s KILL` does,
# just after.
SANDBOX_KILL_GRACE_S = 2
# Startup check (check_sandbox): long enough for a cold `docker exec` on Docker Desktop.
SANDBOX_CHECK_TIMEOUT_S = 15

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TARGET_DIR = REPO_ROOT / "target"


class Validator(Protocol):
    def check(self, argv: list[str] | tuple[str, ...]) -> Decision: ...


@dataclass(frozen=True)
class RunOutcome:
    state: Literal["completed", "rejected", "failed"]
    result: CommandResult | RejectionInfo | FailureInfo
    rule_id: str | None = None  # the validator's rule id, for logs and the eval


class _TailBuffer:
    """Keeps the last `limit` bytes written to it and remembers whether anything was dropped."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.data = bytearray()
        self.dropped = False

    def write(self, chunk: bytes) -> None:
        self.data += chunk
        if len(self.data) > self.limit:
            del self.data[: len(self.data) - self.limit]
            self.dropped = True

    def text(self) -> str:
        text = self.data.decode("utf-8", errors="replace")
        if self.dropped:
            # The buffer now starts mid-line. Drop that partial first line: a secret cut in half
            # (e.g. "SWORD=hunter2") would slip past the redaction patterns.
            _, _, rest = text.partition("\n")
            text = rest
        return text


async def _pump(stream: asyncio.StreamReader, buf: _TailBuffer) -> None:
    while chunk := await stream.read(65536):
        buf.write(chunk)


class CommandRunner:
    def __init__(
        self,
        validator: Validator,
        *,
        target_dir: Path = DEFAULT_TARGET_DIR,
        max_output_bytes: int = 16_384,
        env: Mapping[str, str] | None = None,
        diagnose_docker_host: str = "",
        sandbox: str = "",
        search_path: str = SAFE_PATH,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.validator = validator
        self.target_dir = target_dir
        self.max_output_bytes = max_output_bytes
        self.search_path = search_path
        self.clock = clock
        source = os.environ if env is None else env
        self.env = {
            "PATH": search_path,
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            **{k: source[k] for k in PASSTHROUGH_ENV if k in source},
        }
        # Diagnostics talk to Docker through the filtering socket proxy when one is configured
        # (Settings.diagnose_docker_host); remediation steps (run_argv from the Remediator) keep
        # self.env, i.e. the executor's own DOCKER_HOST, because they must change containers.
        self.diagnose_env = (
            {**self.env, "DOCKER_HOST": diagnose_docker_host} if diagnose_docker_host else self.env
        )
        # Container name of the diagnostics sandbox (Settings.diagnose_sandbox), or "" for none.
        # With a sandbox, a validated argv runs INSIDE it (sandbox_argv); the `docker exec` that
        # gets it there uses the executor's own env, because the sandbox's own DOCKER_HOST
        # already points at the socket proxy.
        self.sandbox = sandbox

    @property
    def isolation(self) -> str:
        """How diagnostics are isolated: `sandbox` (in the sandbox container, behind the socket
        proxy), `proxy` (executor subprocesses, Docker through the proxy) or `none` (executor
        subprocesses, real socket; dev only). Advertised on the Agent Card's diagnose skill as
        the tag `isolation:<mode>`, so every eval result can record which one it ran with."""
        if self.sandbox:
            return "sandbox"
        return "proxy" if self.diagnose_env is not self.env else "none"

    def sandbox_argv(self, argv: list[str], timeout_s: int) -> list[str]:
        """The host argv that runs an already-validated `argv` inside the sandbox container.

        `docker exec` without -i/-t/-u/-e (no stdin, the container's own user and environment),
        working dir SANDBOX_WORKDIR, and `timeout -s KILL` so a timed-out command also dies
        inside. The agent's argv is passed as separate arguments, never through a shell.
        """
        return [
            "docker",
            "exec",
            "--workdir",
            SANDBOX_WORKDIR,
            self.sandbox,
            "timeout",
            "-s",
            "KILL",
            str(timeout_s + SANDBOX_KILL_GRACE_S),
            *argv,
        ]

    async def check_sandbox(self, timeout_s: int = SANDBOX_CHECK_TIMEOUT_S) -> tuple[bool, str]:
        """Can a diagnostic inside the sandbox reach the Docker daemon through the proxy?

        Runs `docker version` the same way every sandboxed diagnostic runs (sandbox_argv: in the
        container, whose only Docker access is the proxy). Returns (ok, detail): the daemon's
        version, or why it failed. The executor calls this once at startup and refuses to start
        on failure (executor/__main__.py).

        WHY: a sandbox that can't reach the proxy still fails closed, but every Docker diagnostic
        then fails and the Agent Card would still say `isolation:sandbox`, so an eval would score
        "the agent couldn't see a container" as agent failures (Sai's #31 review, macOS).
        """
        if not self.sandbox:
            return False, "no sandbox configured"
        argv = ["docker", "version", "--format", "{{.Server.Version}}"]
        out = await self.run_argv(
            self.sandbox_argv(argv, timeout_s),
            timeout_s,
            ctx={"check": "sandbox", "sandbox": self.sandbox},
        )
        result = out.result
        if out.state == "completed" and isinstance(result, CommandResult):
            version = result.stdout.strip()
            if result.exit_code == 0 and version:
                return True, f"docker {version} via the proxy"
            return False, (result.stderr.strip() or result.stdout.strip() or "no output")[-500:]
        reason = getattr(result, "reason", out.state)
        return False, str(reason)[-500:]

    async def diagnose(self, request: DiagnoseRequest) -> RunOutcome:
        argv = list(request.command)
        ctx = {"incident_id": request.incident_id, "argv": argv}

        # 1. Policy. A refusal is a normal, expected outcome: logged as a blocked action.
        decision = self.validator.check(argv)
        if not decision.allowed:
            log.warning("command rejected", extra={**ctx, "rule_id": decision.rule_id})
            return RunOutcome(
                "rejected",
                RejectionInfo(reason=decision.reason, rule_id=decision.rule_id),
                decision.rule_id,
            )

        if self.sandbox:
            # Validated above; it runs in the sandbox, whose only Docker access is the proxy.
            return await self.run_argv(
                self.sandbox_argv(argv, request.timeout_s),
                request.timeout_s,
                ctx={**ctx, "sandbox": self.sandbox},
                rule_id=decision.rule_id,
            )
        return await self.run_argv(
            argv, request.timeout_s, ctx=ctx, rule_id=decision.rule_id, env=self.diagnose_env
        )

    async def run_argv(
        self,
        argv: list[str],
        timeout_s: int,
        *,
        ctx: dict[str, object] | None = None,
        rule_id: str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> RunOutcome:
        """Steps 2–6 of the docstring: run an argv that has ALREADY been authorised.

        Callers: `diagnose()` after the validator allowed the argv, and the remediation actions,
        whose argv is built by our own code (never by the LLM) after the approval token checked
        out. Nothing else should call this: it does not validate `argv` itself.
        """
        ctx = ctx if ctx is not None else {"argv": argv}
        # 2. Binary from the fixed path only.
        binary = shutil.which(argv[0], path=self.search_path)
        if binary is None:
            log.error("binary not found", extra=ctx)
            return RunOutcome("failed", FailureInfo(reason=f"binary_not_found: {argv[0]}"), rule_id)

        # 3–5. Run.
        started = self.clock()
        try:
            proc = await asyncio.create_subprocess_exec(
                binary,
                *argv[1:],
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=self.target_dir,
                env=dict(self.env if env is None else env),
                start_new_session=True,  # own process group, so a timeout kills children too
            )
        except OSError as exc:
            log.error("command failed to start", extra={**ctx, "error": str(exc)})
            return RunOutcome(
                "failed",
                FailureInfo(reason=f"start_failed: {type(exc).__name__}"),
                rule_id,
            )

        out, err = _TailBuffer(self.max_output_bytes), _TailBuffer(self.max_output_bytes)
        if proc.stdout is None or proc.stderr is None:  # can't happen with PIPE; keeps mypy honest
            raise RuntimeError("subprocess pipes missing")
        try:
            await asyncio.wait_for(
                asyncio.gather(_pump(proc.stdout, out), _pump(proc.stderr, err), proc.wait()),
                timeout=timeout_s,
            )
        except TimeoutError:
            self._kill(proc)
            await proc.wait()
            log.warning("command timed out", extra={**ctx, "timeout_s": timeout_s})
            return RunOutcome(
                "failed",
                FailureInfo(reason=f"timeout after {timeout_s}s"),
                rule_id,
            )

        duration_ms = int((self.clock() - started) * 1000)
        result = CommandResult(
            exit_code=proc.returncode if proc.returncode is not None else -1,
            stdout=redact(out.text()),
            stderr=redact(err.text()),
            truncated=out.dropped or err.dropped,
            duration_ms=duration_ms,
        )
        log.info(
            "command completed",
            extra={
                **ctx,
                "exit_code": result.exit_code,
                "duration_ms": duration_ms,
                "truncated": result.truncated,
            },
        )
        return RunOutcome("completed", result, rule_id)

    @staticmethod
    def _kill(proc: asyncio.subprocess.Process) -> None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass  # already exited between the timeout and the kill
