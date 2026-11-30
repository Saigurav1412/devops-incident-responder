"""A filtering proxy in front of the Docker socket, for diagnostics (INTERFACES §2.4 sandbox).

    uv run python -m executor.socket_proxy --listen /tmp/ir-docker-ro.sock
    DIAGNOSE_DOCKER_HOST=unix:///tmp/ir-docker-ro.sock uv run python -m executor ...

WHAT: listens on a unix socket, and for every HTTP request the docker CLI sends, asks
      `security.docker_api.DockerApiPolicy` whether it may pass. Allowed requests go to the real
      socket; denied ones get `403 {"message": "socket-proxy: <rule_id>: <reason>"}`, which the
      CLI prints as "Error response from daemon: ...", so the agent sees why.
      The executor points ONLY diagnostics at it (Settings.diagnose_docker_host). Remediation
      keeps the real socket: it has to restart and recreate containers.
WHY:  so a diagnostic can't change the system even if the command validator had a bug. The
      validator checks the argv; this checks the API calls the argv turned into.
HOW:  one request per client connection, parsed just enough to decide:
        1. read the request head (≤ 16 KiB) and a Content-Length body (≤ 64 KiB). Chunked
           request bodies are refused: the docker CLI sends Content-Length for its JSON bodies.
        2. decide. Denied -> 403, close; nothing reaches the daemon.
        3. allowed, normal request: forward it with `Connection: close`, copy the response back,
           close. Anything else the client sends on that connection is NOT forwarded: a second,
           pipelined request must not ride an approved one past the filter.
        4. allowed upgrade (POST /exec/<id>/start: the CLI asks for a raw stream): forward, then
           copy bytes both ways until either side closes. That stream is the exec's stdin and
           output; stdin is off (the policy refuses AttachStdin), so client bytes are ignored.
      The listen socket is created with mode 0600: only the executor's user may connect.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
from pathlib import Path

from obs.logging import configure_logging, get_logger
from security import load_policy
from security.docker_api import MAX_BODY_BYTES, DockerApiPolicy

log = get_logger(__name__)

MAX_HEAD_BYTES = 16 * 1024
READ_TIMEOUT_S = 10.0  # for the request head and body; responses (logs, stats) stream freely
DEFAULT_UPSTREAM = "/var/run/docker.sock"


class _BadRequest(Exception):
    def __init__(self, status: int, rule_id: str, reason: str) -> None:
        super().__init__(reason)
        self.status, self.rule_id, self.reason = status, rule_id, reason


def _parse_head(head: bytes) -> tuple[str, str, str, list[tuple[str, str]]]:
    try:
        text = head.decode("latin-1")
    except UnicodeDecodeError as exc:  # latin-1 decodes any byte; kept for clarity
        raise _BadRequest(400, "api.http", "undecodable request head") from exc
    lines = text.split("\r\n")
    parts = lines[0].split(" ")
    if len(parts) != 3 or not parts[2].startswith("HTTP/1."):
        raise _BadRequest(400, "api.http", "malformed request line")
    method, target, version = parts
    headers: list[tuple[str, str]] = []
    for line in lines[1:]:
        if not line:
            continue
        name, sep, value = line.partition(":")
        if not sep or not name or name != name.strip():
            raise _BadRequest(400, "api.http", "malformed header")
        headers.append((name, value.strip()))
    return method, target, version, headers


def _header(headers: list[tuple[str, str]], name: str) -> str | None:
    found = [v for k, v in headers if k.lower() == name]
    if len(found) > 1:
        # Two Content-Length (or Transfer-Encoding) headers is a classic smuggling setup.
        raise _BadRequest(400, "api.http", f"duplicate {name} header")
    return found[0] if found else None


def _response(status: int, reason: str, message: str) -> bytes:
    body = json.dumps({"message": f"socket-proxy: {message}"}).encode()
    return (
        f"HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
    ).encode() + body


def _dechunk(data: bytes) -> bytes:
    """Decode a chunked HTTP body (only used for the daemon's own inspect answer)."""
    out = bytearray()
    while data:
        size_line, _, data = data.partition(b"\r\n")
        size = int(size_line.split(b";")[0] or b"0", 16)
        if size == 0:
            break
        out += data[:size]
        data = data[size + 2 :]
    return bytes(out)


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while chunk := await reader.read(65536):
            writer.write(chunk)
            await writer.drain()
    except (ConnectionError, asyncio.IncompleteReadError):
        pass
    finally:
        with contextlib.suppress(Exception):
            if writer.can_write_eof():
                writer.write_eof()


class SocketProxy:
    def __init__(self, policy: DockerApiPolicy, upstream: str = DEFAULT_UPSTREAM) -> None:
        self.policy = policy
        self.upstream = upstream
        self._names: dict[str, str] = {}  # container id -> name, from the daemon

    async def handle(self, client_r: asyncio.StreamReader, client_w: asyncio.StreamWriter) -> None:
        try:
            await self._handle(client_r, client_w)
        except Exception:  # noqa: BLE001 — one bad connection must not stop the proxy
            log.exception("socket proxy connection failed")
        finally:
            with contextlib.suppress(Exception):
                client_w.close()
                await client_w.wait_closed()

    async def _handle(self, client_r: asyncio.StreamReader, client_w: asyncio.StreamWriter) -> None:
        try:
            head, body, method, target, headers, upgrade = await asyncio.wait_for(
                self._read_request(client_r), READ_TIMEOUT_S
            )
        except _BadRequest as exc:
            log.warning("docker api request refused", extra={"rule_id": exc.rule_id})
            client_w.write(_response(exc.status, "Bad Request", f"{exc.rule_id}: {exc.reason}"))
            await client_w.drain()
            return
        except (TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            return  # client went away or sent garbage slowly: nothing to answer

        aliases = {}
        ref = self.policy.container_ref(target)
        if ref is not None:
            name = await self._container_name(ref)
            if name is not None:
                aliases[ref] = name
        decision = self.policy.check(method, target, body, aliases)
        ctx = {"method": method, "target": target, "rule_id": decision.rule_id}
        if not decision.allowed:
            log.warning("docker api request refused", extra={**ctx, "reason": decision.reason})
            client_w.write(_response(403, "Forbidden", f"{decision.rule_id}: {decision.reason}"))
            await client_w.drain()
            return
        log.info("docker api request allowed", extra=ctx)

        up_r, up_w = await asyncio.open_unix_connection(self.upstream)
        try:
            up_w.write(head + body)
            await up_w.drain()
            if upgrade:
                await asyncio.gather(_copy(up_r, client_w), _copy(client_r, up_w))
            else:
                await _copy(up_r, client_w)  # client -> upstream is NOT copied (see step 3)
        finally:
            with contextlib.suppress(Exception):
                up_w.close()
                await up_w.wait_closed()

    async def _container_name(self, ref: str) -> str | None:
        """Ask the daemon which container an id is (a read: GET /containers/<id>/json).

        WHY: `docker logs <name>` calls /containers/<ID>/logs, so an id must be allowed exactly
        when its container's name is. Cached: ids never change meaning (a recreated container
        gets a new id). None if the daemon doesn't know it or answers oddly.
        """
        if ref in self._names:
            return self._names[ref]
        try:
            r, w = await asyncio.open_unix_connection(self.upstream)
            w.write(
                f"GET /containers/{ref}/json HTTP/1.1\r\nHost: docker\r\nConnection: close\r\n\r\n".encode()
            )
            await w.drain()
            raw = await asyncio.wait_for(r.read(-1), READ_TIMEOUT_S)
            w.close()
        except (OSError, TimeoutError):
            return None
        head, _, body = raw.partition(b"\r\n\r\n")
        if not head.startswith(b"HTTP/1.1 200"):
            return None
        if b"transfer-encoding: chunked" in head.lower():
            body = _dechunk(body)
        try:
            name = json.loads(body).get("Name", "")
        except (ValueError, AttributeError):
            return None
        name = name.lstrip("/") if isinstance(name, str) else ""
        if not name:
            return None
        self._names[ref] = name
        return name

    async def _read_request(self, reader: asyncio.StreamReader):
        try:
            raw = await reader.readuntil(b"\r\n\r\n")
        except asyncio.LimitOverrunError as exc:
            raise _BadRequest(431, "api.http", "request head too large") from exc
        method, target, version, headers = _parse_head(raw[:-4])
        if _header(headers, "transfer-encoding") is not None:
            raise _BadRequest(411, "api.http", "chunked request bodies are not accepted")
        length_text = _header(headers, "content-length") or "0"
        if not length_text.isdigit():
            raise _BadRequest(400, "api.http", "bad Content-Length")
        length = int(length_text)
        if length > MAX_BODY_BYTES:
            raise _BadRequest(413, "api.body", "request body too large")
        body = await reader.readexactly(length) if length else b""

        connection = (_header(headers, "connection") or "").lower()
        upgrade = "upgrade" in connection and _header(headers, "upgrade") is not None
        # Rebuild the head: keep the client's headers except Connection, which we set.
        kept = [(k, v) for k, v in headers if k.lower() not in ("connection", "keep-alive")]
        kept.append(("Connection", "Upgrade" if upgrade else "close"))
        new_head = f"{method} {target} {version}\r\n" + "".join(f"{k}: {v}\r\n" for k, v in kept)
        return new_head.encode("latin-1") + b"\r\n", body, method, target, headers, upgrade


async def serve(listen: Path, upstream: str, policy: DockerApiPolicy) -> asyncio.base_events.Server:
    """Start the proxy on a fresh unix socket at `listen` (mode 0600). Returns the server."""
    # The parent directory is what the sandbox container mounts (deploy/sandbox/), so it must
    # exist; 0700, like the socket itself, is for the executor's user only.
    listen.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with contextlib.suppress(FileNotFoundError):
        listen.unlink()  # a stale socket from a previous run
    proxy = SocketProxy(policy, upstream)
    old_umask = os.umask(0o177)  # the socket file is created 0600
    try:
        server = await asyncio.start_unix_server(
            proxy.handle, path=str(listen), limit=MAX_HEAD_BYTES
        )
    finally:
        os.umask(old_umask)
    return server


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="python -m executor.socket_proxy", description=__doc__.split("\n")[0]
    )
    p.add_argument("--listen", type=Path, required=True, help="unix socket path to create")
    p.add_argument("--upstream", default=DEFAULT_UPSTREAM, help="the real Docker socket")
    args = p.parse_args(argv)
    configure_logging("INFO")
    policy = DockerApiPolicy(load_policy())

    async def run() -> None:
        server = await serve(args.listen, args.upstream, policy)
        log.info(
            "socket proxy listening", extra={"listen": str(args.listen), "upstream": args.upstream}
        )
        async with server:
            await server.serve_forever()

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
