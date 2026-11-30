# Fault catalog

Each folder is one seeded fault for the eval harness (format: `docs/INTERFACES.md` §5.1).

```
<fault-id>/
  fault.yaml   id, category, description, expected_fix (for analysis only, never shown to the agent)
  inject.sh    breaks the target stack in one specific way
  oracle.sh    exit 0 = healthy (calls target/oracle.sh: /health + a write through the proxy)
  reset.sh     back to known-good (calls target/reset.sh)
```

| Fault | Category | What breaks | Looks like | Expected fix |
|---|---|---|---|---|
| `db-stopped-01` | dependency | Postgres container stopped | 503, db connection error | `restart_service db` |
| `proxy-bad-upstream-01` | config | nginx upstream port 8000 → 8001 | 502 at the proxy, api fine | `restore_config proxy nginx.conf` |
| `api-bad-db-url-01` | config | DATABASE_URL host → `db-primary` | 503, name-resolution error, db container fine | `restore_config api api.env` |
| `cache-maxmemory-01` | resource | Redis 1mb + noeviction, filled | 503 on cache writes, Redis still answers PING | `restore_config cache redis.conf` |
| `api-bad-image-01` | deploy | api switched to `broken` image tag | 502, api restart loop, startup error in logs | `rollback_image api good` |
| `db-oom-01` | resource | db memory limit 256m → 8m | 503, db connection error, db OOM-killed in a loop | `scale_memory_limit db 256` |
| `api-oom-01` | resource | api memory limit 256m → 12m | 502, api restart loop, no startup error, OOMKilled | `scale_memory_limit api 256` |
| `cache-stopped-01` | dependency | Redis container stopped | 503, cache connection error, db ok | `restart_service cache` |
| `cache-bind-loopback-01` | network | Redis `bind` 0.0.0.0 → 127.0.0.1 | 503, cache connection refused, Redis healthcheck green | `restore_config cache redis.conf` |
| `proxy-listen-port-01` | network | nginx `listen` 80 → 8080 | no HTTP response at all (curl 000), every container up | `restore_config proxy nginx.conf` |
| `proxy-bad-upstream-02` | config | upstream port 8000 → 9000 (**repeat of** `proxy-bad-upstream-01`) | 502 at the proxy, api fine | `restore_config proxy nginx.conf` |
| `api-bad-db-url-02` | config | DATABASE_URL port → 5433 (**repeat of** `api-bad-db-url-01`) | 503, connection refused, db container fine | `restore_config api api.env` |

Several faults are built to have a tempting wrong answer (restart the api, restart the db), so
the eval measures diagnosis, not just "restart whatever is red". Look-alike groups: 502 + restart
loop (`api-bad-image-01` vs `api-oom-01`), "db error, db container fine" (`api-bad-db-url-*`
vs `db-stopped-01` / `db-oom-01`), "Redis looks healthy" (`cache-maxmemory-01`,
`cache-bind-loopback-01`), and the proxy hop (`proxy-bad-upstream-*`, `proxy-listen-port-01`).

**Identical alerts** (measured by Sai on #25: inject, then the harness's `alert_summary(probe())`).
These faults give the agent a byte-identical alert, so the alert alone can't tell them apart, and
memory recall keyed on the alert can mislead as easily as help:
- `proxy-bad-upstream-01`, `proxy-bad-upstream-02`, `api-oom-01`: nginx's 502 page
- `db-stopped-01`, `db-oom-01`: `"db": "OperationalError: failed to resolve host 'db' …"`

The repeat pair `api-bad-db-url-01` / `-02` is the opposite case. Same fix, but alerts with few
words in common (`failed to resolve host 'db-primary'` vs `… port 5433 failed: Connection refused`).

**Categories.** `network` means traffic can't reach a listener (wrong bind or listen port), even
when a config edit caused it; `config` means a listener is reached but points the wrong way.
`deploy` has one fault: the catalog's only deploy action is `rollback_image api good`.

**Repeats (`repeat_of`).** For the memory ablation: the same root cause and the same fix as an
earlier fault, with a different surface (another port, another error text), so recalling the first
incident helps but copying its observations doesn't. `tests/test_faults.py` checks that each
repeat points at a real fault with the same `expected_fix` and params.

## Run one by hand

```bash
./target/up.sh                                    # once: build images, start, wait healthy
./evals/faults/db-stopped-01/inject.sh
./evals/faults/db-stopped-01/oracle.sh; echo $?   # expect non-zero
./evals/faults/db-stopped-01/reset.sh             # back to healthy
./evals/faults/db-stopped-01/oracle.sh; echo $?   # expect 0
```

## Add a fault

1. New folder named exactly like its `id`.
2. `fault.yaml` with a `category` and an `expected_fix` from `contracts.catalog.REMEDIATION_ACTIONS`.
3. `inject.sh` that sources `target/lib.sh` and edits **runtime** files only (never `known-good/`).
   Use `edit_in_place` / `set_kv`, not `sed -i` (bind-mounted files would not see the change).
4. Copy `oracle.sh` and `reset.sh` from another fault. `chmod +x *.sh`.
5. `uv run pytest tests/test_faults.py` checks the structure and that the expected fix passes the
   executor's policy (`src/executor/remediation.yaml`); then run it by hand as above.
6. Check the expected fix really heals it: `uv run python -m evals.harness --agent scripted
   --faults <id> --runs 1` (needs a local executor, `docs/walkthroughs/phase2-harness.md`).
