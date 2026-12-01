# Walkthrough — the diagnostics socket proxy

What it is and why: `src/executor/socket_proxy.py` (the server) and `src/security/docker_api.py`
(the policy). INTERFACES §2.4 and the DECISIONS row of 2026-11-29 have the details. In one line:
the validator checks the agent's argv, and the proxy checks the Docker API calls that argv turns
into, so a validator bug still can't stop, delete or exec into anything.

## 1. Run it on the host (proxy-only mode; WSL2/Linux)

On macOS a host socket only works for host processes (see §4), so use this mode on WSL2, or use
the sandbox (§4) everywhere.

```bash
./target/up.sh
mkdir -p /tmp/ir-proxy   # must be yours and not group/other-writable, or the proxy refuses it
uv run python -m executor.socket_proxy --listen /tmp/ir-proxy/docker.sock &   # leave it running

# Through the proxy, a read works and a write doesn't:
DOCKER_HOST=unix:///tmp/ir-proxy/docker.sock docker ps -a
DOCKER_HOST=unix:///tmp/ir-proxy/docker.sock docker exec ir-target-db-1 pg_isready -U app
DOCKER_HOST=unix:///tmp/ir-proxy/docker.sock docker stop ir-target-db-1
#   Error response from daemon: socket-proxy: api.endpoint: POST /containers/ir-target-db-1/stop ...
DOCKER_HOST=unix:///tmp/ir-proxy/docker.sock docker exec ir-target-db-1 sh -c id
#   Error response from daemon: socket-proxy: api.exec.program: 'sh' is not allowed in ir-target-db-1 ...
```

## 2. Point the executor's diagnostics at it

```bash
export DIAGNOSE_DOCKER_HOST=unix:///tmp/ir-proxy/docker.sock   # or in .env
uv run python -m executor --port 8080 &
```

Without `DIAGNOSE_DOCKER_HOST`, the executor logs a warning at startup: diagnostics then use the
real socket, with only the validator in front. Remediation always uses the real socket.

## 3. The live tests

```bash
RUN_DOCKER_TESTS=1 uv run pytest -v tests/test_socket_proxy_docker.py
docker run -d --name intruder ir-target-api:good sleep infinity   # optional: the "other container" test
```

- **Every allowed docker diagnostic** from `tests/test_allowlist.py` runs through the proxy and exits 0.
- **Nine commands a validator bug might let through** are all refused by the proxy: stop, kill,
  restart, rm, exec sh, exec as root, run --privileged, cp, logs -f. The db is still running afterwards.
- **A container outside the allowlist** stays refused, both by name and by id.

## 4. The sandbox container (macOS and WSL2)

Diagnostics run inside `ir-sandbox` (`deploy/sandbox/`). Its only Docker access is the proxy,
which runs in its own container, `ir-proxy`, next to it. The two share the proxy's socket through
a named volume, and the sandbox sees only `target/runtime/`, read-only. One command starts both,
proxy first:

```bash
SANDBOX_UID=$(id -u) SANDBOX_GID=$(id -g) docker compose -f deploy/sandbox/docker-compose.yml up -d --build
docker exec ir-sandbox docker ps -a                 # works: through the proxy
docker exec ir-sandbox docker stop ir-target-db-1   # socket-proxy: api.endpoint ...
docker exec ir-sandbox ls /target                   # runtime   (no known-good)

export DIAGNOSE_SANDBOX=ir-sandbox                  # the executor now runs diagnostics in it
uv run python -m executor --port 8080 &
```

**Why the proxy is a container (not a host process):** on macOS, Docker Desktop runs containers
in a Linux VM, and its file sharing doesn't carry unix-socket connections from the Mac into the
VM. With the proxy on the Mac, the sandbox could see the socket but not connect, so every Docker
diagnostic failed (Sai's #31 review). Inside a container, the proxy, its socket and the real
`/var/run/docker.sock` are all in the VM, so it's the same on macOS and on WSL2/Linux.

**The executor checks it at startup:** with `DIAGNOSE_SANDBOX` set, it runs `docker version`
inside the sandbox, the same way every diagnostic runs. If that can't reach the daemon, it logs
`the sandbox can't reach the Docker daemon through the socket proxy` and exits with status 2,
rather than advertising `isolation:sandbox` while every Docker diagnostic fails.

**Uid:** the sandbox runs as `SANDBOX_UID`. The proxy runs as root inside its container, because
root owns `/var/run/docker.sock`, and chowns its 0600 socket to `SANDBOX_UID:SANDBOX_GID`. It has
every capability dropped except CHOWN, a read-only root filesystem and no network. So set both
variables in the same `docker compose` command, as above.

Live tests: `RUN_DOCKER_TESTS=1 uv run pytest -v tests/test_sandbox_docker.py`. They use the
deployed `ir-proxy`, not one of their own. The tests cover:
- the executor's startup check passes;
- every allowed diagnostic inside the sandbox;
- a timed-out command is also killed inside;
- not root, no real socket, `runtime/` mounted read-only (checked on the mount itself), a
  read-only root filesystem, and docker writes refused by the proxy;
- the proxy container's lockdown (no network, read-only, only CHOWN), and its socket belonging to
  the sandbox's user only, on a volume the sandbox mounts read-only.

**What's not done:** running on the VM, which waits for the GCP account decision.

## 5. Study (links from memory, not checked this session)

- The Docker Engine API (endpoints, the exec-start connection upgrade): https://docs.docker.com/reference/api/engine/
- Why exposing the Docker socket equals root on the host: https://docs.docker.com/engine/security/#docker-daemon-attack-surface
- HTTP request smuggling (why the proxy refuses chunked and duplicate-length requests, and allows one request per connection): https://portswigger.net/web-security/request-smuggling
