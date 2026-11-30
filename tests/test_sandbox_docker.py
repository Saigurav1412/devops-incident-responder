"""Integration: diagnostics in the REAL sandbox container, behind the REAL socket proxy.

Needs the target stack and the sandbox container (deploy/sandbox/docker-compose.yml). This test
starts the socket proxy itself, in the directory the sandbox mounts. Skipped unless
RUN_DOCKER_TESTS=1:

    ./target/up.sh
    mkdir -p /tmp/ir-proxy
    SANDBOX_UID=$(id -u) SANDBOX_GID=$(id -g) docker compose -f deploy/sandbox/docker-compose.yml up -d --build
    RUN_DOCKER_TESTS=1 uv run pytest -v tests/test_sandbox_docker.py
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import threading
from pathlib import Path

import pytest

from contracts import DiagnoseRequest
from executor import CommandRunner
from executor.socket_proxy import serve
from security import CommandValidator, load_policy
from security.docker_api import DockerApiPolicy

from test_allowlist import ALLOWED  # every allowed diagnostic, as in test_runner_docker.py

pytestmark = [
    pytest.mark.docker,
    pytest.mark.skipif(
        os.environ.get("RUN_DOCKER_TESTS") != "1",
        reason="needs the target stack and the sandbox; set RUN_DOCKER_TESTS=1",
    ),
]

SANDBOX = os.environ.get("DIAGNOSE_SANDBOX", "ir-sandbox")
PROXY_SOCKET = Path(os.environ.get("PROXY_DIR", "/tmp/ir-proxy")) / "docker.sock"
UPSTREAM = os.environ.get("DOCKER_SOCK", "/var/run/docker.sock")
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


@pytest.fixture(scope="module", autouse=True)
def proxy():
    """The real socket proxy at the path the sandbox mounts, on its own loop in a thread."""
    running = _host_docker("inspect", "-f", "{{.State.Running}}", SANDBOX)
    if running.stdout.strip() != "true":
        pytest.skip(
            f"sandbox container {SANDBOX} isn't running (deploy/sandbox/docker-compose.yml)"
        )
    loop = asyncio.new_event_loop()
    started, box = threading.Event(), {}

    def run():
        asyncio.set_event_loop(loop)
        box["server"] = loop.run_until_complete(
            serve(PROXY_SOCKET, UPSTREAM, DockerApiPolicy(load_policy()))
        )
        started.set()
        loop.run_forever()
        # Clean shutdown, so `-W error` sees no unclosed sockets or loop (Sai's #30 nit).
        box["server"].close()
        loop.run_until_complete(box["server"].wait_closed())
        pending = asyncio.all_tasks(loop)
        for task in pending:
            task.cancel()
        loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.close()

    t = threading.Thread(target=run, daemon=True)
    t.start()
    assert started.wait(10), "proxy didn't start"
    # Deployed, the proxy and the sandbox run as the same user (SANDBOX_UID=$(id -u)), so the
    # 0600 socket just works. When the test itself runs as root (a CI or cloud box), hand the
    # socket to the sandbox's uid, as that same-user deployment would have it.
    if os.geteuid() == 0:
        user = _host_docker("inspect", "-f", "{{.Config.User}}", SANDBOX).stdout.strip()
        uid, _, gid = user.partition(":")
        if uid.isdigit() and uid != "0":
            os.chown(PROXY_SOCKET, int(uid), int(gid or uid))
    yield
    loop.call_soon_threadsafe(loop.stop)
    t.join(10)
    assert not t.is_alive(), "proxy thread didn't stop"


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
