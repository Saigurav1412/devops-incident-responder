"""The diagnostics socket proxy (executor/socket_proxy.py) against a FAKE Docker daemon. No Docker.

The fake daemon is a unix-socket server that records every byte it receives. So these tests show
what reaches the daemon, not only what the client gets back: a denied request must reach it as
nothing at all, and a second request smuggled behind an allowed one must not reach it either.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import tempfile
from pathlib import Path

import pytest

from executor.runner import CommandRunner
from executor.socket_proxy import serve
from security import CommandValidator, load_policy
from security.docker_api import DockerApiPolicy

POLICY = DockerApiPolicy(load_policy())
EXEC_ID = "b" * 64


class FakeDaemon:
    """Behaves like dockerd where it matters for smuggling, and records every byte it receives.

    - Upgrades ONLY `POST /exec/<EXEC_ID>/start` with `Upgrade: tcp` (101, then a raw stream).
      An unknown exec id gets a 404 like any other error.
    - Keeps the connection open after answering, unless the request said `Connection: close`,
      and answers pipelined requests as they come: that's what lets a smuggled request through
      if the proxy forwards more than one.
    - A request with `X-Test-Idle-Stream: 1` gets an open, idle stream (a follow on a quiet
      container), to test that a client disconnect closes the upstream connection.
    (The first version upgraded ANY request carrying `Upgrade: tcp`, more lenient than dockerd,
    which is why it missed Sai's smuggling probe on #30.)
    """

    def __init__(self, names=None) -> None:
        self.received = bytearray()
        self.connections = 0
        self.names = names or {}  # container id -> name, for the proxy's id lookups
        self.stream_closed = asyncio.Event()  # set when a /logs stream's client went away

    async def handle(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        self.connections += 1
        try:
            while True:
                try:
                    head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 0.5)
                except (TimeoutError, asyncio.IncompleteReadError):
                    return
                self.received += head
                length = 0
                for line in head.decode("latin-1").split("\r\n"):
                    if line.lower().startswith("content-length:"):
                        length = int(line.split(":", 1)[1])
                if length:
                    self.received += await r.readexactly(length)
                first_line = head.split(b"\r\n", 1)[0]
                keep_alive = b"connection: close" not in head.lower()
                if (
                    first_line.startswith(b"POST ")
                    and b"/exec/" in first_line
                    and b"/start " in first_line
                ):
                    if f"/exec/{EXEC_ID}/start".encode() in first_line and b"Upgrade: tcp" in head:
                        w.write(
                            b"HTTP/1.1 101 UPGRADED\r\nConnection: Upgrade\r\nUpgrade: tcp\r\n\r\n"
                        )
                        w.write(b"exec output\n")
                        await w.drain()
                        data = await r.read(100)  # whatever the client streams after the upgrade
                        self.received += data
                        return
                    w.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 2\r\n\r\n{}")
                    await w.drain()
                    if not keep_alive:
                        return
                    continue
                if first_line.startswith(b"GET /containers/") and first_line.endswith(
                    b"/json HTTP/1.1"
                ):
                    # The proxy resolving an id: answer like dockerd (chunked), from `names`.
                    ref = first_line.split(b"/")[2].decode()
                    if ref not in self.names:
                        w.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 2\r\n\r\n{}")
                        await w.drain()
                        return
                    body = json.dumps({"Id": ref, "Name": "/" + self.names[ref]}).encode()
                    w.write(
                        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
                        + b"%x\r\n" % len(body)
                        + body
                        + b"\r\n0\r\n\r\n"
                    )
                    await w.drain()
                    return
                if b"x-test-idle-stream: 1" in head.lower():
                    # Like `logs?follow=1` on a quiet container: one line, then nothing, with the
                    # connection held open. The proxy never writes again, so it only notices a
                    # gone client if it watches the client side. We see it as EOF on our side.
                    w.write(
                        b"HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\n\r\nlog line\n"
                    )
                    await w.drain()
                    await r.read()  # returns when the proxy closes its upstream connection
                    self.stream_closed.set()
                    return
                body = json.dumps({"ok": True}).encode()
                w.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
                await w.drain()
                if not keep_alive:
                    # Like dockerd with Connection: close: answer, then stop. Read briefly anyway:
                    # anything the proxy forwarded after the request still lands in `received`.
                    try:
                        self.received += await asyncio.wait_for(r.read(1000), 0.2)
                    except TimeoutError:
                        pass
                    return
        finally:
            w.close()


@pytest.fixture
def sockets():
    # Short paths: unix socket paths are limited to ~104 bytes on macOS.
    d = Path(tempfile.mkdtemp(prefix="irsp"))
    yield d / "up.sock", d / "ro.sock"
    for p in d.iterdir():
        p.unlink()
    d.rmdir()


async def _exchange(
    sockets, raw: bytes, *, then: bytes = b"", read_timeout: float = 2.0, names=None
):
    """Start daemon + proxy, send `raw` (and `then` after the response started), return
    (what the client got, the daemon)."""
    up, ro = sockets
    daemon = FakeDaemon(names)
    up_server = await asyncio.start_unix_server(daemon.handle, path=str(up))
    proxy = await serve(ro, str(up), POLICY)
    try:
        r, w = await asyncio.open_unix_connection(str(ro))
        w.write(raw)
        await w.drain()
        first = await asyncio.wait_for(r.read(4096), read_timeout)
        if then:
            w.write(then)
            await w.drain()
        rest = b""
        try:
            while chunk := await asyncio.wait_for(r.read(4096), read_timeout):
                rest += chunk
        except TimeoutError:
            pass
        w.close()
        return first + rest, daemon
    finally:
        proxy.close()
        up_server.close()


def req(method, target, body=b"", extra=""):
    head = f"{method} {target} HTTP/1.1\r\nHost: docker\r\n{extra}"
    if body:
        head += f"Content-Length: {len(body)}\r\nContent-Type: application/json\r\n"
    return head.encode() + b"\r\n" + body


def test_allowed_request_reaches_the_daemon_with_connection_close(sockets):
    got, daemon = asyncio.run(
        _exchange(
            sockets, req("GET", "/v1.47/containers/json?all=1", extra="Connection: keep-alive\r\n")
        )
    )
    assert got.startswith(b"HTTP/1.1 200 OK") and b'{"ok": true}' in got
    sent = bytes(daemon.received).decode()
    assert sent.startswith("GET /v1.47/containers/json?all=1 HTTP/1.1\r\n")
    assert "Connection: close" in sent and "keep-alive" not in sent


def test_denied_request_never_reaches_the_daemon(sockets):
    got, daemon = asyncio.run(
        _exchange(sockets, req("POST", "/v1.47/containers/ir-target-db-1/stop"))
    )
    assert got.startswith(b"HTTP/1.1 403 Forbidden")
    message = json.loads(got.split(b"\r\n\r\n", 1)[1])["message"]
    assert message.startswith("socket-proxy: api.endpoint:")  # what `docker` prints to the agent
    assert daemon.connections == 0 and daemon.received == b""


def test_a_shell_exec_is_refused_before_the_daemon(sockets):
    body = json.dumps({"Cmd": ["sh", "-c", "id"], "AttachStdout": True}).encode()
    got, daemon = asyncio.run(
        _exchange(sockets, req("POST", "/v1.47/containers/ir-target-db-1/exec", body))
    )
    assert got.startswith(b"HTTP/1.1 403") and b"api.exec.program" in got
    assert daemon.connections == 0


def test_a_request_smuggled_behind_an_allowed_one_is_not_forwarded(sockets):
    # Pipelining: an allowed GET, and in the same write a POST that would stop the db. The
    # proxy forwards one request per connection, so the POST must never reach the daemon.
    smuggled = req("POST", "/v1.47/containers/ir-target-db-1/stop")
    raw = req("GET", "/_ping") + smuggled
    got, daemon = asyncio.run(_exchange(sockets, raw))
    assert got.startswith(b"HTTP/1.1 200")
    assert b"/stop" not in bytes(daemon.received)


def test_bytes_sent_after_an_allowed_response_are_not_forwarded(sockets):
    got, daemon = asyncio.run(
        _exchange(
            sockets, req("GET", "/_ping"), then=req("DELETE", "/v1.47/containers/ir-target-db-1")
        )
    )
    assert b"DELETE" not in bytes(daemon.received)


def test_exec_start_upgrade_streams_both_ways(sockets):
    raw = req(
        "POST",
        f"/v1.47/exec/{EXEC_ID}/start",
        b'{"Detach":false}',
        extra="Connection: Upgrade\r\nUpgrade: tcp\r\n",
    )
    got, daemon = asyncio.run(_exchange(sockets, raw, then=b"stdin-bytes"))
    assert got.startswith(b"HTTP/1.1 101") and b"exec output" in got
    sent = bytes(daemon.received)
    assert b"Connection: Upgrade" in sent and sent.endswith(b"stdin-bytes")


@pytest.mark.parametrize(
    ("raw", "status"),
    [
        (b"GET /_ping HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n", b"411"),
        (b"GET /_ping HTTP/1.1\r\nContent-Length: 1\r\nContent-Length: 2\r\n\r\nxx", b"400"),
        (b"GET /_ping HTTP/1.1\r\nContent-Length: -1\r\n\r\n", b"400"),
        (b"GARBAGE\r\n\r\n", b"400"),
        (b"GET /_ping HTTP/1.1\r\nX: " + b"a" * 20000 + b"\r\n\r\n", b"431"),
    ],
    ids=["chunked", "two-lengths", "negative-length", "bad-line", "huge-head"],
)
def test_requests_the_proxy_cant_parse_safely_are_refused(sockets, raw, status):
    got, daemon = asyncio.run(_exchange(sockets, raw))
    assert got.split(b" ")[1] == status
    assert daemon.connections == 0


def test_the_listen_socket_is_only_for_its_owner(sockets):
    async def run():
        up, ro = sockets
        server = await serve(ro, str(up), POLICY)
        mode = stat.S_IMODE(os.stat(ro).st_mode)
        server.close()
        return mode

    assert asyncio.run(run()) == 0o600


# -- the runner sends only DIAGNOSTICS through the proxy ------------------------------------------


def test_diagnostics_get_the_proxy_docker_host_and_remediation_keeps_its_own():
    runner = CommandRunner(
        CommandValidator(),
        env={"DOCKER_HOST": "unix:///var/run/docker.sock", "HOME": "/home/x"},
        diagnose_docker_host="unix:///run/ir/docker-ro.sock",
    )
    assert runner.diagnose_env["DOCKER_HOST"] == "unix:///run/ir/docker-ro.sock"
    assert (
        runner.env["DOCKER_HOST"] == "unix:///var/run/docker.sock"
    )  # what run_argv uses by default
    assert runner.diagnose_env["HOME"] == "/home/x"


def test_without_a_proxy_diagnostics_use_the_executors_env():
    runner = CommandRunner(CommandValidator(), env={"DOCKER_HOST": "unix:///var/run/docker.sock"})
    assert runner.diagnose_env == runner.env


def test_diagnose_runs_with_the_proxy_env(tmp_path):
    # Through the real diagnose(): `env` must show the proxy's DOCKER_HOST. `env` isn't in the
    # allowlist, so swap in a validator that allows it; process execution is real (/usr/bin/env).
    from contracts import DiagnoseRequest
    from security.allowlist import Decision

    class AllowEnv:
        def check(self, argv):
            return Decision(True, "test.env", "allowed", tuple(argv))

    runner = CommandRunner(
        AllowEnv(), target_dir=tmp_path, env={}, diagnose_docker_host="unix:///run/ir/x.sock"
    )
    out = asyncio.run(runner.diagnose(DiagnoseRequest(incident_id="i", command=["env"])))
    assert "DOCKER_HOST=unix:///run/ir/x.sock" in out.result.stdout
    plain = asyncio.run(runner.run_argv(["env"], 5))
    assert "DOCKER_HOST" not in plain.result.stdout


def test_diagnose_docker_host_must_be_a_unix_socket_url():
    from config import Settings

    assert Settings(
        _env_file=None, diagnose_docker_host="unix:///run/ir/docker-ro.sock"
    ).diagnose_docker_host
    for bad in ("tcp://0.0.0.0:2375", "unix:///run/ir/x.sock;rm", "/run/ir/x.sock"):
        with pytest.raises(ValueError):
            Settings(_env_file=None, diagnose_docker_host=bad)


API_ID, OTHER_ID = "c" * 64, "d" * 64


def test_logs_by_id_are_allowed_when_the_id_is_an_allowlisted_container(sockets):
    # `docker logs <name>` asks for /containers/<id>/logs (seen live, docker 29).
    got, daemon = asyncio.run(
        _exchange(
            sockets,
            req("GET", f"/v1.47/containers/{API_ID}/logs?stdout=1"),
            names={API_ID: "ir-target-api-1"},
        )
    )
    assert got.startswith(b"HTTP/1.1 200")
    assert f"GET /v1.47/containers/{API_ID}/logs".encode() in bytes(daemon.received)


@pytest.mark.parametrize(
    "names", [{OTHER_ID: "someone-else"}, {}], ids=["other-container", "unknown-id"]
)
def test_logs_by_id_of_any_other_container_are_refused(sockets, names):
    got, daemon = asyncio.run(
        _exchange(sockets, req("GET", f"/v1.47/containers/{OTHER_ID}/logs"), names=names)
    )
    assert got.startswith(b"HTTP/1.1 403") and b"api.container" in got
    assert b"/logs" not in bytes(daemon.received)  # only the proxy's own lookup reached it


def test_an_id_never_unlocks_a_write(sockets):
    got, daemon = asyncio.run(
        _exchange(
            sockets,
            req("POST", f"/v1.47/containers/{API_ID}/stop"),
            names={API_ID: "ir-target-api-1"},
        )
    )
    assert got.startswith(b"HTTP/1.1 403") and b"/stop" not in bytes(daemon.received)


# -- Sai's probes on #30 (2026-11-30) -------------------------------------------------------------


def test_an_upgrade_header_on_a_normal_request_cant_smuggle_a_second_one(sockets):
    # Sai's bypass: an allowed GET with `Connection: Upgrade` + `Upgrade: tcp`, then `GET /info`
    # pipelined. dockerd answers the GET normally and keeps reading, so if the proxy honours the
    # upgrade, /info reaches the daemon unchecked.
    raw = req("GET", "/_ping", extra="Connection: Upgrade\r\nUpgrade: tcp\r\n") + req(
        "GET", "/v1.47/info"
    )
    got, daemon = asyncio.run(_exchange(sockets, raw))
    assert got.startswith(b"HTTP/1.1 200")
    sent = bytes(daemon.received)
    assert b"/info" not in sent
    assert b"Upgrade" not in sent and b"Connection: close" in sent


def test_an_exec_start_the_daemon_refuses_doesnt_open_a_stream(sockets):
    # An unknown exec id: dockerd answers 404 (no 101) and keeps the connection. Bytes after it
    # must not be forwarded.
    other = "e" * 64
    raw = req(
        "POST", f"/v1.47/exec/{other}/start", b"{}", extra="Connection: Upgrade\r\nUpgrade: tcp\r\n"
    )
    got, daemon = asyncio.run(
        _exchange(sockets, raw, then=req("DELETE", "/v1.47/containers/ir-target-db-1"))
    )
    assert got.startswith(b"HTTP/1.1 404")
    assert b"DELETE" not in bytes(daemon.received)


@pytest.mark.parametrize(
    "raw",
    [
        b"GET /_ping HTTP/1.1\r\nX-A: one\nGET /v1.47/info HTTP/1.1\r\n\r\n",
        b"GET /_ping HTTP/1.1\r\nX-A: one\rtwo\r\n\r\n",
        b"GET /_ping\n HTTP/1.1\r\n\r\n",
    ],
    ids=["bare-LF-in-header", "bare-CR-in-header", "LF-in-request-line"],
)
def test_bare_cr_or_lf_inside_the_head_is_refused(sockets, raw):
    got, daemon = asyncio.run(_exchange(sockets, raw))
    assert got.split(b" ")[1] == b"400" and daemon.connections == 0


def test_a_client_that_goes_away_stops_an_open_stream(sockets):
    # Sai's side finding: a stream left open (a follow that got through, or a slow logs read)
    # kept a proxy task and a daemon connection after the client disconnected.
    async def run():
        up, ro = sockets
        daemon = FakeDaemon()
        up_server = await asyncio.start_unix_server(daemon.handle, path=str(up))
        proxy = await serve(ro, str(up), POLICY)
        try:
            r, w = await asyncio.open_unix_connection(str(ro))
            w.write(
                req(
                    "GET",
                    "/v1.47/containers/ir-target-api-1/logs?stdout=1",
                    extra="X-Test-Idle-Stream: 1\r\n",
                )
            )
            await w.drain()
            assert (await r.read(64)).startswith(b"HTTP/1.1 200")
            w.close()  # the client gives up
            await asyncio.wait_for(daemon.stream_closed.wait(), 3)
        finally:
            proxy.close()
            up_server.close()

    asyncio.run(run())


# -- the listen directory and the socket's owner (Sai's #31 review) -----------------------------


def test_a_listen_directory_others_can_write_is_refused(tmp_path):
    d = tmp_path / "shared"
    d.mkdir()
    d.chmod(0o777)  # e.g. a /tmp/ir-proxy someone else could put their own socket into

    async def go():
        await serve(d / "docker.sock", str(tmp_path / "up.sock"), POLICY)

    with pytest.raises(PermissionError, match="writable by group or others"):
        asyncio.run(go())
    assert not (d / "docker.sock").exists()


def test_a_listen_directory_owned_by_someone_else_is_refused(tmp_path, monkeypatch):
    import executor.socket_proxy as sp

    d = tmp_path / "theirs"
    d.mkdir(mode=0o755)
    monkeypatch.setattr(sp.os, "geteuid", lambda: d.stat().st_uid + 1)  # we are not its owner
    with pytest.raises(PermissionError, match="belongs to uid"):
        sp._check_listen_dir(d)


def test_a_private_or_0755_directory_is_accepted(tmp_path):
    import executor.socket_proxy as sp

    for mode in (0o700, 0o755):  # serve()'s own mkdir, and `mkdir -p` / Docker's named volume
        d = tmp_path / f"d{mode:o}"
        d.mkdir()
        d.chmod(mode)
        sp._check_listen_dir(d)


def test_socket_owner_chowns_the_socket_and_keeps_it_0600(sockets, monkeypatch):
    import executor.socket_proxy as sp

    seen = []
    monkeypatch.setattr(sp.os, "chown", lambda path, uid, gid: seen.append((Path(path), uid, gid)))
    upstream, listen = sockets
    # The short-path fixture: macOS's pytest tmp_path (/private/var/folders/...) is past the
    # 104-byte AF_UNIX limit (Sai's #31 review). Asserted, so Linux CI catches a regression too.
    assert len(str(listen).encode()) < 104

    async def go():
        server = await serve(listen, str(upstream), POLICY, socket_owner=(1000, 1001))
        mode = listen.stat().st_mode & 0o777
        server.close()
        await server.wait_closed()
        return mode

    assert asyncio.run(go()) == 0o600
    assert seen == [(listen, 1000, 1001)]


@pytest.mark.parametrize(
    ("value", "want"), [("1000:1001", (1000, 1001)), ("501", (501, 501)), ("1000:", (1000, 1000))]
)
def test_socket_owner_parses_uid_gid(value, want):
    from executor.socket_proxy import _owner

    assert _owner(value) == want


@pytest.mark.parametrize("bad", ["", "me:x", ":1000", "1000:g"])
def test_socket_owner_rejects_non_numbers(bad):
    import argparse

    from executor.socket_proxy import _owner

    with pytest.raises(argparse.ArgumentTypeError):
        _owner(bad)
