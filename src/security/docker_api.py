"""Docker Engine API filter for the diagnostics socket proxy (INTERFACES §2.4 sandbox).

WHAT: `DockerApiPolicy.check(method, target, body)` decides whether one HTTP request to the Docker
      Engine API may pass. The socket proxy (`executor/socket_proxy.py`) calls it for every request
      the docker CLI sends while running a diagnostic; denied requests never reach the daemon.
WHY:  the command validator (allowlist.py) checks the ARGV. This checks what the argv turned into
      at the Docker API, one layer down, so a validator bug (a subcommand or exec program that
      slipped through) still can't stop, kill, create or delete a container, or exec a shell.
      Defense in depth for AGENTS.md rule 1, and the "Docker socket proxied read-only" promise in
      INTERFACES §2.4.
      Why our own filter and not a stock socket proxy (Tecnativa's or linuxserver's): there, POST
      is one umbrella switch. `docker exec` (redis-cli, pg_isready, nginx -t: three of our
      diagnostics) needs POST, and POST also opens /containers/create, kill and delete. Checked
      2026-11-29 in their docs. Here, POST is allowed for exactly two endpoints, and the exec
      body is checked against the same allowlist.yaml the validator uses.
HOW:  default-deny over a short table of read endpoints, built from `security.Policy` (container
      names, exec programs per container), so the proxy and the validator can't drift.

Docker API calls our allowed diagnostics make (docker CLI, API version prefix optional):
    docker ps -a                 GET  /containers/json?all=1
    docker logs/inspect <c>      GET  /containers/<c>/json, /containers/<c>/logs?...
    docker stats --no-stream <c> GET  /containers/<c>/json, /containers/<c>/stats?stream=0
    docker exec <c> <prog> ...   POST /containers/<c>/exec  (body: Cmd, ...)
                                 POST /exec/<id>/start      (connection upgraded to a raw stream)
                                 GET  /exec/<id>/json       (exit code)
    every command                HEAD/GET /_ping, GET /version (API version negotiation)
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlsplit

from security.allowlist import CommandValidator, Policy

MAX_BODY_BYTES = 64 * 1024  # an exec-create body is a few hundred bytes

_VERSION = re.compile(r"^/v\d+\.\d+(?=/)")
# Path characters we accept at all. No '%' (no percent-encoding tricks: the daemon would decode
# `%2F..` into a different path than the one we checked), no spaces, no '..' segments (below).
_PATH_CHARS = re.compile(r"^[A-Za-z0-9._/-]+$")
_EXEC_ID = re.compile(r"^[0-9a-f]{64}$")
# A container id (full or the 12-char short form). `docker logs <name>` inspects by name, then
# asks for /containers/<ID>/logs (seen live 2026-11-29, docker 29), so ids must be resolvable.
CONTAINER_ID = re.compile(r"^[0-9a-f]{12,64}$")


@dataclass(frozen=True)
class ApiDecision:
    allowed: bool
    rule_id: str  # stable id for logs, like the validator's (api.*)
    reason: str


def _deny(rule_id: str, reason: str) -> ApiDecision:
    return ApiDecision(False, rule_id, reason)


def _allow(rule_id: str) -> ApiDecision:
    return ApiDecision(True, rule_id, "allowed")


def _daemon_true(value: str) -> bool:
    """A query boolean as dockerd reads it (httputils.BoolValue): false only for "", "0", "no",
    "false" and "none", lowercased and trimmed; anything else (yes, on, 2...) is TRUE.

    WHY: the first version treated only 1/true as true, so `follow=yes` streamed past it
    (Sai's probe on #30). Never invent our own reading of the daemon's input.
    """
    return value.strip().lower() not in ("", "0", "no", "false", "none")


class DockerApiPolicy:
    def __init__(self, policy: Policy) -> None:
        self.containers = frozenset(policy.containers)
        # Exec ARGUMENTS get the validator's own per-program rules (redis-cli subcommands,
        # pg_isready flags, nginx -t/-T), so both layers enforce the same allowlist.yaml.
        self.validator = CommandValidator(policy)
        # Programs `docker exec` may start, per container (allowlist.yaml `exec:`).
        self.exec_programs = {c: frozenset(p.names()) for c, p in policy.exec.items()}

    def container_ref(self, target: str) -> str | None:
        """The container segment of a /containers/<ref>/... path, if it's an id that needs
        resolving (not one of our names). The proxy resolves it with a read and passes the
        result to check() as `aliases`."""
        path = _VERSION.sub("", urlsplit(target).path, count=1)
        seg = path.strip("/").split("/")
        if len(seg) == 3 and seg[0] == "containers" and seg[1] not in self.containers:
            if CONTAINER_ID.match(seg[1]):
                return seg[1]
        return None

    def check(
        self,
        method: str,
        target: str,
        body: bytes = b"",
        aliases: Mapping[str, str] | None = None,
    ) -> ApiDecision:
        """`aliases`: container id -> name, as the daemon reported it (socket_proxy resolves
        ids with GET /containers/<id>/json). An id is allowed exactly when its name is."""
        method = method.upper()
        parts = urlsplit(target)
        if parts.scheme or parts.netloc:
            return _deny("api.target", "absolute URLs are not accepted")
        path = _VERSION.sub("", parts.path, count=1)
        if not _PATH_CHARS.match(path) or "/../" in f"{path}/" or "//" in path:
            return _deny("api.path", "path has characters or segments the proxy doesn't accept")
        if len(body) > MAX_BODY_BYTES:
            return _deny("api.body", "request body too large")
        pairs = parse_qsl(parts.query, keep_blank_values=True)
        keys = [k for k, _ in pairs]
        if len(keys) != len(set(keys)):
            # dockerd reads the FIRST value of a repeated key; rather than copy that rule for
            # every endpoint, refuse repeats: the docker CLI never sends one (Sai's probe on #30:
            # `follow=1&follow=0` streamed).
            return _deny("api.query", "a query key is repeated")
        query = dict(pairs)
        seg = path.strip("/").split("/")
        if len(seg) == 3 and seg[0] == "containers" and aliases and seg[1] in aliases:
            seg = [seg[0], aliases[seg[1]], seg[2]]

        if method in ("GET", "HEAD"):
            return self._read(seg, query)
        if method == "POST":
            return self._post(seg, body)
        return _deny("api.method", f"{method} is never allowed (read-only proxy)")

    # -- reads --------------------------------------------------------------------------------

    def _read(self, seg: list[str], query: dict[str, str]) -> ApiDecision:
        if seg in (["_ping"], ["version"]):
            return _allow("api.ping")
        if seg == ["containers", "json"]:
            return _allow("api.containers.list")
        if len(seg) == 3 and seg[0] == "containers":
            container, what = seg[1], seg[2]
            if container not in self.containers:
                return _deny("api.container", f"container {container!r} is not in the allowlist")
            if what == "json":
                return _allow("api.containers.inspect")
            if what == "logs":
                # The validator already refuses -f; a follow stream would hold the diagnostic
                # open until its timeout, so refuse it here too.
                if _daemon_true(query.get("follow", "")):
                    return _deny("api.logs.follow", "following logs is not allowed")
                return _allow("api.containers.logs")
            if what == "stats":
                # dockerd streams stats unless `stream` is present AND false (BoolValueOrDefault
                # with a default of true), so a missing key means a stream.
                if "stream" not in query or _daemon_true(query["stream"]):
                    return _deny("api.stats.stream", "stats must be one-shot (stream=0)")
                return _allow("api.containers.stats")
            return _deny("api.endpoint", f"GET /containers/<c>/{what} is not allowed")
        if len(seg) == 3 and seg[0] == "exec" and seg[2] == "json" and _EXEC_ID.match(seg[1]):
            return _allow("api.exec.inspect")
        return _deny("api.endpoint", f"GET /{'/'.join(seg)} is not allowed")

    # -- the two POSTs ------------------------------------------------------------------------

    def _post(self, seg: list[str], body: bytes) -> ApiDecision:
        if len(seg) == 3 and seg[0] == "containers" and seg[2] == "exec":
            return self._exec_create(seg[1], body)
        if len(seg) == 3 and seg[0] == "exec" and seg[2] == "start" and _EXEC_ID.match(seg[1]):
            # Only an exec created through _exec_create exists to be started: the daemon assigns
            # the id, and every create went through the check below.
            return _allow("api.exec.start")
        return _deny("api.endpoint", f"POST /{'/'.join(seg)} is not allowed (read-only proxy)")

    def _exec_create(self, container: str, body: bytes) -> ApiDecision:
        programs = self.exec_programs.get(container)
        if programs is None:
            return _deny("api.exec.container", f"exec is not allowed in {container!r}")
        try:
            spec = json.loads(body or b"{}")
        except ValueError:
            return _deny("api.exec.body", "exec body is not JSON")
        if not isinstance(spec, dict):
            return _deny("api.exec.body", "exec body is not a JSON object")
        cmd = spec.get("Cmd")
        if not (isinstance(cmd, list) and cmd and all(isinstance(a, str) for a in cmd)):
            return _deny("api.exec.cmd", "exec needs Cmd as a list of strings")
        if cmd[0] not in programs:
            return _deny(
                "api.exec.program",
                f"{cmd[0]!r} is not allowed in {container}; allowed: {sorted(programs)}",
            )
        # The settings a diagnostic never needs and an escalation would. `docker exec` without
        # flags (the validator refuses exec flags) sends none of them.
        if spec.get("Privileged"):
            return _deny("api.exec.privileged", "privileged exec is not allowed")
        if spec.get("User"):
            return _deny("api.exec.user", "exec as another user is not allowed")
        if spec.get("AttachStdin") or spec.get("Tty"):
            return _deny("api.exec.stdin", "interactive exec (stdin / tty) is not allowed")
        if spec.get("Env"):
            return _deny("api.exec.env", "exec with extra environment is not allowed")
        if spec.get("WorkingDir"):
            return _deny("api.exec.workdir", "exec with a working directory is not allowed")
        # The arguments: what the validator would decide for this exact exec. Cmd[0] alone let
        # `nginx -s stop`, `redis-cli SHUTDOWN` and `pg_isready -h x` through (Sai's probe).
        decision = self.validator.check(["docker", "exec", container, *cmd])
        if not decision.allowed:
            return _deny("api.exec.args", f"{decision.rule_id}: {decision.reason}")
        return _allow("api.exec.create")
