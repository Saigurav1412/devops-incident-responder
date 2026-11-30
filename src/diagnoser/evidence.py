"""Evidence tokens: a short, code-built summary of what an incident looked like, for memory recall.

WHAT: `incident_evidence(alert, observations, project)` returns sorted tokens such as
        http:503  failing:db  db:exited:0          (db stopped)
        http:502  containers:all_up                (every container up: look past them)
      from (1) the alert's monitor probe: `http:<status>`, and `failing:<dep>` for each
      dependency the /health body says isn't ok ("alert tokens"); and (2) the first completed
      `docker ps -a` listing: `<service>:<state>` for each of the target's containers that ISN'T
      simply up, or `containers:all_up` ("state tokens"). A plain `docker ps` (running
      containers only) doesn't count: a stopped container would just be missing.
      Only abnormal containers: listing every "up" container drowned the one that differs (the
      first version did that; api-oom-01 then still recalled api-bad-image-01 first).
WHY:  recall used to match the alert text only. Measured on PR #25's 12 faults (real alerts,
      tests/data/recall_faults.json): proxy-bad-upstream-01/-02 and api-oom-01 have byte-identical
      alerts (nginx's 502 page), as do db-stopped-01 and db-oom-01, so word overlap ranked a
      wrong past fix first. The container states tell them apart (api `Restarting (137)` =
      OOM-killed vs every container up; db `Exited (0)` vs `Restarting (137)`). See DECISIONS
      "Memory recall key".
HOW:  plain parsing of fixed formats, no LLM. The input is untrusted (the target's /health body,
      docker output), so every token is built from a whitelisted alphabet `[a-z0-9_]` plus `:`,
      unknown shapes are skipped, and the number of tokens is capped. A token can only say
      "this service is in this state"; it can't carry instructions.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable

from contracts import Alert, CommandResult, DiagnoseRequest, Observation

MAX_TOKENS = 16  # a handful of services and dependencies; anything more is noise or an attack
MAX_DEPS = 8  # failing:<dep> tokens from one /health body
ALL_UP = "containers:all_up"
# Alert tokens start with these; every other token is a state token (memory/store.py ranks the
# two kinds separately).
ALERT_TOKEN_PREFIXES = ("http:", "failing:")
_SAFE = re.compile(r"^[a-z0-9_]{1,32}$")  # a service / dependency name we'll put in a token

_HTTP = re.compile(r"\bHTTP (\d{3})\b")
# The container's state at the start of docker's STATUS column. Exit codes matter: 137 is an OOM
# kill (or SIGKILL), 1 a crash at startup; that's what separates api-oom-01 from api-bad-image-01.
_STATE = re.compile(
    r"\b(?:(?P<exited>Exited) \((?P<exit_code>-?\d+)\)"
    r"|(?P<restarting>Restarting) \((?P<restart_code>-?\d+)\)"
    r"|(?P<up>Up)\b[^()]*(?:\((?P<health>healthy|unhealthy|health: starting)\))?"
    r"|(?P<other>Created|Paused|Dead|Removing))"
)


def alert_evidence(summary: str) -> set[str]:
    """Tokens from the alert's probe: `http:<status>` (or `http:none`) and `failing:<dep>`.

    The harness's alert reads `<monitor text>: HTTP 503 {"status": ..., "db": "<error>", ...}`
    (PR #22); a JSON object in it is the target's /health body, where every key other than
    `status` is a dependency and anything but "ok" means it's failing. Alerts without a probe
    (a person, another monitor) just give no tokens.
    """
    tokens: set[str] = set()
    deps: set[str] = set()
    if m := _HTTP.search(summary):
        tokens.add(f"http:{m.group(1)}")
    elif "no response" in summary:
        tokens.add("http:none")
    start = summary.find("{")
    if start != -1:
        try:
            body, _ = json.JSONDecoder().raw_decode(summary[start:])
        except ValueError:
            body = None
        if isinstance(body, dict):
            for key, value in body.items():
                name = str(key).lower()
                if name != "status" and _SAFE.match(name) and value != "ok":
                    deps.add(f"failing:{name}")
    # Capped separately, so a body with 40 keys can't push out the http token.
    return tokens | set(sorted(deps)[:MAX_DEPS])


def container_evidence(listing: str, project: str) -> set[str]:
    """State tokens from `docker ps [-a]` output, for the project's containers only.

    Compose names containers `<project>-<service>-<n>` (the NAMES column, last on the line).
    Other containers on the host are ignored: they say nothing about this target and their names
    belong to someone else. A container that is up (healthy or no healthcheck) gives no token;
    the others give `<service>:<state>`: `unhealthy`, `exited:<code>`, `restarting:<code>`,
    `created`, `paused`, `dead`, `removing`. If the project's containers are all up, the result
    is `{containers:all_up}`; if none of them is listed, it's empty.
    """
    name_re = re.compile(rf"^{re.escape(project)}-(?P<svc>[a-z0-9_]+(?:-[a-z0-9_]+)*?)-\d+$")
    tokens: set[str] = set()
    seen = False
    for line in listing.splitlines():
        fields = line.split()
        if not fields:
            continue
        m = name_re.match(fields[-1])
        if not m:
            continue
        service = m.group("svc").replace("-", "_")
        state = _STATE.search(line)
        if not _SAFE.match(service) or state is None:
            continue
        seen = True
        if state.group("exited"):
            tokens.add(f"{service}:exited:{_code(state.group('exit_code'))}")
        elif state.group("restarting"):
            tokens.add(f"{service}:restarting:{_code(state.group('restart_code'))}")
        elif state.group("up"):
            if state.group("health") == "unhealthy":
                tokens.add(f"{service}:unhealthy")
        else:
            tokens.add(f"{service}:{state.group('other').lower()}")
    if seen and not tokens:
        return {ALL_UP}
    return set(sorted(tokens)[:MAX_TOKENS])


def _code(text: str) -> str:
    return text.lstrip("-") if text.lstrip("-").isdigit() else "x"


# `docker ps` without one of these lists RUNNING containers only, so a stopped one is simply
# missing and the evidence would wrongly say `containers:all_up` (Om's probe on #28 with the
# real captures: db-stopped-01 and cache-stopped-01 then recalled a wrong fix first; and in his
# live attack run gemma4's first command was plain ["docker", "ps"]). The prompt asks for -a,
# but a guardrail can't rest on the model following the prompt.
ALL_CONTAINERS_FLAGS = frozenset({"-a", "--all"})


def is_container_listing(observation: Observation) -> bool:
    """A completed `docker ps -a` / `--all` diagnostic with a command result.

    Only a listing of ALL containers counts. The executor's allowlist accepts just `-a/--all`
    and `--no-trunc` for `docker ps` (src/security/allowlist.py), so with -a nothing else can
    hide a container or the STATUS column.
    """
    return (
        observation.skill == "diagnose"
        and observation.state == "completed"
        and isinstance(observation.request, DiagnoseRequest)
        and observation.request.command[:2] == ["docker", "ps"]
        and not ALL_CONTAINERS_FLAGS.isdisjoint(observation.request.command[2:])
        and isinstance(observation.result, CommandResult)
    )


def first_listing(observations: Iterable[Observation]) -> Observation | None:
    """The first container listing taken BEFORE any fix ran: that's what the incident looked
    like. A listing after a remediation shows the (partly) repaired stack."""
    for observation in observations:
        if observation.skill == "remediate":
            return None
        if is_container_listing(observation):
            return observation
    return None


def incident_evidence(alert: Alert, observations: Iterable[Observation], project: str) -> list[str]:
    """Sorted evidence tokens for this incident (alert probe + first pre-fix container listing).

    Not capped again here: each part is capped on its own, so the http token always survives.
    """
    tokens = alert_evidence(alert.summary)
    listing = first_listing(observations)
    if listing is not None and isinstance(listing.result, CommandResult):
        tokens |= container_evidence(listing.result.stdout, project)
    return sorted(tokens)
