# Target stack

The system the incident responder keeps healthy: **proxy (nginx) → api (FastAPI) → db (Postgres) + cache (Redis)**.

```bash
./target/up.sh        # build api images (good + broken), start from known-good, wait healthy
./target/oracle.sh    # exit 0 if healthy (GET /health + POST /visits through the proxy)
./target/reset.sh     # back to known-good from any state
./target/down.sh      # stop and remove containers
source target/lib.sh && tc ps   # docker compose for this stack
```

Needs Docker with compose v2, bash and curl. Runs on WSL2 now and on the GCE VM later; the proxy
is published on `127.0.0.1:8088` only.

| Path | What |
|---|---|
| `docker-compose.yml` | the four services, each at a fixed address on `10.231.17.0/24` (below); every breakable value comes from `runtime/` |
| `known-good/` | committed, correct config: `stack.env`, `api.env`, `nginx.conf`, `redis.conf` |
| `runtime/` | gitignored working copy that faults edit; recreated by `reset.sh` |
| `api/` | the target API and its Dockerfile (`BROKEN=1` build arg makes the bad-release image) |
| `lib.sh` | shared helpers: `tc`, `set_kv`, `edit_in_place`, `wait_healthy` |

`known-good/` doubles as the source for the executor's `restore_config` action: restoring a file
means copying it from `known-good/` into `runtime/` (with `cp`, which keeps the inode, so
bind-mounted files update inside the container).

**Fixed addresses** (proxy `.10`, api `.11`, db `.12`, cache `.13`; 2026-12-04). nginx resolves
`api` once at startup. With Docker's dynamic addresses, a restart of the api while the db was
stopped could take the db's freed address; the db then came back on the api's old one, and nginx
kept proxying to the db (502) until the proxy restarted, even after the correct fix.
`evals/repro/db-after-api-restart.sh` reproduces it (needs the stack up); with fixed addresses
all its cases heal within seconds. A stack started before this change keeps the old
`ir-target_default` network until the next `./target/reset.sh`, which recreates every container
on the new one; the old network can then be removed with
`docker network rm ir-target_default`.
