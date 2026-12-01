# The diagnostics socket proxy (src/executor/socket_proxy.py) as a container, next to the sandbox.
# Build context: the repo root (deploy/sandbox/docker-compose.yml sets it).
#
# WHY a container, not a host process: on macOS, Docker Desktop runs containers in a Linux VM and
# its file sharing doesn't carry unix-socket connections from the Mac into the VM. A proxy on the
# Mac made a socket the sandbox could see but not connect to (Sai's #31 review: 24 of 38 live
# tests failed). In a container, the proxy, its socket (a named volume) and the real
# /var/run/docker.sock are all inside the VM, the same on macOS and on WSL2/Linux.
#
# Only what socket_proxy imports: its own module and executor/'s package init, security/
# (policy + allowlist.yaml), obs/ (logging) and contracts/ (imported by executor/__init__).
# The pins are uv.lock's versions; tests/test_sandbox.py fails if they drift.
FROM python:3.12-alpine

RUN pip install --no-cache-dir \
    pydantic==2.14.4 pydantic-core==2.50.5 pyyaml==6.0.4 \
    annotated-types==0.8.0 typing-extensions==4.16.0 typing-inspection==0.4.5

COPY src/contracts /app/src/contracts
COPY src/obs /app/src/obs
COPY src/security /app/src/security
COPY src/executor /app/src/executor
ENV PYTHONPATH=/app/src PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

# Runs as root: root owns the real /var/run/docker.sock (Linux and Docker Desktop's VM alike), and
# --socket-owner hands the proxy's own socket to the sandbox's user. Compose drops every
# capability except CHOWN, makes the root filesystem read-only and gives it no network.
ENTRYPOINT ["python", "-m", "executor.socket_proxy", "--listen", "/run/ir/docker.sock", "--upstream", "/var/run/docker.sock"]
