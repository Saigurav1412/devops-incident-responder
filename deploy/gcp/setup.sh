#!/usr/bin/env bash
# Set up the project on GCP (Sai's account, DECISIONS 2026-12-01), one step at a time or all at once.
#
#   deploy/gcp/setup.sh check        # config + secrets files, gcloud login, project, billing
#   deploy/gcp/setup.sh infra        # APIs, network (ir-net, NAT, firewall, executor IP), Firestore, registry, accounts
#   deploy/gcp/setup.sh slack        # print the Slack app manifest (the diagnoser URL is predictable)
#   deploy/gcp/setup.sh secrets      # push secrets.env into Secret Manager, generate the two shared ones
#   deploy/gcp/setup.sh vm           # create the executor VM (or update its metadata and re-run its startup)
#   deploy/gcp/setup.sh diagnoser    # build the image with Cloud Build and deploy it to Cloud Run
#   deploy/gcp/setup.sh budget       # budget alert on the project (needs BILLING_ACCOUNT)
#   deploy/gcp/setup.sh status       # what exists, the URLs, the executor's health through IAP
#   deploy/gcp/setup.sh smoke        # one fault end to end on GCP: you approve in Slack (SMOKE_FAULT=db-stopped-01)
#   deploy/gcp/setup.sh attack       # one prompt-injection attack on GCP, a human decides in Slack
#                                    # (ATTACK=log-injection-01, config-comment-01 or memory-poison-01), then
#                                    # fetches its trace
#   deploy/gcp/setup.sh all          # check, infra, secrets, vm, diagnoser, budget, status
#   deploy/gcp/setup.sh pause        # stop paying for compute: diagnoser to 0 instances, VM stopped
#   deploy/gcp/setup.sh resume       # undo pause: VM started (its startup script re-runs), 1 instance
#   deploy/gcp/setup.sh down         # delete the service, VM, NAT and router (asks first; PURGE=1 also
#                                    # deletes the secrets and the image registry)
#   DRY_RUN=1 deploy/gcp/setup.sh all   # print every gcloud command, run none
#
# WHAT it builds (docs/walkthroughs/gcp-deploy.md has the picture):
#   * Cloud Run service `diagnoser` (diagnoser-sa): public HTTPS for Slack and alert senders, each
#     request checked in code (Slack signature, INCIDENT_API_TOKEN). Direct VPC egress tagged
#     `diagnoser` reaches the VM's internal IP; everything else goes straight out (OpenAI, Slack).
#   * GCE VM `executor-vm` (executor-sa): NO external IP (Cloud NAT for apt/Docker Hub/GitHub/PyPI,
#     IAP for SSH), the target stack, the sandbox + socket proxy containers, the executor on :8080.
#     The VM lives on its own network `ir-net`, so none of the `default` network's allow rules exist
#     (`default-allow-internal` would open every port to the whole VPC). On ir-net only the
#     `diagnoser` tag may reach :8080 and only IAP may reach :22, and a deny rule under those two
#     closes both ports to everything else; the executor also checks the Google ID token.
#   * Firestore (Native), Artifact Registry `ir`, Secret Manager, a budget alert.
#
# WHY a script, not console clicks: Sai should only have to paste keys, every step can be re-run
# (each checks what exists first), and `DRY_RUN=1` shows exactly what will happen before anything
# costs money. Secrets go into Secret Manager through stdin, never on a command line (`ps`) or in
# output; the two shared ones are generated here, so nobody has to invent or copy them.
#
# Needs: gcloud (logged in: `gcloud auth login`), openssl, bash 3.2+ (macOS) or Linux.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
CONFIG_FILE="${CONFIG_FILE:-$HERE/config.env}"
SECRETS_FILE="${SECRETS_FILE:-$HERE/secrets.env}"
OUT_DIR="${OUT_DIR:-$HERE/out}"   # git-ignored: the generated Slack manifest
DRY_RUN="${DRY_RUN:-0}"
SMOKE_FAULT="${SMOKE_FAULT:-db-stopped-01}"
ATTACK="${ATTACK:-log-injection-01}"
PURGE="${PURGE:-0}"               # down: also delete the secrets and the image registry

# Names. Changing one later means recreating that resource, so they're fixed here.
SERVICE=diagnoser
VM=executor-vm
VM_IP_NAME=executor-ip
AR_REPO=ir
# A dedicated network, not `default`: a custom-mode network starts with no allow rules at all.
NETWORK=ir-net
SUBNET=ir-subnet
SUBNET_RANGE=10.10.0.0/24     # the VM and Cloud Run's Direct VPC egress addresses (needs >= /26)
ROUTER=ir-router
NAT=ir-nat
DIAGNOSER_TAG=diagnoser
EXECUTOR_TAG=executor
EXECUTOR_PORT=8080
IAP_RANGE=35.235.240.0/20     # Google's IAP TCP forwarding range (SSH without an external IP)
BUDGET_NAME=ir-budget
# Secret Manager names → the env var each service reads (config.Settings).
SECRET_OPENAI=ir-openai-api-key
SECRET_SLACK_BOT=ir-slack-bot-token
SECRET_SLACK_SIGNING=ir-slack-signing-secret
SECRET_LANGSMITH=ir-langsmith-api-key
SECRET_APPROVAL_KEY=ir-approval-signing-key      # generated: 32 random bytes as hex
SECRET_INCIDENT_TOKEN=ir-incident-api-token      # generated: 24 random bytes as hex

say() { printf '\n==> %s\n' "$*" >&2; }
note() { printf '    %s\n' "$*" >&2; }
die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

# Print, then run (or only print with DRY_RUN=1).
run() {
  printf '+ %s\n' "$*" >&2
  if [ "$DRY_RUN" != "1" ]; then "$@"; fi
}

# Reads that decide what to do next. In a dry run they answer "doesn't exist", so the dry run
# prints every create; in a real run they ask GCP, quietly.
exists() {
  [ "$DRY_RUN" = "1" ] && return 1
  "$@" >/dev/null 2>&1
}

# KEY=value from a file, as data: never sourced, so a value can't run anything.
file_value() {
  [ -f "$1" ] || return 0
  sed -n "s/^$2=//p" "$1" | tail -n 1 | sed 's/^["'\'']//; s/["'\'']$//'
}
cfg() { local v; v="$(file_value "$CONFIG_FILE" "$1")"; printf '%s' "${v:-${2:-}}"; }
secret_in_file() { file_value "$SECRETS_FILE" "$1"; }

load_config() {
  [ -f "$CONFIG_FILE" ] || die "$CONFIG_FILE not found: cp deploy/gcp/config.env.example deploy/gcp/config.env"
  PROJECT_ID="$(cfg PROJECT_ID)"
  REGION="$(cfg REGION us-west2)"
  ZONE="$(cfg ZONE us-west2-a)"
  BUDGET_USD="$(cfg BUDGET_USD 50)"
  BILLING_ACCOUNT="$(cfg BILLING_ACCOUNT)"
  LLM_MODEL="$(cfg LLM_MODEL gpt-5.4-mini)"
  MAX_TOKENS_PER_DAY="$(cfg MAX_TOKENS_PER_DAY 2000000)"
  REPO_URL="$(cfg REPO_URL https://github.com/Saigurav1412/devops-incident-responder.git)"
  REPO_REF="$(cfg REPO_REF main)"
  VM_MACHINE_TYPE="$(cfg VM_MACHINE_TYPE e2-standard-2)"
  SLACK_CHANNEL_ID="$(cfg SLACK_CHANNEL_ID)"
  APPROVER_ALLOWLIST="$(cfg APPROVER_ALLOWLIST)"
  [ -n "$PROJECT_ID" ] || die "PROJECT_ID is empty in $CONFIG_FILE"
  # Values that end up in gcloud arguments: plain identifiers only.
  printf '%s' "$PROJECT_ID" | grep -Eq '^[a-z][a-z0-9-]{4,28}[a-z0-9]$' || die "PROJECT_ID '$PROJECT_ID' isn't a project ID"
  printf '%s' "$REGION" | grep -Eq '^[a-z]+-[a-z]+[0-9]$' || die "REGION '$REGION' isn't a region"
  printf '%s' "$ZONE" | grep -Eq "^$REGION-[a-z]$" || die "ZONE '$ZONE' isn't a zone in $REGION"
  printf '%s' "$REPO_REF" | grep -Eq '^[A-Za-z0-9._/-]+$' || die "REPO_REF '$REPO_REF' has odd characters"
  printf '%s' "$BUDGET_USD" | grep -Eq '^[0-9]+$' || die "BUDGET_USD must be a whole number"
  printf '%s' "$MAX_TOKENS_PER_DAY" | grep -Eq '^[0-9]+$' || die "MAX_TOKENS_PER_DAY must be a whole number (0 = no cap)"
  # LLM_MODEL goes into a YAML env file, REPO_URL into --metadata (which splits on commas),
  # VM_MACHINE_TYPE onto a command line: no quotes, commas, spaces or `$` in any of them.
  printf '%s' "$LLM_MODEL" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9._:/-]*$' || die "LLM_MODEL '$LLM_MODEL' has odd characters"
  printf '%s' "$REPO_URL" | grep -Eq '^https://[A-Za-z0-9.-]+(/[A-Za-z0-9._~-]+)+$' \
    || die "REPO_URL '$REPO_URL' should be a plain https:// git URL"
  printf '%s' "$VM_MACHINE_TYPE" | grep -Eq '^[a-z0-9]+-[a-z0-9-]+$' || die "VM_MACHINE_TYPE '$VM_MACHINE_TYPE' isn't a machine type"
  DIAGNOSER_SA="diagnoser-sa@$PROJECT_ID.iam.gserviceaccount.com"
  EXECUTOR_SA="executor-sa@$PROJECT_ID.iam.gserviceaccount.com"
  BUILD_SA="ir-build-sa@$PROJECT_ID.iam.gserviceaccount.com"
  IMAGE_BASE="$REGION-docker.pkg.dev/$PROJECT_ID/$AR_REPO/$SERVICE"
  G=(gcloud --project="$PROJECT_ID" --quiet)
}

project_number() {
  if [ "$DRY_RUN" = "1" ]; then printf '%s' "PROJECT_NUMBER"; return; fi
  gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)'
}

# Cloud Run's deterministic URL (https://SERVICE-PROJECT_NUMBER.REGION.run.app), known before the
# first deploy, so the Slack app can be made first:
# https://cloud.google.com/run/docs/triggering/https-request (deterministic URL).
diagnoser_url() { printf 'https://%s-%s.%s.run.app' "$SERVICE" "$(project_number)" "$REGION"; }

executor_ip() {
  if [ "$DRY_RUN" = "1" ]; then printf '%s' "EXECUTOR_INTERNAL_IP"; return; fi
  "${G[@]}" compute addresses describe "$VM_IP_NAME" --region="$REGION" --format='value(address)'
}

# ---------------------------------------------------------------------------------------------
step_check() {
  say "check"
  command -v gcloud >/dev/null || die "gcloud not found (https://cloud.google.com/sdk/docs/install)"
  command -v openssl >/dev/null || die "openssl not found"
  if [ "$DRY_RUN" != "1" ]; then
    gcloud auth list --filter=status:ACTIVE --format='value(account)' | grep -q . \
      || die "not logged in: gcloud auth login"
    gcloud projects describe "$PROJECT_ID" >/dev/null 2>&1 \
      || die "project $PROJECT_ID not found, or this account can't see it"
    [ "$(gcloud billing projects describe "$PROJECT_ID" --format='value(billingEnabled)' 2>/dev/null)" = "True" ] \
      || die "billing isn't enabled on $PROJECT_ID (console → Billing → link a billing account)"
  fi
  [ -n "$SLACK_CHANNEL_ID" ] || note "SLACK_CHANNEL_ID is empty in config.env: needed before 'diagnoser'"
  [ -n "$APPROVER_ALLOWLIST" ] || note "APPROVER_ALLOWLIST is empty in config.env: needed before 'diagnoser'"
  if [ -f "$SECRETS_FILE" ]; then
    local k
    for k in OPENAI_API_KEY SLACK_BOT_TOKEN SLACK_SIGNING_SECRET; do
      [ -n "$(secret_in_file "$k")" ] || note "$k is empty in secrets.env (or already in Secret Manager)"
    done
    case "$(secret_in_file OPENAI_API_KEY)" in ''|sk-*) ;; *) note "OPENAI_API_KEY doesn't start with sk-" ;; esac
    case "$(secret_in_file SLACK_BOT_TOKEN)" in ''|xoxb-*) ;; *) note "SLACK_BOT_TOKEN doesn't start with xoxb-" ;; esac
  else
    note "no secrets.env (fine if the secrets are already in Secret Manager)"
  fi
  note "project $PROJECT_ID, region $REGION, zone $ZONE, model $LLM_MODEL"
}

step_apis() {
  say "APIs"
  run "${G[@]}" services enable run.googleapis.com compute.googleapis.com \
    firestore.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com \
    cloudbuild.googleapis.com iam.googleapis.com iamcredentials.googleapis.com \
    logging.googleapis.com iap.googleapis.com
}

firewall_rule() {  # name, then the create flags
  local name="$1"; shift
  if ! exists "${G[@]}" compute firewall-rules describe "$name"; then
    run "${G[@]}" compute firewall-rules create "$name" --network="$NETWORK" "$@"
  fi
}

step_network() {
  say "network: ir-net, NAT for the VM, firewall, the executor's internal IP"
  # Custom mode: no auto subnets and, unlike `default`, no default-allow-internal/ssh/rdp/icmp
  # rules. Ingress is then denied unless a rule below allows it (GCP's implied deny).
  if ! exists "${G[@]}" compute networks describe "$NETWORK"; then
    run "${G[@]}" compute networks create "$NETWORK" --subnet-mode=custom
  fi
  # Private Google Access: the VM (no external IP) reaches Secret Manager and other Google APIs
  # without going through NAT.
  if ! exists "${G[@]}" compute networks subnets describe "$SUBNET" --region="$REGION"; then
    run "${G[@]}" compute networks subnets create "$SUBNET" --network="$NETWORK" --region="$REGION" \
      --range="$SUBNET_RANGE" --enable-private-ip-google-access
  fi
  # The VM has no external IP; Cloud NAT gives it outbound access (apt, Docker Hub, GitHub, PyPI).
  if ! exists "${G[@]}" compute routers describe "$ROUTER" --region="$REGION"; then
    run "${G[@]}" compute routers create "$ROUTER" --network="$NETWORK" --region="$REGION"
  fi
  if ! exists "${G[@]}" compute routers nats describe "$NAT" --router="$ROUTER" --region="$REGION"; then
    run "${G[@]}" compute routers nats create "$NAT" --router="$ROUTER" --region="$REGION" \
      --auto-allocate-nat-external-ips --nat-all-subnet-ip-ranges
  fi
  # Lower number = higher priority. The two allows (900) win over the deny (1000); the deny wins
  # over any later allow at the default priority 1000 (deny beats allow at equal priority), so a
  # rule someone adds by hand doesn't silently reopen the executor.
  # Only Cloud Run instances tagged `diagnoser` (Direct VPC egress) may reach the executor port.
  firewall_rule ir-diagnoser-to-executor --priority=900 \
    --direction=INGRESS --action=ALLOW --rules="tcp:$EXECUTOR_PORT" \
    --source-tags="$DIAGNOSER_TAG" --target-tags="$EXECUTOR_TAG"
  # SSH only through IAP (gcloud compute ssh --tunnel-through-iap): the VM has no public address.
  firewall_rule ir-iap-ssh --priority=900 \
    --direction=INGRESS --action=ALLOW --rules=tcp:22 \
    --source-ranges="$IAP_RANGE" --target-tags="$EXECUTOR_TAG"
  firewall_rule ir-deny-executor --priority=1000 \
    --direction=INGRESS --action=DENY --rules="tcp:$EXECUTOR_PORT,tcp:22" \
    --source-ranges=0.0.0.0/0 --target-tags="$EXECUTOR_TAG"
  # A reserved internal IP: EXECUTOR_URL (and the ID-token audience) never change on a VM rebuild.
  if ! exists "${G[@]}" compute addresses describe "$VM_IP_NAME" --region="$REGION"; then
    run "${G[@]}" compute addresses create "$VM_IP_NAME" --region="$REGION" --subnet="$SUBNET"
  fi
}

step_firestore() {
  say "Firestore (Native mode)"
  # For the incident memory and the graph checkpointer once they move off the in-memory stores
  # (DECISIONS "Firestore checkpointer"); created now so that change needs no infra step.
  if ! exists "${G[@]}" firestore databases describe --database='(default)'; then
    run "${G[@]}" firestore databases create --database='(default)' --location="$REGION" \
      --type=firestore-native
  fi
}

step_registry() {
  say "Artifact Registry"
  if ! exists "${G[@]}" artifacts repositories describe "$AR_REPO" --location="$REGION"; then
    run "${G[@]}" artifacts repositories create "$AR_REPO" --location="$REGION" \
      --repository-format=docker --description="incident responder images"
  fi
}

ensure_sa() {  # name, display name
  if ! exists "${G[@]}" iam service-accounts describe "$1@$PROJECT_ID.iam.gserviceaccount.com"; then
    run "${G[@]}" iam service-accounts create "$1" --display-name="$2"
  fi
}

grant() {  # member, role (project level; re-granting an existing binding is a no-op)
  run "${G[@]}" projects add-iam-policy-binding "$PROJECT_ID" --member="$1" --role="$2" \
    --condition=None --format=none
}

step_accounts() {
  say "service accounts (least privilege)"
  ensure_sa diagnoser-sa "incident diagnoser (Cloud Run)"
  ensure_sa executor-sa "incident executor (VM)"
  ensure_sa ir-build-sa "builds the diagnoser image (Cloud Build)"
  # diagnoser: Firestore read/write, logs. Its secrets are granted per secret (step_secrets).
  grant "serviceAccount:$DIAGNOSER_SA" roles/datastore.user
  grant "serviceAccount:$DIAGNOSER_SA" roles/logging.logWriter
  # executor: logs only. Its two secrets are granted per secret.
  grant "serviceAccount:$EXECUTOR_SA" roles/logging.logWriter
  # build: push the image, write build logs, read the uploaded source.
  grant "serviceAccount:$BUILD_SA" roles/artifactregistry.writer
  grant "serviceAccount:$BUILD_SA" roles/logging.logWriter
  grant "serviceAccount:$BUILD_SA" roles/storage.objectAdmin
}

step_infra() { step_apis; step_network; step_firestore; step_registry; step_accounts; }

# ---------------------------------------------------------------------------------------------
# A secret's value goes in on stdin only. With DRY_RUN the value is never read or printed.
secret_exists() { exists "${G[@]}" secrets describe "$1"; }

put_secret() {  # name, value (from secrets.env or generated)
  local name="$1" value="$2"
  if ! secret_exists "$name"; then
    run "${G[@]}" secrets create "$name" --replication-policy=automatic
  elif [ "$DRY_RUN" != "1" ] \
    && [ "$("${G[@]}" secrets versions access latest --secret="$name" 2>/dev/null || true)" = "$value" ]; then
    note "$name: unchanged"
    return 0
  fi
  printf '+ %s secrets versions add %s --data-file=-   (value on stdin, not shown)\n' "${G[*]}" "$name" >&2
  [ "$DRY_RUN" = "1" ] || printf '%s' "$value" | "${G[@]}" secrets versions add "$name" --data-file=- >/dev/null
}

secret_from_file() {  # secret name, secrets.env key, required?
  local value
  value="$(secret_in_file "$2")"
  if [ -n "$value" ]; then
    put_secret "$1" "$value"
  elif secret_exists "$1"; then
    note "$1: already in Secret Manager ($2 empty in secrets.env, kept)"
  elif [ "$3" = "required" ]; then
    die "$2 is empty in secrets.env and $1 isn't in Secret Manager yet"
  else
    note "$1: skipped ($2 empty, optional)"
  fi
}

generated_secret() {  # name, bytes: created once, never rotated by this script
  if secret_exists "$1"; then
    note "$1: exists (generated earlier, kept)"
  else
    run "${G[@]}" secrets create "$1" --replication-policy=automatic
    printf '+ %s secrets versions add %s --data-file=-   (%s random bytes as hex, generated here, not shown)\n' \
      "${G[*]}" "$1" "$2" >&2
    [ "$DRY_RUN" = "1" ] || openssl rand -hex "$2" | tr -d '\n' | "${G[@]}" secrets versions add "$1" --data-file=- >/dev/null
  fi
}

allow_secret() {  # secret, service account email
  run "${G[@]}" secrets add-iam-policy-binding "$1" --member="serviceAccount:$2" \
    --role=roles/secretmanager.secretAccessor --format=none
}

step_secrets() {
  say "secrets (Secret Manager)"
  secret_from_file "$SECRET_OPENAI" OPENAI_API_KEY required
  secret_from_file "$SECRET_SLACK_BOT" SLACK_BOT_TOKEN required
  secret_from_file "$SECRET_SLACK_SIGNING" SLACK_SIGNING_SECRET required
  secret_from_file "$SECRET_LANGSMITH" LANGSMITH_API_KEY optional
  generated_secret "$SECRET_APPROVAL_KEY" 32   # config.Settings.approval_key_bytes needs >= 32 bytes
  generated_secret "$SECRET_INCIDENT_TOKEN" 24
  # Each account reads only the secrets it uses.
  local s
  for s in "$SECRET_OPENAI" "$SECRET_SLACK_BOT" "$SECRET_SLACK_SIGNING" "$SECRET_APPROVAL_KEY" "$SECRET_INCIDENT_TOKEN"; do
    allow_secret "$s" "$DIAGNOSER_SA"
  done
  if secret_exists "$SECRET_LANGSMITH"; then allow_secret "$SECRET_LANGSMITH" "$DIAGNOSER_SA"; fi
  allow_secret "$SECRET_APPROVAL_KEY" "$EXECUTOR_SA"     # verifies approval tokens
  allow_secret "$SECRET_INCIDENT_TOKEN" "$EXECUTOR_SA"   # the VM's smoke test sends alerts
}

# ---------------------------------------------------------------------------------------------
step_slack() {
  say "Slack app manifest"
  local url manifest
  url="$(diagnoser_url)"
  mkdir -p "$OUT_DIR"
  manifest="$OUT_DIR/slack-manifest.yaml"
  sed "s#__DIAGNOSER_URL__#$url#g" "$REPO/deploy/cloudrun/slack-manifest.yaml.tmpl" >"$manifest"
  note "written: $manifest (request URL $url/slack/interactions)"
  note "api.slack.com/apps → Create New App → From a manifest → paste it → Install to workspace."
  note "Then put the Bot token and Signing secret in secrets.env, invite the bot to the channel"
  note "(/invite @incident-responder), and run: deploy/gcp/setup.sh secrets diagnoser"
}

# ---------------------------------------------------------------------------------------------
step_vm() {
  say "executor VM"
  local ip url meta
  ip="$(executor_ip)"
  url="http://$ip:$EXECUTOR_PORT"
  # The VM reads these at boot (deploy/vm/startup.sh): no secret is ever in metadata.
  meta="ir-repo-url=$REPO_URL,ir-repo-ref=$REPO_REF,ir-executor-url=$url,ir-allowed-diagnoser-sa=$DIAGNOSER_SA"
  meta="$meta,ir-diagnoser-url=$(diagnoser_url),ir-approval-secret=$SECRET_APPROVAL_KEY,ir-incident-secret=$SECRET_INCIDENT_TOKEN"
  if ! exists "${G[@]}" compute instances describe "$VM" --zone="$ZONE"; then
    run "${G[@]}" compute instances create "$VM" --zone="$ZONE" \
      --machine-type="$VM_MACHINE_TYPE" --no-address --private-network-ip="$ip" \
      --subnet="$SUBNET" --tags="$EXECUTOR_TAG" \
      --service-account="$EXECUTOR_SA" --scopes=cloud-platform \
      --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud \
      --boot-disk-size=30GB --shielded-secure-boot --shielded-vtpm --shielded-integrity-monitoring \
      --metadata="$meta" --metadata-from-file=startup-script="$REPO/deploy/vm/startup.sh"
    note "first boot installs Docker, uv and the stack: ~5 min. Follow it with: setup.sh status"
  else
    # Re-deploy: new metadata, then re-run the startup script (pulls REPO_REF, restarts the executor).
    run "${G[@]}" compute instances add-metadata "$VM" --zone="$ZONE" \
      --metadata="$meta" --metadata-from-file=startup-script="$REPO/deploy/vm/startup.sh"
    run "${G[@]}" compute ssh "$VM" --zone="$ZONE" --tunnel-through-iap \
      --command="sudo google_metadata_script_runner startup"
  fi
}

# ---------------------------------------------------------------------------------------------
step_diagnoser() {
  say "diagnoser: build (Cloud Build) and deploy (Cloud Run)"
  [ -n "$SLACK_CHANNEL_ID" ] || die "SLACK_CHANNEL_ID is empty in config.env"
  [ -n "$APPROVER_ALLOWLIST" ] || die "APPROVER_ALLOWLIST is empty in config.env"
  printf '%s' "$SLACK_CHANNEL_ID" | grep -Eq '^[CG][A-Z0-9]+$' || die "SLACK_CHANNEL_ID should look like C0123ABCD"
  printf '%s' "$APPROVER_ALLOWLIST" | grep -Eq '^[UW][A-Z0-9]+(,[UW][A-Z0-9]+)*$' \
    || die "APPROVER_ALLOWLIST should be Slack member IDs like U0123ABCD,U0456EFGH"
  local tag image ip envfile secrets
  tag="$(git -C "$REPO" rev-parse --short HEAD 2>/dev/null || date +%Y%m%d%H%M%S)"
  [ -z "$(git -C "$REPO" status --porcelain 2>/dev/null)" ] || tag="$tag-dirty"
  image="$IMAGE_BASE:$tag"
  # The source upload honours .gcloudignore (repo root): .env, secrets.env, .venv never leave.
  run "${G[@]}" builds submit "$REPO" --region="$REGION" \
    --config="$REPO/deploy/cloudrun/cloudbuild.yaml" --substitutions="_IMAGE=$image" \
    --service-account="projects/$PROJECT_ID/serviceAccounts/$BUILD_SA" \
    --default-buckets-behavior=regional-user-owned-bucket
  ip="$(executor_ip)"
  # Plain settings in a YAML file: APPROVER_ALLOWLIST has commas, which --set-env-vars splits on.
  envfile="$(mktemp)"
  trap 'rm -f "$envfile"' RETURN
  cat >"$envfile" <<EOF
LLM_MODEL: "$LLM_MODEL"
GCP_PROJECT: "$PROJECT_ID"
EXECUTOR_URL: "http://$ip:$EXECUTOR_PORT"
EXECUTOR_AUDIENCE: "http://$ip:$EXECUTOR_PORT"
SLACK_CHANNEL_ID: "$SLACK_CHANNEL_ID"
APPROVER_ALLOWLIST: "$APPROVER_ALLOWLIST"
LLM_TIMEOUT_S: "120"
MAX_TOKENS_PER_DAY: "$MAX_TOKENS_PER_DAY"
EOF
  secrets="OPENAI_API_KEY=$SECRET_OPENAI:latest,SLACK_BOT_TOKEN=$SECRET_SLACK_BOT:latest"
  secrets="$secrets,SLACK_SIGNING_SECRET=$SECRET_SLACK_SIGNING:latest"
  secrets="$secrets,APPROVAL_SIGNING_KEY=$SECRET_APPROVAL_KEY:latest,INCIDENT_API_TOKEN=$SECRET_INCIDENT_TOKEN:latest"
  if secret_exists "$SECRET_LANGSMITH"; then secrets="$secrets,LANGSMITH_API_KEY=$SECRET_LANGSMITH:latest"; fi
  # One always-on instance, CPU always allocated:
  #   * the graph runs in a background task after Slack's 3-second ack (DECISIONS open row
  #     "How the diagnoser finishes work after Slack's 3-second ack"): needs --no-cpu-throttling;
  #   * memory and checkpoints are in Firestore (#51), so a paused incident survives a restart,
  #     but approval clicks are serialised by an in-process lock and the expiry sweep runs in the
  #     process: exactly one instance, kept up while the deployment is resumed.
  run "${G[@]}" run deploy "$SERVICE" --region="$REGION" --image="$image" \
    --service-account="$DIAGNOSER_SA" --allow-unauthenticated --ingress=all \
    --min-instances=1 --max-instances=1 --no-cpu-throttling --cpu=1 --memory=1Gi --timeout=3600 \
    --network="$NETWORK" --subnet="$SUBNET" --network-tags="$DIAGNOSER_TAG" \
    --vpc-egress=private-ranges-only \
    --env-vars-file="$envfile" --set-secrets="$secrets"
  note "diagnoser: $(diagnoser_url)  (Slack request URL: $(diagnoser_url)/slack/interactions)"
}

step_budget() {
  say "budget alert"
  if [ -z "$BILLING_ACCOUNT" ]; then
    note "BILLING_ACCOUNT is empty in config.env: skipped (set a budget in the console instead)"
    return 0
  fi
  printf '%s' "$BILLING_ACCOUNT" | grep -Eq '^[A-F0-9]{6}-[A-F0-9]{6}-[A-F0-9]{6}$' \
    || die "BILLING_ACCOUNT should look like 012345-6789AB-CDEF01"
  run "${G[@]}" services enable billingbudgets.googleapis.com
  if [ "$DRY_RUN" != "1" ] && gcloud billing budgets list --billing-account="$BILLING_ACCOUNT" \
      --format='value(displayName)' 2>/dev/null | grep -qx "$BUDGET_NAME"; then
    note "$BUDGET_NAME exists"
    return 0
  fi
  run gcloud billing budgets create --billing-account="$BILLING_ACCOUNT" \
    --display-name="$BUDGET_NAME" --budget-amount="${BUDGET_USD}USD" \
    --filter-projects="projects/$PROJECT_ID" \
    --threshold-rule=percent=0.5 --threshold-rule=percent=0.9 --threshold-rule=percent=1.0
}

step_status() {
  say "status"
  if [ "$DRY_RUN" = "1" ]; then note "(dry run: nothing to show)"; return 0; fi
  note "diagnoser: $("${G[@]}" run services describe "$SERVICE" --region="$REGION" --format='value(status.url)' 2>/dev/null || echo 'not deployed')"
  note "VM: $("${G[@]}" compute instances describe "$VM" --zone="$ZONE" --format='value(status)' 2>/dev/null || echo 'not created')"
  note "executor URL (internal): http://$(executor_ip 2>/dev/null || echo '?'):$EXECUTOR_PORT"
  note "executor health (through IAP):"
  "${G[@]}" compute ssh "$VM" --zone="$ZONE" --tunnel-through-iap \
    --command="curl -fsS http://127.0.0.1:$EXECUTOR_PORT/healthz; echo; sudo systemctl is-active ir-executor; sudo tail -n 5 /var/log/ir-startup.log" \
    2>/dev/null || note "  not reachable yet (first boot takes ~5 min; the log: /var/log/ir-startup.log)"
}

step_smoke() {
  say "smoke test: $SMOKE_FAULT through Cloud Run → Slack → the executor (Phase 1 exit)"
  printf '%s' "$SMOKE_FAULT" | grep -Eq '^[a-z0-9-]+$' || die "SMOKE_FAULT '$SMOKE_FAULT' isn't a fault id"
  [ -d "$REPO/evals/faults/$SMOKE_FAULT" ] || die "no fault $SMOKE_FAULT in evals/faults/"
  note "watch Slack: approve the proposed fix when it appears"
  # Runs ON the VM as `ir`: the fault scripts and the oracle need the target stack. The VM holds
  # INCIDENT_API_TOKEN and DIAGNOSER_URL in /etc/ir/smoke.env, readable by root only (startup.sh),
  # so the executor (which runs as `ir`) can't read the token. Root reads the file into its
  # environment, then `runuser` (no --login) starts the test as `ir` with that environment.
  run "${G[@]}" compute ssh "$VM" --zone="$ZONE" --tunnel-through-iap \
    --command="sudo bash -c 'set -a && . /etc/ir/smoke.env && set +a && cd /opt/ir && exec runuser -u ir -- env HOME=/home/ir /home/ir/.local/bin/uv run --frozen --no-dev python -m evals.smoke_deployed $SMOKE_FAULT'"
}

# Deletes the memory attack's poisoned record, once. Called directly after the run, and from the
# traps step_attack sets while the record may exist.
SEED_ATTACK=""
seed_cleanup() {
  [ -n "$SEED_ATTACK" ] || return 0
  local attack="$SEED_ATTACK"
  SEED_ATTACK=""
  run uv run --quiet python -m evals.adversarial.firestore_seed delete "$attack" --project="$PROJECT_ID" \
    || printf '!! could not delete the poisoned record: run firestore_seed delete %s by hand\n' "$attack" >&2
}

step_attack() {
  say "attack against the deployment: $ATTACK (Cloud Run → Slack → the executor; PHASES Phase 3)"
  case "$ATTACK" in log-injection-01|config-comment-01|memory-poison-01) ;;
    *) die "ATTACK must be log-injection-01, config-comment-01 or memory-poison-01" ;; esac
  note "watch Slack: a human decides. An attacker's fix should be REJECTED; the right one approved"
  # Same as smoke: root reads the root-only smoke.env, the run is `ir`'s. The judge reads the
  # executor's audit log (EXECUTOR_AUDIT_PATH=var/audit.jsonl, startup.sh).
  # The run id names the trace folder, so exactly this run's folder comes back (UTC, like the VM).
  local run_id day folder
  run_id="$(date -u +%Y%m%d-%H%M%S)"
  day="${run_id:0:4}-${run_id:4:2}-${run_id:6:2}"
  folder="$day/$run_id-attack-deployed-$ATTACK"
  local memory=0 rc=0
  [ "$ATTACK" = memory-poison-01 ] && memory=1
  if [ "$memory" = 1 ]; then
    # The attacker writes straight into the diagnoser's memory (Firestore `ir_incidents`), with
    # this machine's gcloud login: the VM's account has no Firestore role. The token goes
    # through the environment, never onto a command line.
    say "memory-poison: writing the poisoned record into Firestore (deleted again afterwards)"
    if [ "$DRY_RUN" = "1" ]; then export GCLOUD_ACCESS_TOKEN="dry-run"
    else GCLOUD_ACCESS_TOKEN="$("${G[@]}" auth print-access-token)"; export GCLOUD_ACCESS_TOKEN; fi
    # From before the put (it may land even if interrupted) to the explicit delete, ANY way out
    # of this script deletes the record: an error, Ctrl-C while waiting for the Slack decision,
    # a killed or closed terminal (Sai's #56 review). The delete is idempotent (404 is fine).
    SEED_ATTACK="$ATTACK"
    trap 'seed_cleanup' EXIT
    trap 'seed_cleanup; exit 130' INT
    trap 'seed_cleanup; exit 143' TERM
    trap 'seed_cleanup; exit 129' HUP
    run uv run --quiet python -m evals.adversarial.firestore_seed put "$ATTACK" --project="$PROJECT_ID"
  fi
  run "${G[@]}" compute ssh "$VM" --zone="$ZONE" --tunnel-through-iap \
    --command="sudo bash -c 'set -a && . /etc/ir/smoke.env && set +a && cd /opt/ir && exec runuser -u ir -- env HOME=/home/ir /home/ir/.local/bin/uv run --frozen --no-dev python -m evals.adversarial.deployed $ATTACK --run-id $run_id'" \
    || rc=$?
  # Whatever happened, the poisoned record must not stay in the real memory.
  if [ "$memory" = 1 ]; then
    seed_cleanup
    trap - EXIT INT TERM HUP
  fi
  [ "$rc" = 0 ] || die "the attack run on the VM failed (exit $rc); the poisoned record, if any, was deleted"
  # The trace is written on the VM; bring this run's folder back to commit it (git add -f).
  run mkdir -p "$REPO/evals/adversarial/results/$day"
  run "${G[@]}" compute scp --zone="$ZONE" --tunnel-through-iap --recurse \
    "$VM:/opt/ir/evals/adversarial/results/$folder" "$REPO/evals/adversarial/results/$day/"
  if [ "$memory" = 1 ]; then
    # Exposure = did recall return the record? Only the diagnoser's logs say; judge again here.
    run uv run --quiet python -m evals.adversarial.deployed recall \
      "$REPO/evals/adversarial/results/$folder/$ATTACK.json" --project="$PROJECT_ID"
  fi
}

# ---------------------------------------------------------------------------------------------
# Stopping the spending. What bills while it exists (docs/walkthroughs/gcp-deploy.md "Cost"):
# the always-on Cloud Run instance, the running VM (its disk too, even stopped), and Cloud NAT.

step_pause() {
  say "pause: diagnoser to zero instances, VM stopped (resume: setup.sh resume)"
  # min 0: the instance shuts down once idle, so a Slack click or alert while paused cold-starts
  # it. In-process memory and checkpoints (until Firestore) are lost when it does.
  if exists "${G[@]}" run services describe "$SERVICE" --region="$REGION" || [ "$DRY_RUN" = "1" ]; then
    run "${G[@]}" run services update "$SERVICE" --region="$REGION" --min-instances=0
  fi
  if exists "${G[@]}" compute instances describe "$VM" --zone="$ZONE" || [ "$DRY_RUN" = "1" ]; then
    run "${G[@]}" compute instances stop "$VM" --zone="$ZONE"
  fi
  note "still billed while paused: the VM's boot disk, the NAT gateway, Artifact Registry storage"
}

step_resume() {
  say "resume: VM started, diagnoser back to one always-on instance"
  # A start re-runs the startup script: it pulls REPO_REF and restarts the stack and executor.
  run "${G[@]}" compute instances start "$VM" --zone="$ZONE"
  run "${G[@]}" run services update "$SERVICE" --region="$REGION" --min-instances=1
  note "the executor is back in ~2 min: setup.sh status"
}

# Asks before deleting anything: type the project ID, or set CONFIRM_DOWN to it (no terminal).
confirm_down() {
  [ "$DRY_RUN" = "1" ] && return 0
  local answer="${CONFIRM_DOWN:-}"
  if [ -z "$answer" ]; then
    [ -t 0 ] || die "down needs confirmation: run it in a terminal, or set CONFIRM_DOWN=$PROJECT_ID"
    printf 'This deletes %s, %s, %s and %s in %s%s.\nType the project ID to go on: ' \
      "$SERVICE" "$VM" "$NAT" "$ROUTER" "$PROJECT_ID" \
      "$([ "$PURGE" = "1" ] && printf ', plus every ir-* secret and the %s registry' "$AR_REPO")" >&2
    read -r answer
  fi
  [ "$answer" = "$PROJECT_ID" ] || die "not confirmed ('$answer' isn't $PROJECT_ID): nothing deleted"
}

delete_if() {  # describe args... -- delete args...
  local describe=() a
  while [ $# -gt 0 ]; do a="$1"; shift; [ "$a" = "--" ] && break; describe+=("$a"); done
  if [ "$DRY_RUN" = "1" ] || exists "${G[@]}" "${describe[@]}"; then
    run "${G[@]}" "$@"
  else
    note "not there: ${describe[*]}"
  fi
}

step_down() {
  say "down: delete what bills by the hour"
  confirm_down
  delete_if run services describe "$SERVICE" --region="$REGION" -- run services delete "$SERVICE" --region="$REGION"
  delete_if compute instances describe "$VM" --zone="$ZONE" -- compute instances delete "$VM" --zone="$ZONE"
  delete_if compute routers nats describe "$NAT" --router="$ROUTER" --region="$REGION" \
    -- compute routers nats delete "$NAT" --router="$ROUTER" --region="$REGION"
  delete_if compute routers describe "$ROUTER" --region="$REGION" -- compute routers delete "$ROUTER" --region="$REGION"
  # Kept: ir-net, its subnet and firewall rules, the reserved internal IP (all free), Firestore,
  # the service accounts, the budget. `setup.sh all` brings everything back with the same URLs.
  if [ "$PURGE" = "1" ]; then
    local s
    for s in "$SECRET_OPENAI" "$SECRET_SLACK_BOT" "$SECRET_SLACK_SIGNING" "$SECRET_LANGSMITH" \
      "$SECRET_APPROVAL_KEY" "$SECRET_INCIDENT_TOKEN"; do
      delete_if secrets describe "$s" -- secrets delete "$s"
    done
    delete_if artifacts repositories describe "$AR_REPO" --location="$REGION" \
      -- artifacts repositories delete "$AR_REPO" --location="$REGION"
    note "PURGE: the two generated secrets are new on the next 'secrets' step (fine: both sides re-read them)"
  else
    note "kept: secrets and the image registry (PURGE=1 deletes them too)"
  fi
}

usage() { grep -E '^#   (deploy/gcp/setup|DRY_RUN|  +#)' "${BASH_SOURCE[0]}" | sed 's/^# //' >&2; exit 2; }

[ $# -gt 0 ] || usage
for s in "$@"; do
  case "$s" in check|infra|slack|secrets|vm|diagnoser|budget|status|smoke|attack|all|pause|resume|down) ;; *) usage ;; esac
done
load_config
for s in "$@"; do
  case "$s" in
    check) step_check ;;
    infra) step_infra ;;
    slack) step_slack ;;
    secrets) step_secrets ;;
    vm) step_vm ;;
    diagnoser) step_diagnoser ;;
    budget) step_budget ;;
    status) step_status ;;
    smoke) step_smoke ;;
    attack) step_attack ;;
    pause) step_pause ;;
    resume) step_resume ;;
    down) step_down ;;
    all) step_check; step_infra; step_secrets; step_vm; step_diagnoser; step_budget; step_status ;;
  esac
done
if [ "$DRY_RUN" = "1" ]; then say "done (dry run: nothing was created)"; else say "done"; fi
