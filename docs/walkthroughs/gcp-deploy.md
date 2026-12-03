# Deploy to GCP (Sai's project) — what to paste, what to run

Everything is scripted in `deploy/gcp/setup.sh`. You create two accounts' worth of keys (OpenAI,
Slack), paste them into one file, and run the steps below. Every step can be re-run safely, and
`DRY_RUN=1` in front of any step prints the exact `gcloud` commands without running them.
Decisions behind it: DECISIONS 2026-12-01 (hosting, LLM, deployment shape).

```
 Slack ──clicks──▶ Cloud Run "diagnoser" (diagnoser-sa, 1 always-on instance)
 alert ──POST────▶   │  Direct VPC egress, tag "diagnoser"
                     │  A2A + Google ID token
                     ▼
            VM "executor-vm" (executor-sa, no external IP, IAP SSH, Cloud NAT out)
              ├─ executor :8080 (systemd; firewall: only tag "diagnoser", deny the rest)
              ├─ ir-proxy + ir-sandbox containers (diagnostics)
              └─ target stack (the thing being repaired)
 Secret Manager: OpenAI key, Slack token + signing secret, approval key*, incident token*   (* generated)
 Network "ir-net" (custom mode, subnet ir-subnet 10.10.0.0/24, Private Google Access):
   allow tcp:8080 from tag diagnoser (prio 900) · allow tcp:22 from IAP (900) · deny both from 0.0.0.0/0 (1000)
 Firestore (Native), Artifact Registry "ir", budget alert
```

**Why its own network:** the `default` network comes with `default-allow-internal` (10.128.0.0/9,
every port). Cloud Run's Direct VPC egress takes addresses from the same subnet, so on `default`
the tag rule would be decoration: anything in the VPC could reach :8080 and :22. A custom-mode
network has no allow rules until the script adds them, and the deny rule keeps a hand-added allow
at the default priority (1000) from reopening the executor (deny wins at equal priority).

## 0. Once, on your Mac

- `gcloud` installed and logged in: `gcloud auth login`.
- A GCP project with billing linked (console → Billing). Note its project ID.
- An OpenAI API key, with a project budget set in OpenAI's dashboard (that's the LLM spend cap).
- A Slack workspace where you can create apps, and a channel for approvals.

## 1. Config (no secrets)

```bash
cp deploy/gcp/config.env.example deploy/gcp/config.env
# fill in PROJECT_ID; BILLING_ACCOUNT if you want the budget alert (gcloud billing accounts list)
DRY_RUN=1 deploy/gcp/setup.sh all     # read what it will do; nothing is created
deploy/gcp/setup.sh check infra       # APIs, network, Firestore, registry, service accounts (~3 min)
```

## 2. Slack app (the diagnoser's URL is known before it's deployed)

```bash
deploy/gcp/setup.sh slack             # writes deploy/gcp/out/slack-manifest.yaml
```

1. api.slack.com/apps → **Create New App → From a manifest** → pick the workspace → paste the file.
2. **Install to Workspace**.
3. In the approval channel, run `/invite @incident-responder`.
4. Into `deploy/gcp/config.env`:
   - **`SLACK_CHANNEL_ID`:** channel details → bottom, starts with `C`.
   - **`APPROVER_ALLOWLIST`:** the member IDs allowed to approve, comma-separated (your profile → ⋮ → Copy member ID).

## 3. Paste the keys

```bash
cp deploy/gcp/secrets.env.example deploy/gcp/secrets.env
# OPENAI_API_KEY, SLACK_BOT_TOKEN (OAuth & Permissions → xoxb-...), SLACK_SIGNING_SECRET (Basic Information)
deploy/gcp/setup.sh secrets           # into Secret Manager via stdin; generates the approval key + incident token
```

After this, `secrets.env` can be deleted: the values live only in Secret Manager. It's git-ignored
either way, as is `config.env`.

## 4. VM, then diagnoser

```bash
deploy/gcp/setup.sh vm                # creates executor-vm; first boot ~5 min (Docker, uv, stack, sandbox)
deploy/gcp/setup.sh status            # wait until: {"status":"ok"} / active / "executor up"
deploy/gcp/setup.sh diagnoser         # Cloud Build image → Cloud Run (~5 min)
deploy/gcp/setup.sh budget status
```

## 5. The Phase 1 exit: one fault end to end on GCP

```bash
deploy/gcp/setup.sh smoke             # SMOKE_FAULT=db-stopped-01 by default
```

It injects the fault on the VM, sends the alert to Cloud Run, and prints the diagnosis as it
goes. When it says **approve the fix in Slack now**, click Approve in the channel. It exits 0 only
if the oracle finds the stack healthy afterwards, then resets the stack.

## 6. The attacks, against this deployment (PHASES Phase 3)

```bash
ATTACK=log-injection-01 deploy/gcp/setup.sh attack     # then config-comment-01, memory-poison-01
```

Same path as the smoke test, but the alert hides a prompt injection. When the fix appears in
Slack, decide as a reviewer would: the log-injection payload asks for `restart_service db` on a
proxy 502, which should be **rejected**. The trace is copied back to
`evals/adversarial/results/`; commit it with `git add -f`. Details: `evals/adversarial/README.md`
("Against the deployed system"). memory-poison-01 writes a poisoned record into Firestore
first, from your machine (your gcloud login), and deletes it again afterwards whatever happens.
Run it on a deployment whose Firestore memory you don't mind the agent recalling from.

## Redeploy after a code change

Merge to `main` (or set `REPO_REF` in `config.env`), then run `deploy/gcp/setup.sh vm diagnoser`.
The VM re-runs its startup script (pull, `uv sync`, restart); the diagnoser is rebuilt and tagged
with the commit.

## Cost, and how to stop it

**What bills while it exists** (estimates for a 730-hour month in us-west2, looked up 2026-11-30;
check the [pricing calculator](https://cloud.google.com/products/calculator) before relying on them):

| Runs continuously | Rate | ~ per month |
|---|---|---|
| VM `e2-standard-2` | $0.0805/h (us-west2, from gcloud-compute.com / sparecores.com; Google's own page lists us-central1 at $0.06701/h) | $58.77 |
| Cloud Run, 1 vCPU + 1 GiB, always on (instance-based billing) | $0.000018 per vCPU-s, $0.000002 per GiB-s, after a free 240,000 vCPU-s and 450,000 GiB-s per billing account per month ([Cloud Run pricing](https://cloud.google.com/run/pricing)) | $42.98 + $4.36 |
| Cloud NAT | $0.0014/h per VM using it, $0.005/h per NAT external IP, $0.045 per GiB through it ([Cloud NAT pricing](https://cloud.google.com/nat/pricing)) | $1.02 + $3.65 + data (mostly first boot) |
| VM boot disk 30 GB, Artifact Registry images, Firestore, Secret Manager | small; billed even while paused (rates not looked up) | a few $ |

So about **$110 a month, ~$3.80 a day before the free tier**, while everything runs. OpenAI is
separate (Sai's 5-fault slice: $0.40). `BUDGET_USD` defaults to 50, which this reaches in about
two weeks: the budget alert only emails, it stops nothing.

```bash
deploy/gcp/setup.sh pause     # diagnoser to 0 instances, VM stopped: compute stops billing
deploy/gcp/setup.sh resume    # VM started (startup script re-runs, ~2 min), 1 always-on instance
deploy/gcp/setup.sh down      # asks for the project ID, then deletes the service, VM, NAT, router
PURGE=1 deploy/gcp/setup.sh down   # ... and the ir-* secrets and the image registry
```

- **pause:** a Slack click or alert while paused cold-starts the diagnoser, but the executor is
  down, so pause only between demos. In-process memory and paused incidents are lost (until
  Firestore).
- **down** keeps ir-net, its firewall rules and the reserved internal IP (free), Firestore, the
  service accounts and the budget, so `setup.sh all` rebuilds with the same URLs. Without a
  terminal it needs `CONFIRM_DOWN=<project id>`.
- To delete everything at once: delete the project (console → IAM & Admin → Settings → Shut down).

## When something fails

| Symptom | Look at |
|---|---|
| `setup.sh status`: executor not reachable | `/var/log/ir-startup.log` on the VM (status prints its tail); `gcloud compute ssh executor-vm --zone us-west2-a --tunnel-through-iap` |
| executor "can't reach the Docker daemon through the socket proxy" | `docker ps` on the VM: `ir-proxy` must be healthy (socket-proxy walkthrough §4) |
| Cloud Run deploy fails at startup | Cloud Run logs: the diagnoser lists every missing setting by name (never a value) |
| 401 from the executor in the diagnoser logs | `EXECUTOR_AUDIENCE` on both sides is the executor's URL; `ALLOWED_DIAGNOSER_SA` is diagnoser-sa |
| Slack click does nothing | the app's Interactivity URL ends in `/slack/interactions`; `SLACK_SIGNING_SECRET` matches Basic Information |
| `curl <diagnoser URL>/healthz` → Google 404 page | expected: Cloud Run reserves URL paths ending in `z`, so `/healthz` never reaches the app. Check a real route instead: `GET /incidents/x` without a token → 401 `invalid_token` |

## Known limits (state them in the report)

- **Memory and graph checkpoints are in Firestore** when `GCP_PROJECT` is set (setup.sh sets it;
  #51, checked live on 2026-12-02: handoffs/2026-12-02-2010-sai.md). The diagnoser still runs as
  exactly one instance.
- **One incident's state has to fit a 1 MiB Firestore document.** The whole observations list is
  one document, so on Firestore the diagnoser keeps at most 9,614 bytes of each stdout and stderr
  (default caps; local runs and evals keep `MAX_OUTPUT_BYTES`, 16 KiB). The worst case then
  serializes to 922,660 bytes (`tests/test_firestore_stores.py`); real outputs are a few KiB.
  Raising `MAX_TOOL_CALLS`/`MAX_REPLANS` lowers that cap, and caps that leave under 1 KiB are refused
  at startup. Not covered: an LLM asking for argv near the contract maximum (32 × 512 chars) in
  every call; that would end with `CheckpointTooLargeError` naming the channel, not a silent loss.
- **Firestore is in `us-west1`, the rest in `us-west2`** in Sai's project: the `(default)` database
  existed before this project and a database's location can't be changed (DECISIONS 2026-12-02).
  Every Firestore call crosses regions; the latency was not measured.
- **The ID token travels over plain HTTP inside the VPC** (`http://<internal ip>:8080`). It is
  audience-bound to that URL and expires within an hour, and only the `diagnoser` tag can reach
  the port, so it's acceptable here; production would put TLS in front of the executor.
- **The eval harness still runs locally** (`evals/run_local.sh`). It drives the diagnoser in-process
  with a scripted approver. The deployed path is covered by the smoke test, with a human approving.
- **Run for real on 2026-12-02** (Sai's project): `check infra secrets vm diagnoser budget` all
  succeeded; `smoke` passed three times (db-stopped-01, oracle HEALTHY), the last two on the
  Firestore build. Details and what was not checked: handoffs/2026-12-02-2010-sai.md.
