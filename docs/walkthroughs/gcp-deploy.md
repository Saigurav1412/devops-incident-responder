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
              ├─ executor :8080 (systemd; firewall: only tag "diagnoser")
              ├─ ir-proxy + ir-sandbox containers (diagnostics)
              └─ target stack (the thing being repaired)
 Secret Manager: OpenAI key, Slack token + signing secret, approval key*, incident token*   (* generated)
 Firestore (Native), Artifact Registry "ir", budget alert
```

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

## Redeploy after a code change

Merge to `main` (or set `REPO_REF` in `config.env`), then run `deploy/gcp/setup.sh vm diagnoser`.
The VM re-runs its startup script (pull, `uv sync`, restart); the diagnoser is rebuilt and tagged
with the commit.

## Pausing to save money

- `gcloud compute instances stop executor-vm --zone us-west2-a`, then `start` to resume; it reboots
  into the same setup.
- `gcloud run services update diagnoser --region us-west2 --min-instances=0` lets Cloud Run scale to
  zero. Any paused incident is lost; set it back to 1 before a demo.

## When something fails

| Symptom | Look at |
|---|---|
| `setup.sh status`: executor not reachable | `/var/log/ir-startup.log` on the VM (status prints its tail); `gcloud compute ssh executor-vm --zone us-west2-a --tunnel-through-iap` |
| executor "can't reach the Docker daemon through the socket proxy" | `docker ps` on the VM: `ir-proxy` must be healthy (socket-proxy walkthrough §4) |
| Cloud Run deploy fails at startup | Cloud Run logs: the diagnoser lists every missing setting by name (never a value) |
| 401 from the executor in the diagnoser logs | `EXECUTOR_AUDIENCE` on both sides is the executor's URL; `ALLOWED_DIAGNOSER_SA` is diagnoser-sa |
| Slack click does nothing | the app's Interactivity URL ends in `/slack/interactions`; `SLACK_SIGNING_SECRET` matches Basic Information |

## Known limits (state them in the report)

- **Memory and graph checkpoints are in-process** (Firestore stores not written yet; the database
  exists). So the diagnoser runs as exactly one always-on instance, and a redeploy loses incidents
  paused mid-approval. "A redeploy shows memory surviving" (PHASES Phase 4) needs the Firestore
  checkpointer and memory first.
- **The eval harness still runs locally** (`evals/run_local.sh`). It drives the diagnoser in-process
  with a scripted approver. The deployed path is covered by the smoke test, with a human approving.
- **Not verified:**
  - none of this has been run against a real GCP project yet;
  - `setup.sh` was checked with `DRY_RUN=1`;
  - the image's install steps and the deployed-mode startup were checked outside Docker;
  - see the PR for exactly what was checked.
