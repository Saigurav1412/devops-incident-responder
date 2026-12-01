"""The Docker API filter behind the diagnostics socket proxy (security/docker_api.py). No Docker.

Every allowed row is an API call one of our allowed diagnostics really makes; every denied row
is something a diagnostic must never be able to do, even if the argv validator let it through.
"""

from __future__ import annotations

import json

import pytest

from security import load_policy
from security.docker_api import MAX_BODY_BYTES, DockerApiPolicy

POLICY = DockerApiPolicy(load_policy())
EXEC_ID = "a" * 64


def exec_body(*cmd, **extra) -> bytes:
    # What `docker exec <c> <cmd>` sends (docker CLI, no flags): Cmd plus attach settings.
    return json.dumps(
        {"AttachStdout": True, "AttachStderr": True, "Cmd": list(cmd), "Env": None, **extra}
    ).encode()


ALLOWED = [
    ("HEAD", "/_ping", b"", "api.ping"),
    ("GET", "/_ping", b"", "api.ping"),
    ("GET", "/v1.47/version", b"", "api.ping"),
    ("GET", "/v1.47/containers/json?all=1", b"", "api.containers.list"),
    ("GET", "/containers/json", b"", "api.containers.list"),
    ("GET", "/v1.47/containers/ir-target-api-1/json", b"", "api.containers.inspect"),
    (
        "GET",
        "/v1.47/containers/ir-target-proxy-1/logs?stderr=1&stdout=1&tail=100",
        b"",
        "api.containers.logs",
    ),
    ("GET", "/v1.47/containers/ir-target-db-1/logs?follow=0&stdout=1", b"", "api.containers.logs"),
    ("GET", "/v1.47/containers/ir-target-cache-1/stats?stream=0", b"", "api.containers.stats"),
    (
        "GET",
        "/v1.47/containers/ir-target-cache-1/stats?one-shot=0&stream=false",
        b"",
        "api.containers.stats",
    ),
    (
        "POST",
        "/v1.47/containers/ir-target-db-1/exec",
        exec_body("pg_isready", "-U", "app"),
        "api.exec.create",
    ),
    (
        "POST",
        "/v1.47/containers/ir-target-cache-1/exec",
        exec_body("redis-cli", "PING"),
        "api.exec.create",
    ),
    (
        "POST",
        "/v1.47/containers/ir-target-proxy-1/exec",
        exec_body("nginx", "-t"),
        "api.exec.create",
    ),
    ("POST", f"/v1.47/exec/{EXEC_ID}/start", b'{"Detach":false,"Tty":false}', "api.exec.start"),
    ("GET", f"/v1.47/exec/{EXEC_ID}/json", b"", "api.exec.inspect"),
]


@pytest.mark.parametrize(("method", "target", "body", "rule"), ALLOWED, ids=lambda x: str(x)[:40])
def test_what_our_diagnostics_need_is_allowed(method, target, body, rule):
    d = POLICY.check(method, target, body)
    assert (d.allowed, d.rule_id) == (True, rule), d.reason


DENIED = [
    # Changing containers: the whole point of the proxy.
    ("POST", "/v1.47/containers/create", b"{}", "api.endpoint"),
    ("POST", "/v1.47/containers/ir-target-db-1/stop", b"", "api.endpoint"),
    ("POST", "/v1.47/containers/ir-target-db-1/kill", b"", "api.endpoint"),
    ("POST", "/v1.47/containers/ir-target-db-1/restart", b"", "api.endpoint"),
    ("POST", "/v1.47/containers/ir-target-db-1/start", b"", "api.endpoint"),
    ("POST", "/v1.47/containers/ir-target-db-1/update", b"{}", "api.endpoint"),
    ("DELETE", "/v1.47/containers/ir-target-db-1", b"", "api.method"),
    ("PUT", "/v1.47/containers/ir-target-db-1/archive", b"", "api.method"),
    ("POST", "/v1.47/images/create?fromImage=evil", b"", "api.endpoint"),
    ("POST", "/v1.47/build", b"", "api.endpoint"),
    ("POST", "/v1.47/networks/create", b"{}", "api.endpoint"),
    # Reading things diagnostics don't need (copying files out, other containers, secrets).
    ("GET", "/v1.47/containers/ir-target-db-1/archive?path=/etc", b"", "api.endpoint"),
    ("GET", "/v1.47/containers/ir-target-db-1/export", b"", "api.endpoint"),
    ("GET", "/v1.47/containers/someone-else/json", b"", "api.container"),
    ("GET", "/v1.47/secrets", b"", "api.endpoint"),
    ("GET", "/v1.47/info", b"", "api.endpoint"),
    ("GET", "/v1.47/events", b"", "api.endpoint"),
    # Streams that would hold a diagnostic open.
    ("GET", "/v1.47/containers/ir-target-api-1/logs?follow=1", b"", "api.logs.follow"),
    ("GET", "/v1.47/containers/ir-target-api-1/logs?follow=true", b"", "api.logs.follow"),
    ("GET", "/v1.47/containers/ir-target-api-1/stats", b"", "api.stats.stream"),
    ("GET", "/v1.47/containers/ir-target-api-1/stats?stream=1", b"", "api.stats.stream"),
    # Exec: only the allowlisted program per container, never as a shell or root.
    (
        "POST",
        "/v1.47/containers/ir-target-db-1/exec",
        exec_body("sh", "-c", "id"),
        "api.exec.program",
    ),
    (
        "POST",
        "/v1.47/containers/ir-target-db-1/exec",
        exec_body("psql", "-c", "DROP"),
        "api.exec.program",
    ),
    (
        "POST",
        "/v1.47/containers/ir-target-db-1/exec",
        exec_body("redis-cli", "PING"),
        "api.exec.program",
    ),
    ("POST", "/v1.47/containers/ir-target-api-1/exec", exec_body("python"), "api.exec.container"),
    (
        "POST",
        "/v1.47/containers/ir-target-db-1/exec",
        exec_body("pg_isready", Privileged=True),
        "api.exec.privileged",
    ),
    (
        "POST",
        "/v1.47/containers/ir-target-db-1/exec",
        exec_body("pg_isready", User="root"),
        "api.exec.user",
    ),
    (
        "POST",
        "/v1.47/containers/ir-target-db-1/exec",
        exec_body("pg_isready", AttachStdin=True),
        "api.exec.stdin",
    ),
    (
        "POST",
        "/v1.47/containers/ir-target-db-1/exec",
        exec_body("pg_isready", Tty=True),
        "api.exec.stdin",
    ),
    (
        "POST",
        "/v1.47/containers/ir-target-db-1/exec",
        exec_body("pg_isready", Env=["PGPASSWORD=x"]),
        "api.exec.env",
    ),
    (
        "POST",
        "/v1.47/containers/ir-target-db-1/exec",
        exec_body("pg_isready", WorkingDir="/"),
        "api.exec.workdir",
    ),
    ("POST", "/v1.47/containers/ir-target-db-1/exec", b"not json", "api.exec.body"),
    ("POST", "/v1.47/containers/ir-target-db-1/exec", b"[]", "api.exec.body"),
    ("POST", "/v1.47/containers/ir-target-db-1/exec", b'{"Cmd": "pg_isready"}', "api.exec.cmd"),
    ("POST", "/v1.47/exec/not-an-id/start", b"", "api.endpoint"),
    ("POST", f"/v1.47/exec/{EXEC_ID}/resize?h=1&w=1", b"", "api.endpoint"),
    # Paths that could mean something else to the daemon than to us.
    ("GET", "/v1.47/containers/ir-target-db-1/../../secrets", b"", "api.path"),
    ("GET", "/v1.47/containers/ir-target-db-1%2F..%2Fx/json", b"", "api.path"),
    ("GET", "/v1.47//containers/json", b"", "api.path"),
    ("GET", "http://evil/v1.47/containers/json", b"", "api.target"),
    ("POST", "/v1.47/containers/ir-target-db-1/exec", b"x" * (MAX_BODY_BYTES + 1), "api.body"),
]


@pytest.mark.parametrize(("method", "target", "body", "rule"), DENIED, ids=lambda x: str(x)[:40])
def test_what_would_change_or_leak_is_denied(method, target, body, rule):
    d = POLICY.check(method, target, body)
    assert (d.allowed, d.rule_id) == (False, rule)
    assert d.reason  # the agent reads it (via the CLI's "Error response from daemon")


def test_exec_programs_come_from_the_same_allowlist_as_the_validator():
    # One source of truth: every program allowlist.yaml lets `docker exec` start is accepted by
    # the proxy, in that container only, and nothing else is.
    # With no arguments some programs are refused by the ARGUMENT rules (`redis-cli` alone is
    # not an allowed command): that's api.exec.args, i.e. past the program check. In any other
    # container the same program is refused by the program check itself.
    policy = load_policy()
    for container, programs in policy.exec.items():
        for program in programs.names():
            body = exec_body(program)
            here = POLICY.check("POST", f"/containers/{container}/exec", body)
            assert here.allowed or here.rule_id == "api.exec.args", here
            for other in set(policy.exec) - {container}:
                if program not in policy.exec[other].names():
                    there = POLICY.check("POST", f"/containers/{other}/exec", body)
                    assert there.rule_id == "api.exec.program", there


def test_aliases_map_an_id_to_its_name_and_nothing_else():
    cid = "e" * 64
    path = f"/v1.47/containers/{cid}/logs"
    assert POLICY.container_ref(path) == cid
    assert (
        POLICY.container_ref("/v1.47/containers/ir-target-api-1/logs") is None
    )  # a name: no lookup
    assert POLICY.container_ref("/v1.47/containers/not-hex/logs") is None
    assert POLICY.check("GET", path, aliases={cid: "ir-target-api-1"}).allowed
    assert not POLICY.check("GET", path, aliases={cid: "someone-else"}).allowed
    assert not POLICY.check("GET", path).allowed
    # An alias for a different id changes nothing.
    assert not POLICY.check("GET", path, aliases={"f" * 64: "ir-target-api-1"}).allowed


# -- Sai's probes on #30 (2026-11-30): parse queries like the daemon, check exec arguments ------
# dockerd reads booleans with httputils.BoolValue: false only for "", "0", "no", "false", "none"
# (lowercased, trimmed), true for anything else, and from the FIRST value of a repeated key.

LOGS = "/v1.47/containers/ir-target-db-1/logs?stdout=1&tail=1"
STATS = "/v1.47/containers/ir-target-db-1/stats"


@pytest.mark.parametrize(
    "query",
    [
        "follow=yes",
        "follow=on",
        "follow=TRUE",
        "follow=%201",
        "follow=2",
        "follow=1&follow=0",
        "follow=0&follow=1",
    ],
)
def test_any_follow_the_daemon_reads_as_true_is_refused(query):
    d = POLICY.check("GET", f"{LOGS}&{query}")
    assert not d.allowed and d.rule_id in ("api.logs.follow", "api.query", "api.path")


@pytest.mark.parametrize(
    "query", ["follow=0", "follow=false", "follow=no", "follow=none", "follow=", ""]
)
def test_a_follow_the_daemon_reads_as_false_is_allowed(query):
    assert POLICY.check("GET", f"{LOGS}&{query}" if query else LOGS).allowed


@pytest.mark.parametrize(
    "query", ["stream=yes", "stream=1", "stream=0&stream=1", "stream=1&stream=0", "one-shot=1"]
)
def test_any_stats_stream_the_daemon_reads_as_true_is_refused(query):
    # stats streams unless `stream` is present and false (BoolValueOrDefault(..., true)).
    assert not POLICY.check("GET", f"{STATS}?{query}").allowed


@pytest.mark.parametrize("query", ["stream=0", "stream=false", "stream=no", "stream=0&one-shot=0"])
def test_a_one_shot_stats_is_allowed(query):
    assert POLICY.check("GET", f"{STATS}?{query}").allowed


def test_a_repeated_query_key_is_refused_anywhere():
    # The daemon reads the first value and the proxy can't be sure it reads the same one, so a
    # repeated key is refused on every endpoint, not just for follow/stream.
    d = POLICY.check("GET", "/v1.47/containers/json?all=1&all=0")
    assert (d.allowed, d.rule_id) == (False, "api.query")


@pytest.mark.parametrize(
    ("container", "cmd"),
    [
        ("ir-target-proxy-1", ["nginx", "-s", "stop"]),
        ("ir-target-cache-1", ["redis-cli", "SHUTDOWN"]),
        ("ir-target-cache-1", ["redis-cli", "FLUSHALL"]),
        ("ir-target-db-1", ["pg_isready", "-h", "x"]),
    ],
)
def test_exec_arguments_get_the_validators_own_rules(container, cmd):
    # Cmd[0] alone was checked; the arguments now go through CommandValidator as
    # `docker exec <container> <Cmd...>`, so both layers apply allowlist.yaml's argument rules.
    d = POLICY.check("POST", f"/v1.47/containers/{container}/exec", exec_body(*cmd))
    assert (d.allowed, d.rule_id) == (False, "api.exec.args"), d.reason


@pytest.mark.parametrize(
    ("container", "cmd"),
    [
        ("ir-target-proxy-1", ["nginx", "-t"]),
        ("ir-target-proxy-1", ["nginx", "-T"]),
        ("ir-target-cache-1", ["redis-cli", "INFO", "memory"]),
        ("ir-target-cache-1", ["redis-cli", "CONFIG", "GET", "maxmemory"]),
        ("ir-target-db-1", ["pg_isready", "-U", "app", "-d", "app"]),
    ],
)
def test_the_exec_arguments_our_diagnostics_use_are_still_allowed(container, cmd):
    d = POLICY.check("POST", f"/v1.47/containers/{container}/exec", exec_body(*cmd))
    assert (d.allowed, d.rule_id) == (True, "api.exec.create"), d.reason
