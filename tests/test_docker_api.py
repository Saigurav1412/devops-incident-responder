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
    policy = load_policy()
    for container, programs in policy.exec.items():
        for program in programs.names():
            body = exec_body(program)
            assert POLICY.check("POST", f"/containers/{container}/exec", body).allowed
            for other in set(policy.exec) - {container}:
                if program not in policy.exec[other].names():
                    assert not POLICY.check("POST", f"/containers/{other}/exec", body).allowed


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
