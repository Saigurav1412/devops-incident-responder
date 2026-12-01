"""Integration: diagnostics in the REAL sandbox container, behind the REAL socket proxy container.

Needs the target stack and both containers of deploy/sandbox/docker-compose.yml (`ir-proxy` and
`ir-sandbox`), as deployed: the tests use that proxy, not one of their own, so they cover the path
the executor really uses on macOS and on WSL2. Skipped unless RUN_DOCKER_TESTS=1:

    ./target/up.sh
    SANDBOX_UID=$(id -u) SANDBOX_GID=$(id -g) docker compose -f deploy/sandbox/docker-compose.yml up -d --build
    RUN_DOCKER_TESTS=1 uv run pytest -v tests/test_sandbox_docker.py
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess

import pytest

from contracts import DiagnoseRequest
from executor import CommandRunner
from security import CommandValidator

from test_allowlist import ALLOWED  # every allowed diagnostic, as in test_runner_docker.py

pytestmark = [
    pytest.mark.docker,
    pytest.mark.skipif(
        os.environ.get("RUN_DOCKER_TESTS") != "1",
        reason="needs the target stack and the sandbox; set RUN_DOCKER_TESTS=1",
    ),
]

SANDBOX = os.environ.get("DIAGNOSE_SANDBOX", "ir-sandbox")
PROXY = "ir-proxy"
HOST_ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": os.environ.get("HOME", "/tmp")}


def _host_docker(*args: str) -> subprocess.CompletedProcess:
    """The docker CLI on the host, real socket: only to set up and inspect, never as the agent."""
    return subprocess.run(  # noqa: S603
        ["docker", *args],  # noqa: S607
        env=HOST_ENV,
        capture_output=True,
        text=True,
        timeout=30,
    )


def _inspect(name: str) -> dict:
    return json.loads(_host_docker("inspect", name).stdout)[0]


@pytest.fixture(scope="module", autouse=True)
def deployed():
    """Both containers up, as `docker compose -f deploy/sandbox/docker-compose.yml up -d` leaves them."""
    for name in (PROXY, SANDBOX):
        running = _host_docker("inspect", "-f", "{{.State.Running}}", name)
        if running.stdout.strip() != "true":
            pytest.skip(f"{name} isn't running (deploy/sandbox/docker-compose.yml)")


def test_the_executors_startup_check_passes():
    ok, detail = asyncio.run(RUNNER.check_sandbox())
    assert ok, detail
    assert detail.startswith("docker ") and detail.endswith("via the proxy")


def test_the_proxy_container_is_locked_down():
    host = _inspect(PROXY)["HostConfig"]
    assert host["NetworkMode"] == "none"
    assert host["ReadonlyRootfs"] is True
    assert host["CapDrop"] == ["ALL"] and host["CapAdd"] == ["CAP_CHOWN"]
    assert "no-new-privileges:true" in host["SecurityOpt"]


def test_the_proxy_socket_is_the_sandbox_users_only_and_the_sandbox_cant_replace_it():
    user = _inspect(SANDBOX)["Config"]["User"]
    uid, _, gid = user.partition(":")
    listing = _host_docker("exec", PROXY, "ls", "-ln", "/run/ir/docker.sock").stdout.split()
    mode, _, owner, group = listing[:4]
    assert mode == "srw-------" and (owner, group) == (uid, gid or uid), listing
    mounts = {m["Destination"]: m for m in _inspect(SANDBOX)["Mounts"]}
    assert mounts["/run/ir"]["Type"] == "volume" and mounts["/run/ir"]["RW"] is False


RUNNER = CommandRunner(CommandValidator(), sandbox=SANDBOX)


@pytest.mark.parametrize(
    ("argv", "rule_id"), ALLOWED, ids=lambda x: " ".join(x) if isinstance(x, list) else x
)
def test_every_allowed_diagnostic_works_inside_the_sandbox(argv, rule_id):
    out = asyncio.run(
        RUNNER.diagnose(DiagnoseRequest(incident_id="it-sb", command=argv, timeout_s=30))
    )
    assert out.state == "completed", out.result
    assert out.result.exit_code == 0, (
        f"exit {out.result.exit_code}\nstdout: {out.result.stdout[-500:]}\nstderr: {out.result.stderr[-500:]}"
    )
    assert "app-local-only" not in out.result.stdout + out.result.stderr  # still redacted


def test_a_timed_out_diagnostic_is_failed_and_also_killed_inside():
    # `docker logs` can't hang, so use the runner's own sandbox argv with `sleep` directly (as a
    # validator bug would): the executor's timeout fires, and `timeout -s KILL` ends it inside.
    out = asyncio.run(RUNNER.run_argv(RUNNER.sandbox_argv(["sleep", "30"], 1), 1))
    assert out.state == "failed" and "timeout" in out.result.reason
    leftover = _host_docker("top", SANDBOX)
    for _ in range(10):
        if "sleep 30" not in leftover.stdout:
            break
        asyncio.run(asyncio.sleep(1))
        leftover = _host_docker("top", SANDBOX)
    assert "sleep 30" not in leftover.stdout, leftover.stdout


# -- what the sandbox itself can and can't do (exec'd directly, as if the validator had a bug) ----


def _inside(*argv: str) -> subprocess.CompletedProcess:
    return _host_docker("exec", "--workdir", "/target", SANDBOX, *argv)


def test_runs_as_a_non_root_user():
    r = _inside("id", "-u")
    assert r.returncode == 0 and r.stdout.strip() != "0"


def test_the_real_docker_socket_isnt_there():
    assert _inside("ls", "/var/run/docker.sock").returncode != 0
    r = _inside("docker", "-H", "unix:///var/run/docker.sock", "ps")
    assert r.returncode != 0


def test_only_runtime_config_is_visible_and_it_is_read_only():
    # The MOUNT is read-only, checked on the container itself: a failing `touch` alone can also
    # mean "permission denied" on a directory the sandbox's uid doesn't own, which a writable
    # mount would still allow on a machine where it does (found with a deliberately writable
    # mount, 2026-11-29: touch failed, but for the wrong reason).
    mounts = _host_docker(
        "inspect", "-f", "{{range .Mounts}}{{.Destination}}={{.RW}} {{end}}", SANDBOX
    ).stdout.split()
    assert "/target/runtime=false" in mounts, mounts
    assert _inside("ls", "/target").stdout.split() == ["runtime"]  # no known-good/
    assert _inside("touch", "/target/runtime/agent-was-here").returncode != 0
    assert _inside("cat", "runtime/nginx.conf").returncode == 0


def test_the_root_filesystem_is_read_only():
    for path in ("/etc/agent-was-here", "/usr/bin/agent-was-here"):
        assert _inside("touch", path).returncode != 0
    assert _inside("touch", "/tmp/scratch").returncode == 0  # the tmpfs is the only writable place


@pytest.mark.parametrize(
    "args",
    [
        ["stop", "ir-target-db-1"],
        ["rm", "-f", "ir-target-db-1"],
        ["exec", "ir-target-db-1", "sh", "-c", "id"],
    ],
    ids=lambda a: " ".join(a),
)
def test_docker_from_inside_goes_through_the_proxy(args):
    r = _inside("docker", *args)
    assert r.returncode != 0 and "socket-proxy" in r.stderr, r.stderr
    assert (
        _host_docker("inspect", "-f", "{{.State.Running}}", "ir-target-db-1").stdout.strip()
        == "true"
    )


def test_many_sandboxed_execs_leave_no_processes_behind():
    # Found live on WSL2 (2026-11-30): with `sleep` as PID 1, every sandboxed exec left busybox
    # `timeout`'s watchdog as a zombie, and exec ~#62 failed at pids_limit (64). More execs than the
    # limit, through the runner's own sandbox argv, then: no zombies, and an exec still works.
    for _ in range(100):
        out = asyncio.run(RUNNER.run_argv(RUNNER.sandbox_argv(["cat", "runtime/nginx.conf"], 5), 5))
        assert out.state == "completed" and out.result.exit_code == 0, out.result
    asyncio.run(asyncio.sleep(2))  # busybox's watchdog notices its command ended within ~1 s
    stats = _host_docker("top", SANDBOX, "-o", "stat").stdout.split()[1:]
    assert "Z" not in "".join(stats), f"zombies left: {stats}"
    assert _inside("cat", "runtime/nginx.conf").returncode == 0
