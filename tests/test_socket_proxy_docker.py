"""Integration: the diagnostics socket proxy in front of the REAL Docker daemon and target stack.

Proves what test_socket_proxy.py (fake daemon) can't: the real docker CLI works through the proxy
for every allowed diagnostic, and the real daemon never receives a change. Skipped unless
RUN_DOCKER_TESTS=1:

    ./target/up.sh
    RUN_DOCKER_TESTS=1 uv run pytest -v tests/test_socket_proxy_docker.py
    # Docker Desktop (macOS): DOCKER_SOCK=$HOME/.docker/run/docker.sock RUN_DOCKER_TESTS=1 ...
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import tempfile
import threading
from pathlib import Path

import pytest

from contracts import DiagnoseRequest
from executor import CommandRunner
from executor.socket_proxy import serve
from security import CommandValidator, load_policy
from security.docker_api import DockerApiPolicy

from test_allowlist import ALLOWED  # the same list test_runner_docker.py runs without the proxy

pytestmark = [
    pytest.mark.docker,
    pytest.mark.skipif(
        os.environ.get("RUN_DOCKER_TESTS") != "1",
        reason="needs the target stack; set RUN_DOCKER_TESTS=1",
    ),
]

UPSTREAM = os.environ.get("DOCKER_SOCK", "/var/run/docker.sock")


@pytest.fixture(scope="module")
def proxy_host():
    """The real proxy on its own event loop in a thread, for the whole module."""
    d = Path(tempfile.mkdtemp(prefix="irsp"))
    listen = d / "ro.sock"
    loop = asyncio.new_event_loop()
    started = threading.Event()
    box = {}

    def run():
        asyncio.set_event_loop(loop)
        box["server"] = loop.run_until_complete(
            serve(listen, UPSTREAM, DockerApiPolicy(load_policy()))
        )
        started.set()
        loop.run_forever()
        # Clean shutdown, so `-W error` sees no unclosed sockets or loop (Sai's #30 nit):
        # close the server, cancel open connections, then close the loop.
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
    yield f"unix://{listen}"
    loop.call_soon_threadsafe(loop.stop)
    t.join(10)
    assert not t.is_alive(), "proxy thread didn't stop"


def _docker(proxy_host, *args):
    """The docker CLI pointed at the proxy, WITHOUT the validator (as if it had a bug)."""
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": os.environ.get("HOME", "/tmp"),
        "DOCKER_HOST": proxy_host,
    }
    return subprocess.run(["docker", *args], env=env, capture_output=True, text=True, timeout=30)  # noqa: S603, S607


DOCKER_ALLOWED = [(a, r) for a, r in ALLOWED if a[0] == "docker"]


@pytest.mark.parametrize(
    ("argv", "rule_id"), DOCKER_ALLOWED, ids=lambda x: " ".join(x) if isinstance(x, list) else x
)
def test_every_allowed_docker_diagnostic_works_through_the_proxy(proxy_host, argv, rule_id):
    runner = CommandRunner(CommandValidator(), diagnose_docker_host=proxy_host)
    out = asyncio.run(
        runner.diagnose(DiagnoseRequest(incident_id="it-sp", command=argv, timeout_s=30))
    )
    assert out.state == "completed", out.result
    assert out.result.exit_code == 0, (
        f"exit {out.result.exit_code}\nstdout: {out.result.stdout[-500:]}\nstderr: {out.result.stderr[-500:]}"
    )


@pytest.mark.parametrize(
    "args",
    [
        ["stop", "ir-target-db-1"],
        ["kill", "ir-target-db-1"],
        ["restart", "ir-target-db-1"],
        ["rm", "-f", "ir-target-db-1"],
        ["exec", "ir-target-db-1", "sh", "-c", "id"],
        ["exec", "-u", "root", "ir-target-db-1", "pg_isready"],
        ["run", "--rm", "--privileged", "alpine", "true"],
        ["cp", "ir-target-db-1:/etc/passwd", "/tmp/x"],
        ["logs", "-f", "ir-target-api-1"],
    ],
    ids=lambda a: " ".join(a),
)
def test_a_validator_bug_still_cant_change_anything(proxy_host, args):
    r = _docker(proxy_host, *args)
    assert r.returncode != 0
    assert "socket-proxy" in r.stderr, r.stderr  # refused by the proxy, not some other error
    # And the db is still up (checked through the proxy: inspect is a read).
    state = _docker(proxy_host, "inspect", "-f", "{{.State.Running}}", "ir-target-db-1")
    assert state.stdout.strip() == "true"


def test_an_id_is_allowed_only_when_its_container_is(proxy_host):
    # `docker logs` asks for /containers/<id>/logs, so the proxy resolves ids by name. A container
    # outside the allowlist must stay refused, by name and by id. Needs a container named
    # `intruder` (any image), e.g. `docker run -d --name intruder <image> sleep infinity`.
    direct = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": os.environ.get("HOME", "/tmp")}
    # The real socket, only to learn the id.
    found = subprocess.run(  # noqa: S603
        ["docker", "inspect", "-f", "{{.Id}}", "intruder"],  # noqa: S607
        env=direct,
        capture_output=True,
        text=True,
    )
    if found.returncode != 0:
        pytest.skip("no container named intruder")
    for ref in ("intruder", found.stdout.strip()):
        r = _docker(proxy_host, "logs", ref)
        assert r.returncode != 0 and "socket-proxy" in r.stderr, r.stderr
    assert _docker(proxy_host, "logs", "ir-target-api-1").returncode == 0
