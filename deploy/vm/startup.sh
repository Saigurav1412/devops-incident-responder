#!/usr/bin/env bash
# Startup script of the executor VM (set by deploy/gcp/setup.sh as `startup-script` metadata).
# GCE runs it as root on every boot; `setup.sh vm` re-runs it for a re-deploy. Safe to re-run.
#
# WHAT, in order:
#   1. Docker, git, curl and uv (pinned) installed once;
#   2. user `ir` (in the docker group) owns /opt/ir, a checkout of ir-repo-url at ir-repo-ref;
#   3. the two secrets the VM needs, read from Secret Manager with the VM's own account
#      (executor-sa, via the metadata server: no gcloud needed), written to root-owned files;
#   4. the target stack, the sandbox + socket proxy containers (deploy/sandbox/), as `ir`;
#   5. the executor as a systemd service on :8080 (deploy/vm/ir-executor.service).
# Log: /var/log/ir-startup.log (setup.sh status shows its tail).
#
# WHY no secret in metadata: anyone with compute.instances.get can read metadata; Secret Manager
# access is granted to executor-sa per secret (setup.sh secrets).
set -euo pipefail
exec >>/var/log/ir-startup.log 2>&1
echo "=== $(date -u +%FT%TZ) startup"

MD=http://metadata.google.internal/computeMetadata/v1
md() { curl -fsS -H "Metadata-Flavor: Google" "$MD/$1"; }
attr() { md "instance/attributes/$1"; }

REPO_URL="$(attr ir-repo-url)"
REPO_REF="$(attr ir-repo-ref)"
EXECUTOR_URL="$(attr ir-executor-url)"
ALLOWED_SA="$(attr ir-allowed-diagnoser-sa)"
DIAGNOSER_URL="$(attr ir-diagnoser-url)"
APPROVAL_SECRET="$(attr ir-approval-secret)"
INCIDENT_SECRET="$(attr ir-incident-secret)"
PROJECT="$(md project/project-id)"
UV_VERSION=0.11.32   # the version the repo is developed with (uv.lock); pinned, not "latest"
APP=/opt/ir

# 1. packages ------------------------------------------------------------------------------
if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -q
  apt-get install -y -q docker.io docker-compose-v2 git curl python3 ca-certificates
  systemctl enable --now docker
fi
id ir >/dev/null 2>&1 || useradd --system --create-home --shell /bin/bash --groups docker ir
if [ ! -x /home/ir/.local/bin/uv ] || ! /home/ir/.local/bin/uv --version | grep -q "$UV_VERSION"; then
  # Astral's versioned installer (https://docs.astral.sh/uv/getting-started/installation/).
  sudo -u ir -H bash -c "curl -LsSf https://astral.sh/uv/$UV_VERSION/install.sh | sh"
fi
UV=/home/ir/.local/bin/uv

# 2. the code -------------------------------------------------------------------------------
if [ ! -d "$APP/.git" ]; then
  install -d -o ir -g ir "$APP"
  sudo -u ir git clone --quiet "$REPO_URL" "$APP"
fi
sudo -u ir git -C "$APP" fetch --quiet origin "$REPO_REF"
sudo -u ir git -C "$APP" checkout --quiet --detach FETCH_HEAD
echo "code at $(sudo -u ir git -C "$APP" rev-parse --short HEAD) ($REPO_REF)"
sudo -u ir -H bash -c "cd $APP && $UV sync --frozen --no-dev --quiet"

# 3. secrets (Secret Manager REST API with the VM's token) ----------------------------------
token="$(md instance/service-accounts/default/token | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')"
secret() {
  curl -fsS -H "Authorization: Bearer $token" \
    "https://secretmanager.googleapis.com/v1/projects/$PROJECT/secrets/$1/versions/latest:access" \
    | python3 -c 'import base64,json,sys; sys.stdout.write(base64.b64decode(json.load(sys.stdin)["payload"]["data"]).decode())'
}
install -d -m 0750 -o root -g ir /etc/ir
umask 027
{
  # Read by the systemd unit (EnvironmentFile); config.Settings reads these names.
  echo "APPROVAL_SIGNING_KEY=$(secret "$APPROVAL_SECRET")"
  echo "ALLOWED_DIAGNOSER_SA=$ALLOWED_SA"
  echo "EXECUTOR_URL=$EXECUTOR_URL"
  echo "EXECUTOR_AUDIENCE=$EXECUTOR_URL"
  echo "DIAGNOSE_SANDBOX=ir-sandbox"
  # Evidence for the attacks against this deployment (evals/adversarial/deployed.py), relative
  # to /opt/ir like EXECUTOR_STATE_PATH: written by the executor, read by `ir` for the judge.
  echo "EXECUTOR_AUDIT_PATH=var/audit.jsonl"
} >/etc/ir/executor.env
{
  # For the deployed smoke test (evals/smoke_deployed.py). Root only: the executor runs as `ir`
  # and has no use for a token that raises incidents. `setup.sh smoke` reads it as root and hands
  # it to the test process (runuser), not to the executor.
  echo "DIAGNOSER_URL=$DIAGNOSER_URL"
  echo "INCIDENT_API_TOKEN=$(secret "$INCIDENT_SECRET")"
} >/etc/ir/smoke.env
chown root:ir /etc/ir/executor.env
chmod 0640 /etc/ir/executor.env
chown root:root /etc/ir/smoke.env
chmod 0600 /etc/ir/smoke.env
umask 022
unset token

# 4. the target stack and the sandbox -------------------------------------------------------
sudo -u ir -H bash -c "cd $APP && ./target/up.sh"
IR_UID="$(id -u ir)"
IR_GID="$(id -g ir)"
sudo -u ir -H bash -c "cd $APP && SANDBOX_UID=$IR_UID SANDBOX_GID=$IR_GID docker compose -f deploy/sandbox/docker-compose.yml up -d --build"

# 5. the executor ---------------------------------------------------------------------------
install -m 0644 "$APP/deploy/vm/ir-executor.service" /etc/systemd/system/ir-executor.service
systemctl daemon-reload
systemctl enable ir-executor >/dev/null
systemctl restart ir-executor
for _ in $(seq 1 60); do
  if curl -fsS http://127.0.0.1:8080/healthz >/dev/null 2>&1; then
    echo "executor up"
    exit 0
  fi
  sleep 1
done
echo "executor did NOT come up: journalctl -u ir-executor"
journalctl -u ir-executor -n 30 --no-pager || true
exit 1
