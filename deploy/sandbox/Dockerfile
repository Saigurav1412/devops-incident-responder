# The diagnostics sandbox (INTERFACES §2.4): the binaries the allowlist permits, and nothing that
# can change the system. The executor validates every argv first, then runs it here with
# `docker exec` (src/executor/runner.py, sandbox_argv).
#
#   docker-cli  `docker ps/logs/inspect/stats/exec`, talking ONLY to the filtering socket proxy
#               (DOCKER_HOST, set in docker-compose.yml; the real socket is never mounted)
#   curl        the allowlisted health URL (>= 7.76 for --fail-with-body)
#   procps      `free -m`, `uptime`; `df`, `cat` and `timeout` come with the base image
#
# busybox's sh is still in the image. Nothing runs it: the executor only `docker exec`s argv the
# validator allowed (no shells, no paths as binaries), and this container can't exec into the
# target's containers except through the proxy, which allows only the allowlisted programs.
# Pinned minor version; rebuild to update.
FROM alpine:3.20

RUN apk add --no-cache docker-cli curl procps

# docker-compose.yml sets `init: true`: busybox's `timeout` (used by sandbox_argv) leaves a
# watchdog process behind per exec, and only an init as PID 1 reaps it.
#
# The container runs as the executor's uid (docker-compose.yml `user:`), so it can open the proxy
# socket, which the proxy creates with mode 0600. HOME is a tmpfs: the docker CLI may want to
# write ~/.docker, and the root filesystem is read-only.
ENV HOME=/tmp
WORKDIR /target
CMD ["sleep", "infinity"]
