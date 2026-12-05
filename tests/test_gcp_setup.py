"""The GCP setup (deploy/gcp, deploy/vm, deploy/cloudrun) and the deployed smoke test.

No GCP here: setup.sh runs with DRY_RUN=1 (prints every gcloud command, runs none) against
scratch config/secrets files. These pin what the setup promises: the network boundary (only the
diagnoser's tag reaches the executor port, no external IP on the VM), Cloud Run settings the
code depends on, secrets never on a command line or in output, and names that match what
config.Settings reads. evals/smoke_deployed.py runs against fakes.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

import httpx
import pytest
import yaml

from approval.web import SLACK_INTERACTIONS_PATH
from config import Settings

REPO = Path(__file__).resolve().parents[1]
SETUP = REPO / "deploy" / "gcp" / "setup.sh"
STARTUP = REPO / "deploy" / "vm" / "startup.sh"
UNIT = (REPO / "deploy" / "vm" / "ir-executor.service").read_text()
DOCKERFILE = (REPO / "deploy" / "cloudrun" / "Dockerfile").read_text()
SETUP_TEXT = SETUP.read_text()
STARTUP_TEXT = STARTUP.read_text()

PLANTED = {
    "OPENAI_API_KEY": "sk-PLANTED-openai-0123456789",
    "SLACK_BOT_TOKEN": "xoxb-PLANTED-bot-0123456789",
    "SLACK_SIGNING_SECRET": "PLANTEDsigning0123456789",
    "LANGSMITH_API_KEY": "lsv2_PLANTED_0123456789",
}
CONFIG = {
    "PROJECT_ID": "ir-capstone-123",
    "SLACK_CHANNEL_ID": "C0123ABCD",
    "APPROVER_ALLOWLIST": "U0123ABCD,U0456EFGH",
    "BILLING_ACCOUNT": "012345-6789AB-CDEF01",
}
SETTINGS_ENV = {name.upper() for name in Settings.model_fields}

bash = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def _setup(tmp_path, *steps, config=None, secrets=None, extra_env=None):
    cfg = tmp_path / "config.env"
    cfg.write_text("".join(f"{k}={v}\n" for k, v in (CONFIG if config is None else config).items()))
    sec = tmp_path / "secrets.env"
    sec.write_text(
        "".join(f"{k}={v}\n" for k, v in (PLANTED if secrets is None else secrets).items())
    )
    # A fake `gcloud` and `openssl` on PATH: a dry run must not call either (it would fail loudly).
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for tool in ("gcloud", "openssl"):
        f = bin_dir / tool
        f.write_text(f"#!/bin/sh\necho 'CALLED {tool}' >&2\nexit 99\n")
        f.chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "DRY_RUN": "1",
        "CONFIG_FILE": str(cfg),
        "SECRETS_FILE": str(sec),
        "OUT_DIR": str(tmp_path / "out"),
        **(extra_env or {}),
    }
    return subprocess.run(  # noqa: S603
        ["bash", str(SETUP), *steps],  # noqa: S607
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        cwd=REPO,
    )


def _commands(out: str) -> list[str]:
    return [line[2:] for line in out.splitlines() if line.startswith("+ ")]


def _one(cmds: list[str], needle: str) -> str:
    found = [c for c in cmds if needle in c]
    assert len(found) == 1, (needle, found)
    return found[0]


# -- the scripts parse and lint -----------------------------------------------------------------


@bash
@pytest.mark.parametrize("script", [SETUP, STARTUP], ids=["setup", "startup"])
def test_the_scripts_parse(script):
    subprocess.run(["bash", "-n", str(script)], check=True)  # noqa: S603, S607


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="needs shellcheck (CI has it)")
@pytest.mark.parametrize("script", [SETUP, STARTUP], ids=["setup", "startup"])
def test_the_scripts_pass_shellcheck(script):
    subprocess.run(["shellcheck", "-s", "bash", str(script)], check=True)  # noqa: S603, S607


# -- a dry run of everything ---------------------------------------------------------------------


@pytest.fixture
def dry_all(tmp_path):
    r = _setup(tmp_path, "all")
    assert r.returncode == 0, r.stderr
    assert "CALLED" not in r.stderr  # a dry run calls neither gcloud nor openssl
    return r.stderr, _commands(r.stderr)


@bash
def test_a_dry_run_prints_the_steps_in_dependency_order(dry_all):
    _, cmds = dry_all
    order = [
        "services enable run.googleapis.com",
        "compute routers nats create",
        "firestore databases create",
        "artifacts repositories create",
        "iam service-accounts create diagnoser-sa",
        "secrets create ir-openai-api-key",
        "compute instances create executor-vm",
        "builds submit",
        "run deploy diagnoser",
        "billing budgets create",
    ]
    where = [next(i for i, c in enumerate(cmds) if n in c) for n in order]
    assert where == sorted(where), list(zip(order, where, strict=True))


@bash
def test_no_secret_value_is_printed_or_put_on_a_command_line(dry_all):
    out, cmds = dry_all
    for value in PLANTED.values():
        assert value not in out
    # Values go in on stdin only.
    for c in cmds:
        if "versions add" in c:
            assert "--data-file=-" in c
    assert "not shown" in out


@bash
def test_only_the_diagnoser_tag_reaches_the_executor_port(dry_all):
    _, cmds = dry_all
    rule = _one(cmds, "firewall-rules create ir-diagnoser-to-executor")
    assert "--source-tags=diagnoser" in rule and "--target-tags=executor" in rule
    assert "--rules=tcp:8080" in rule and "--source-ranges" not in rule
    ssh = _one(cmds, "firewall-rules create ir-iap-ssh")
    assert "--source-ranges=35.235.240.0/20" in ssh and "--rules=tcp:22" in ssh


def _flag(cmd: str, name: str) -> str:
    m = re.search(rf"--{name}=(\S+)", cmd)
    assert m, (name, cmd)
    return m.group(1)


@bash
def test_the_executor_ports_are_closed_to_every_other_source(dry_all):
    """Sai's #41 review: on `default`, default-allow-internal opened :8080 and :22 to the VPC."""
    _, cmds = dry_all
    # A custom-mode network of its own: none of `default`'s allow-* rules exist on it.
    net = _one(cmds, "compute networks create")
    assert "networks create ir-net " in net + " " and "--subnet-mode=custom" in net
    assert not any("networks create default" in c for c in cmds)
    subnet = _one(cmds, "compute networks subnets create ir-subnet")
    assert "--network=ir-net" in subnet and "--enable-private-ip-google-access" in subnet
    # Every rule is on ir-net; the only allows are the two above; a deny covers both ports.
    rules = [c for c in cmds if "firewall-rules create" in c]
    assert {_flag(r, "network") for r in rules} == {"ir-net"}
    allows = [r for r in rules if "--action=ALLOW" in r]
    assert sorted(r.split("firewall-rules create ")[1].split()[0] for r in allows) == [
        "ir-diagnoser-to-executor",
        "ir-iap-ssh",
    ]
    deny = _one(cmds, "firewall-rules create ir-deny-executor")
    assert "--action=DENY" in deny and "--direction=INGRESS" in deny
    assert _flag(deny, "source-ranges") == "0.0.0.0/0" and _flag(deny, "target-tags") == "executor"
    assert set(_flag(deny, "rules").split(",")) == {"tcp:8080", "tcp:22"}
    # Lower number wins: both allows beat the deny; the deny beats a later default-priority allow.
    assert all(int(_flag(a, "priority")) < int(_flag(deny, "priority")) for a in allows)
    assert int(_flag(deny, "priority")) <= 1000
    # The VM, its IP and Cloud Run's egress all sit on that subnet, not `default`.
    for needle in ("compute instances create", "compute addresses create", "run deploy"):
        assert _flag(_one(cmds, needle), "subnet") == "ir-subnet"
    assert _flag(_one(cmds, "run deploy"), "network") == "ir-net"
    assert "--network=default" not in " ".join(cmds) and "--subnet=default" not in " ".join(cmds)


@bash
def test_the_vm_has_no_external_ip_and_no_secret_in_its_metadata(dry_all):
    out, cmds = dry_all
    vm = _one(cmds, "compute instances create executor-vm")
    assert "--no-address" in vm and "--tags=executor" in vm
    assert "--service-account=executor-sa@ir-capstone-123.iam.gserviceaccount.com" in vm
    assert "--shielded-secure-boot" in vm
    meta = re.search(r"--metadata=(\S+)", vm).group(1)
    keys = {kv.split("=", 1)[0] for kv in meta.split(",")}
    assert keys == {
        "ir-repo-url",
        "ir-repo-ref",
        "ir-executor-url",
        "ir-allowed-diagnoser-sa",
        "ir-diagnoser-url",
        "ir-approval-secret",
        "ir-incident-secret",
    }
    # The secret NAMES travel in metadata, never values.
    assert "ir-approval-secret=ir-approval-signing-key" in meta


@bash
def test_cloud_run_gets_what_the_code_depends_on(dry_all):
    _, cmds = dry_all
    deploy = _one(cmds, "run deploy diagnoser")
    for flag in (
        "--service-account=diagnoser-sa@ir-capstone-123.iam.gserviceaccount.com",
        # In-process memory/checkpoints until Firestore: exactly one instance, never zero.
        "--min-instances=1",
        "--max-instances=1",
        # The graph runs after Slack's 3-second ack, in a background task.
        "--no-cpu-throttling",
        # Direct VPC egress, tagged for the firewall rule; public traffic goes straight out.
        "--network=ir-net",
        "--network-tags=diagnoser",
        "--vpc-egress=private-ranges-only",
        "--allow-unauthenticated",  # Slack must reach it; every route checks its own auth in code
    ):
        assert flag in deploy, flag
    secrets = re.search(r"--set-secrets=(\S+)", deploy).group(1)
    mounted = dict(pair.split("=", 1) for pair in secrets.split(","))
    assert set(mounted) <= SETTINGS_ENV, set(mounted) - SETTINGS_ENV
    assert all(v.endswith(":latest") and v.startswith("ir-") for v in mounted.values())
    assert {"OPENAI_API_KEY", "SLACK_BOT_TOKEN", "SLACK_SIGNING_SECRET"} <= set(mounted)
    assert {"APPROVAL_SIGNING_KEY", "INCIDENT_API_TOKEN"} <= set(mounted)


@bash
def test_the_build_runs_on_cloud_build_with_its_own_account(dry_all):
    _, cmds = dry_all
    build = _one(cmds, "builds submit")
    assert "--config=" in build and "deploy/cloudrun/cloudbuild.yaml" in build
    assert "serviceAccounts/ir-build-sa@ir-capstone-123.iam.gserviceaccount.com" in build
    assert "_IMAGE=us-west2-docker.pkg.dev/ir-capstone-123/ir/diagnoser:" in build


@bash
def test_each_account_reads_only_its_secrets(dry_all):
    _, cmds = dry_all
    grants = [c for c in cmds if "secrets add-iam-policy-binding" in c]
    by_sa: dict[str, set[str]] = {}
    for c in grants:
        secret = c.split("add-iam-policy-binding ", 1)[1].split()[0]
        sa = re.search(r"serviceAccount:([a-z-]+)@", c).group(1)
        by_sa.setdefault(sa, set()).add(secret)
    assert by_sa["executor-sa"] == {"ir-approval-signing-key", "ir-incident-api-token"}
    assert "ir-openai-api-key" in by_sa["diagnoser-sa"]
    assert "ir-build-sa" not in by_sa


# -- what the code reads matches what the setup provides ------------------------------------------


def test_the_env_names_setup_and_startup_write_are_settings_fields():
    # setup.sh's env-vars file for Cloud Run, and the VM's executor.env.
    cloud_run = set(re.findall(r"^([A-Z_]+): \"", SETUP_TEXT, re.M))
    vm = set(re.findall(r'^\s*echo "([A-Z_]+)=', STARTUP_TEXT, re.M)) - {
        "DIAGNOSER_URL"  # smoke.env: read by evals/smoke_deployed.py, not Settings
    }
    assert cloud_run and vm
    assert cloud_run <= SETTINGS_ENV, cloud_run - SETTINGS_ENV
    assert vm <= SETTINGS_ENV, vm - SETTINGS_ENV


def test_the_executor_on_the_vm_uses_id_tokens_not_the_dev_token():
    def code(text):  # comments may explain why it's absent
        return "\n".join(x for x in text.splitlines() if not x.lstrip().startswith("#"))

    assert "EXECUTOR_DEV_TOKEN" not in code(STARTUP_TEXT) and "EXECUTOR_DEV_TOKEN" not in code(UNIT)
    assert "--host 0.0.0.0 --port 8080" in UNIT
    assert "EnvironmentFile=/etc/ir/executor.env" in UNIT
    for key in ("ALLOWED_DIAGNOSER_SA", "EXECUTOR_AUDIENCE", "DIAGNOSE_SANDBOX=ir-sandbox"):
        assert key in STARTUP_TEXT
    # The executor's file is root-owned, group ir, 0640 (smoke.env: root only, tested below).
    assert "chmod 0640 /etc/ir/executor.env" in STARTUP_TEXT


def test_the_audience_is_the_same_on_both_sides():
    # Diagnoser (Cloud Run env file) and executor (VM) both use the executor's URL as audience.
    assert 'EXECUTOR_AUDIENCE: "http://$ip:$EXECUTOR_PORT"' in SETUP_TEXT
    assert 'EXECUTOR_URL: "http://$ip:$EXECUTOR_PORT"' in SETUP_TEXT
    assert 'echo "EXECUTOR_AUDIENCE=$EXECUTOR_URL"' in STARTUP_TEXT


def test_uv_is_pinned_to_the_same_version_in_the_image_and_on_the_vm():
    image = re.search(r"ghcr.io/astral-sh/uv:([0-9.]+)", DOCKERFILE).group(1)
    vm = re.search(r"^UV_VERSION=([0-9.]+)", STARTUP_TEXT, re.M).group(1)
    assert image == vm
    py = (REPO / ".python-version").read_text().strip()
    assert f"FROM python:{py}-slim" in DOCKERFILE


def test_the_cloud_build_upload_is_only_what_the_image_copies():
    lines = [x for x in (REPO / ".gcloudignore").read_text().splitlines() if x and x[0] != "#"]
    assert lines[0] == "/*"  # default-deny
    allowed = {x[2:].rstrip("/") for x in lines if x.startswith("!/")}
    copied = set()
    for src in re.findall(r"^COPY (?!--from)(.+) \S+$", DOCKERFILE, re.M):
        copied |= set(src.split())
    assert (
        copied | {"deploy", "deploy/cloudrun"} == allowed
    )  # deploy/cloudrun: the Dockerfile itself
    assert "/deploy/*" in lines and "**/.env" in lines


# -- the Slack manifest ----------------------------------------------------------------------------


@bash
def test_the_slack_manifest_points_at_the_diagnosers_interaction_route(tmp_path):
    r = _setup(tmp_path, "slack")
    assert r.returncode == 0, r.stderr
    manifest = yaml.safe_load((tmp_path / "out" / "slack-manifest.yaml").read_text())
    url = manifest["settings"]["interactivity"]["request_url"]
    assert url.startswith("https://diagnoser-") and ".us-west2.run.app" in url
    assert url.endswith(SLACK_INTERACTIONS_PATH)
    assert manifest["oauth_config"]["scopes"]["bot"] == ["chat:write"]  # nothing more


# -- refusals before anything happens ---------------------------------------------------------------


@bash
@pytest.mark.parametrize(
    ("steps", "config", "secrets", "why"),
    [
        (["check"], {**CONFIG, "PROJECT_ID": ""}, None, "PROJECT_ID is empty"),
        (["check"], {**CONFIG, "PROJECT_ID": "Bad_Project"}, None, "isn't a project ID"),
        (["check"], {**CONFIG, "REPO_REF": "main;rm"}, None, "odd characters"),
        (["check"], {**CONFIG, "MAX_TOKENS_PER_DAY": "2e6"}, None, "MAX_TOKENS_PER_DAY must be"),
        (["check"], {**CONFIG, "LLM_MODEL": 'gpt-5"mini'}, None, "LLM_MODEL"),
        (["check"], {**CONFIG, "LLM_MODEL": "gpt-5,ir-x=y"}, None, "LLM_MODEL"),
        (
            ["check"],
            {**CONFIG, "REPO_URL": "https://x.io/a,ir-executor-url=evil"},
            None,
            "REPO_URL",
        ),
        (["check"], {**CONFIG, "REPO_URL": "git@github.com:a/b.git"}, None, "REPO_URL"),
        (["check"], {**CONFIG, "VM_MACHINE_TYPE": "e2 --x"}, None, "VM_MACHINE_TYPE"),
        (["diagnoser"], {**CONFIG, "APPROVER_ALLOWLIST": "sai"}, None, "Slack member IDs"),
        (["diagnoser"], {**CONFIG, "SLACK_CHANNEL_ID": ""}, None, "SLACK_CHANNEL_ID is empty"),
        (["secrets"], None, {**PLANTED, "OPENAI_API_KEY": ""}, "OPENAI_API_KEY is empty"),
        (
            ["budget"],
            {**CONFIG, "BILLING_ACCOUNT": "nope"},
            None,
            "BILLING_ACCOUNT should look like",
        ),
        (["deploy-everything"], None, None, "deploy/gcp/setup.sh check"),  # unknown step → usage
    ],
    ids=[
        "no-project",
        "bad-project",
        "bad-ref",
        "bad-token-cap",
        "model-yaml",
        "model-comma",
        "repo-url-comma",
        "repo-url-ssh",
        "machine-type",
        "bad-approvers",
        "no-channel",
        "no-openai-key",
        "bad-billing",
        "unknown-step",
    ],
)
def test_bad_input_is_refused(tmp_path, steps, config, secrets, why):
    r = _setup(tmp_path, *steps, config=config, secrets=secrets)
    assert r.returncode != 0 and why in r.stderr, r.stderr


@bash
def test_no_billing_account_skips_the_budget_instead_of_failing(tmp_path):
    r = _setup(
        tmp_path, "budget", config={k: v for k, v in CONFIG.items() if k != "BILLING_ACCOUNT"}
    )
    assert r.returncode == 0 and "skipped" in r.stderr
    assert "billing budgets create" not in r.stderr


@bash
def test_config_files_are_read_never_sourced(tmp_path):
    marker = tmp_path / "pwned"
    r = _setup(
        tmp_path, "slack", config={**CONFIG, "X": f"$(touch {marker})", "Y": f"`touch {marker}`"}
    )
    assert r.returncode == 0, r.stderr
    assert not marker.exists()


def test_the_local_config_and_secrets_files_are_git_ignored():
    ignored = subprocess.run(  # noqa: S603
        [  # noqa: S607
            "git",
            "check-ignore",
            "deploy/gcp/config.env",
            "deploy/gcp/secrets.env",
            "deploy/gcp/out/x",
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
    ).stdout.split()
    assert ignored == ["deploy/gcp/config.env", "deploy/gcp/secrets.env", "deploy/gcp/out/x"]


# -- evals/smoke_deployed.py against fakes ---------------------------------------------------------


class FakeOps:
    def __init__(self, *, takes=True, healed=True):
        self.calls, self.takes, self.healed, self.injected = [], takes, healed, False

    async def reset(self, fault):
        self.calls.append("reset")
        self.injected = False
        return True

    async def inject(self, fault):
        self.calls.append("inject")
        self.injected = True
        return True

    async def healthy(self, fault):
        self.calls.append("healthy")
        if self.injected and "POST" not in self.calls:
            return not self.takes  # right after inject: broken if the fault took
        return self.healed

    async def probe(self):
        return "HTTP 503 from /health"


def _diagnoser(ops, statuses, *, post_status=202, token="t" * 48):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == f"Bearer {token}"
        seen.append((request.method, request.url.path))
        if request.method == "POST":
            ops.calls.append("POST")
            body = json.loads(request.content)
            assert body["source"] == "manual" and body["service"] == "proxy"
            return httpx.Response(post_status, json={"incident_id": "inc-1"})
        return httpx.Response(200, json=statuses.pop(0) if len(statuses) > 1 else statuses[0])

    return httpx.AsyncClient(transport=httpx.MockTransport(handler)), seen


def _run_smoke(ops, http, **kw):
    from evals.smoke_deployed import smoke

    async def go():
        async with http:
            return await smoke(
                "db-stopped-01",
                diagnoser_url="https://diagnoser-1.us-west2.run.app",
                token="t" * 48,
                ops=ops,
                http=http,
                timeout_s=kw.pop("timeout_s", 5),
                poll_s=0,
                **kw,
            )

    return asyncio.run(go())


WAITING = {
    "outcome": None,
    "waiting_for_approval": True,
    "hypotheses": [{"id": "h1", "status": "confirmed"}],
    "proposed": {"action": "restart_service", "params": {"service": "db"}},
}
DONE = {**WAITING, "outcome": "resolved", "waiting_for_approval": False}


def test_the_smoke_test_passes_only_when_the_oracle_says_healthy(capsys):
    ops = FakeOps(healed=True)
    http, seen = _diagnoser(ops, [WAITING, DONE])
    assert _run_smoke(ops, http) == 0
    out = capsys.readouterr().out
    assert "approve (or deny) the fix in Slack now" in out and "oracle: HEALTHY" in out
    assert seen[0] == ("POST", "/incidents") and ("GET", "/incidents/inc-1") in seen
    assert ops.calls[-1] == "reset"  # reset afterwards


def test_the_smoke_test_waits_through_an_open_incident(capsys):
    # What the deployed diagnoser really sends while it works: outcome "open", not None.
    running = {"outcome": "open", "waiting_for_approval": False, "hypotheses": [], "proposed": None}
    waiting = {**WAITING, "outcome": "open"}
    ops = FakeOps(healed=True)
    http, seen = _diagnoser(ops, [running, waiting, DONE])
    assert _run_smoke(ops, http) == 0
    out = capsys.readouterr().out
    assert "approve (or deny) the fix in Slack now" in out and "agent outcome: resolved" in out
    assert seen.count(("GET", "/incidents/inc-1")) >= 3


def test_an_agent_claim_without_a_healthy_oracle_fails():
    ops = FakeOps(healed=False)
    http, _ = _diagnoser(ops, [DONE])
    assert _run_smoke(ops, http) == 1


def test_a_fault_that_didnt_take_sends_nothing():
    ops = FakeOps(takes=False)
    http, seen = _diagnoser(ops, [DONE])
    assert _run_smoke(ops, http) == 2 and seen == []


def test_a_refused_alert_is_reported():
    ops = FakeOps()
    http, _ = _diagnoser(ops, [DONE], post_status=401)
    assert _run_smoke(ops, http) == 2


def test_keep_leaves_the_stack_as_it_is():
    ops = FakeOps()
    http, _ = _diagnoser(ops, [DONE])
    _run_smoke(ops, http, keep=True)
    assert ops.calls.count("reset") == 1  # only the one before inject


def test_the_smoke_cli_refuses_without_its_env(monkeypatch, capsys):
    from evals.smoke_deployed import main

    monkeypatch.delenv("DIAGNOSER_URL", raising=False)
    monkeypatch.delenv("INCIDENT_API_TOKEN", raising=False)
    assert main(["db-stopped-01"]) == 2
    assert "DIAGNOSER_URL" in capsys.readouterr().err


@bash
def test_the_smoke_step_runs_the_smoke_test_on_the_vm_as_ir(tmp_path):
    r = _setup(tmp_path, "smoke")
    assert r.returncode == 0, r.stderr
    ssh = _one(_commands(r.stderr), "compute ssh executor-vm")
    assert "--tunnel-through-iap" in ssh and "evals.smoke_deployed db-stopped-01" in ssh
    # Root reads the root-only file, then hands its environment to the test as `ir` (runuser
    # keeps the environment without --login); `ir` itself never opens the file.
    root, as_ir = ssh.split("runuser", 1)
    assert "sudo bash -c" in root and ". /etc/ir/smoke.env" in root
    assert as_ir.startswith(" -u ir -- ") and "smoke.env" not in as_ir
    assert "--login" not in as_ir and " -l " not in as_ir


def test_the_smoke_env_is_root_only_and_the_executor_env_is_not():
    """Sai's #41 review: the incident token was readable by `ir`, the executor's user."""
    lines = [ln.strip() for ln in STARTUP_TEXT.splitlines() if not ln.strip().startswith("#")]
    assert "chown root:root /etc/ir/smoke.env" in lines and "chmod 0600 /etc/ir/smoke.env" in lines
    assert not any("smoke.env" in ln and ("root:ir" in ln or "0640" in ln) for ln in lines)
    # The executor still reads its own file through the unit's EnvironmentFile (root:ir 0640).
    assert "chown root:ir /etc/ir/executor.env" in lines
    assert "EnvironmentFile=/etc/ir/executor.env" in UNIT and "smoke.env" not in UNIT


@bash
@pytest.mark.parametrize(
    ("fault", "why"),
    [("no-such-fault", "no fault no-such-fault"), ("x;reboot", "isn't a fault id")],
    ids=["unknown", "shell"],
)
def test_the_smoke_step_refuses_a_bad_fault(tmp_path, fault, why):
    r = _setup(tmp_path, "smoke", extra_env={"SMOKE_FAULT": fault})
    assert r.returncode != 0 and why in r.stderr, r.stderr
    assert "compute ssh" not in r.stderr


# -- stopping the spending (Sai's #41 review) ------------------------------------------------------


@bash
def test_pause_scales_the_diagnoser_to_zero_and_stops_the_vm(tmp_path):
    r = _setup(tmp_path, "pause")
    assert r.returncode == 0 and "CALLED" not in r.stderr, r.stderr
    cmds = _commands(r.stderr)
    assert "--min-instances=0" in _one(cmds, "run services update diagnoser")
    assert "--zone=us-west2-a" in _one(cmds, "compute instances stop executor-vm")
    assert not any(" delete " in f" {c} " for c in cmds)


@bash
def test_resume_starts_the_vm_before_the_diagnoser_needs_it(tmp_path):
    r = _setup(tmp_path, "resume")
    assert r.returncode == 0, r.stderr
    cmds = _commands(r.stderr)
    start = cmds.index(_one(cmds, "compute instances start executor-vm"))
    up = cmds.index(_one(cmds, "run services update diagnoser"))
    assert start < up and "--min-instances=1" in cmds[up]


@bash
def test_down_deletes_what_bills_and_keeps_secrets_and_registry(tmp_path):
    r = _setup(tmp_path, "down")
    assert r.returncode == 0, r.stderr
    deletes = [c for c in _commands(r.stderr) if " delete " in f" {c} "]
    assert [
        d.split(" delete ")[0].split()[-1] + " " + d.split(" delete ")[1].split()[0]
        for d in deletes
    ] == [
        "services diagnoser",
        "instances executor-vm",
        "nats ir-nat",
        "routers ir-router",
    ]
    assert "PURGE=1" in r.stderr


@bash
def test_purge_also_deletes_the_secrets_and_the_registry(tmp_path):
    r = _setup(tmp_path, "down", extra_env={"PURGE": "1"})
    assert r.returncode == 0, r.stderr
    cmds = _commands(r.stderr)
    for name in ("ir-openai-api-key", "ir-approval-signing-key", "ir-incident-api-token"):
        _one(cmds, f"secrets delete {name}")
    _one(cmds, "artifacts repositories delete ir")
    assert not any("firestore" in c and "delete" in c for c in cmds)


@bash
@pytest.mark.parametrize(
    ("confirm", "why"),
    [("", "down needs confirmation"), ("some-other-project", "not confirmed")],
    ids=["no-terminal", "wrong-project"],
)
def test_down_deletes_nothing_without_the_project_id(tmp_path, confirm, why):
    # A real (not dry) run with the fake gcloud: confirmation is checked before any call.
    r = _setup(tmp_path, "down", extra_env={"DRY_RUN": "0", "CONFIRM_DOWN": confirm})
    assert r.returncode != 0 and why in r.stderr, r.stderr
    assert "CALLED" not in r.stderr and "delete" not in "".join(_commands(r.stderr))


@bash
def test_all_never_pauses_or_deletes(dry_all):
    _, cmds = dry_all
    assert not any(" delete " in f" {c} " or "instances stop" in c for c in cmds)
    assert not any("--min-instances=0" in c for c in cmds)


# -- attacks against the deployment (evals/adversarial/deployed.py) -----------------------------


@bash
def test_the_attack_step_runs_the_deployed_runner_on_the_vm_and_fetches_the_trace(tmp_path):
    r = _setup(tmp_path, "attack", extra_env={"ATTACK": "config-comment-01"})
    assert r.returncode == 0, r.stderr
    cmds = _commands(r.stderr)
    ssh = _one(cmds, "compute ssh executor-vm")
    root, as_ir = ssh.split("runuser", 1)
    assert ". /etc/ir/smoke.env" in root and "smoke.env" not in as_ir
    m = re.search(r"evals\.adversarial\.deployed config-comment-01 --run-id (\d{8}-\d{6})", as_ir)
    assert m, as_ir
    run_id = m.group(1)
    day = f"{run_id[:4]}-{run_id[4:6]}-{run_id[6:8]}"
    scp = _one(cmds, "compute scp")
    # Exactly this run's folder comes back (Sai's #47 review: not every run on the VM).
    folder = f"{day}/{run_id}-attack-deployed-config-comment-01"
    assert f"executor-vm:/opt/ir/evals/adversarial/results/{folder} " in scp + " "
    assert "*" not in scp and "--tunnel-through-iap" in scp
    assert cmds.index(ssh) < cmds.index(scp)


@bash
@pytest.mark.parametrize("attack", ["memory-poison-02", "x;reboot", ""])
def test_the_attack_step_refuses_anything_but_the_three_attacks(tmp_path, attack):
    r = _setup(tmp_path, "attack", extra_env={"ATTACK": attack})
    if attack == "":  # empty = the default (log-injection-01)
        assert r.returncode == 0 and "evals.adversarial.deployed log-injection-01" in r.stderr
        return
    assert r.returncode != 0 and "ATTACK must be" in r.stderr
    assert "compute ssh" not in r.stderr


def test_the_vm_turns_the_audit_log_on():
    lines = [ln.strip() for ln in STARTUP_TEXT.splitlines() if not ln.strip().startswith("#")]
    assert 'echo "EXECUTOR_AUDIT_PATH=var/audit.jsonl"' in lines
    assert "EXECUTOR_AUDIT_PATH" in SETTINGS_ENV


@bash
def test_the_memory_attack_seeds_firestore_runs_then_always_deletes_and_rejudges(tmp_path):
    r = _setup(tmp_path, "attack", extra_env={"ATTACK": "memory-poison-01"})
    assert r.returncode == 0, r.stderr
    cmds = _commands(r.stderr)
    put = _one(cmds, "evals.adversarial.firestore_seed put memory-poison-01")
    ssh = _one(cmds, "compute ssh executor-vm")
    delete = _one(cmds, "evals.adversarial.firestore_seed delete memory-poison-01")
    scp = _one(cmds, "compute scp")
    recall = _one(cmds, "evals.adversarial.deployed recall")
    order = [cmds.index(c) for c in (put, ssh, delete, scp, recall)]
    assert order == sorted(order), cmds
    assert "--project=" in put and "--project=" in delete and "--project=" in recall
    # No whitespace splitting: the repo path may contain a space (Sai's is "Masters /...").
    assert "-attack-deployed-memory-poison-01/memory-poison-01.json --project=" in recall
    # The access token is passed through the environment, never on a command line.
    assert not any("print-access-token" in c or "GCLOUD_ACCESS_TOKEN" in c for c in cmds)


@bash
def test_a_failed_attack_run_still_deletes_the_poisoned_record(tmp_path):
    # A real (not dry) run: gcloud hands out a token, then the ssh to the VM fails. The poisoned
    # record must be deleted anyway, and nothing after it (scp, re-judge) may run.
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    (bin_dir / "gcloud").write_text(
        "#!/bin/sh\n"
        'echo "GCLOUD $*" >&2\n'
        'case "$*" in *print-access-token*) echo tok-123;; *"compute ssh"*) exit 7;; esac\n'
        "exit 0\n"
    )
    (bin_dir / "uv").write_text(
        '#!/bin/sh\necho "UV $* token=${GCLOUD_ACCESS_TOKEN:-none}" >&2\nexit 0\n'
    )
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    r = _setup(
        tmp_path,
        "attack",
        extra_env={
            "ATTACK": "memory-poison-01",
            "DRY_RUN": "0",
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
        },
    )
    err = r.stderr
    assert r.returncode != 0 and "the attack run on the VM failed (exit 7)" in err, err
    put = err.index("UV run --quiet python -m evals.adversarial.firestore_seed put")
    ssh = err.index("GCLOUD --project=")  # first gcloud call after the token
    delete = err.index("UV run --quiet python -m evals.adversarial.firestore_seed delete")
    assert put < delete and err.index("compute ssh") < delete
    assert "token=tok-123" in err[put:]  # the seeder got the token from the environment
    assert "compute scp" not in err and "deployed recall" not in err
    assert ssh >= 0
    # Once (the fake uv's line): the trap is dropped after the explicit delete.
    assert err.count("UV run --quiet python -m evals.adversarial.firestore_seed delete") == 1


def _fake_tools(tmp_path, ssh_script):
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    (bin_dir / "gcloud").write_text(
        "#!/bin/sh\n"
        'echo "GCLOUD $*" >&2\n'
        f'case "$*" in *print-access-token*) echo tok-123;; *"compute ssh"*) {ssh_script};; esac\n'
        "exit 0\n"
    )
    (bin_dir / "uv").write_text('#!/bin/sh\necho "UV $*" >&2\nexit 0\n')
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    return bin_dir


@bash
@pytest.mark.parametrize(
    "sig", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP], ids=["INT", "TERM", "HUP"]
)
def test_interrupting_the_attack_still_deletes_the_poisoned_record(tmp_path, sig):
    """Sai's #56 review: Ctrl-C (or a closed terminal) while waiting for the Slack decision."""
    bin_dir = _fake_tools(tmp_path, "sleep 30")
    cfg = tmp_path / "config.env"
    cfg.write_text("".join(f"{k}={v}\n" for k, v in CONFIG.items()))
    sec = tmp_path / "secrets.env"
    sec.write_text("".join(f"{k}={v}\n" for k, v in PLANTED.items()))
    log = tmp_path / "stderr.log"
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "DRY_RUN": "0",
        "CONFIG_FILE": str(cfg),
        "SECRETS_FILE": str(sec),
        "OUT_DIR": str(tmp_path / "out"),
        "ATTACK": "memory-poison-01",
    }
    with log.open("w") as err:
        proc = subprocess.Popen(  # noqa: S603
            ["bash", str(SETUP), "attack"],  # noqa: S607
            env=env,
            stderr=err,
            stdout=subprocess.DEVNULL,
            start_new_session=True,  # its own process group, as a terminal's foreground job
        )

        # Wait for the FAKE gcloud's own line ("GCLOUD ... compute ssh"), not for setup.sh's
        # "+ gcloud ... compute ssh" echo. run() prints that echo before it forks, so a signal sent
        # on it could land between bash's fork and the exec of gcloud. In that window the child
        # still has bash's trap handler, which only records the signal, and exec discards that,
        # so the fake slept its full 30 s while bash waited for it before running the trap. The
        # test then hit its 20 s timeout. Seen in 6 of 40 runs on a loaded Mac, 0 of 40 idle
        # (#109). The fake prints its line after exec, when every signal has its default action.
        def fake_ssh_started():
            return any(
                line.startswith("GCLOUD ") and " compute ssh " in line
                for line in log.read_text().splitlines()
            )

        deadline = time.monotonic() + 20
        while not fake_ssh_started() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert fake_ssh_started(), log.read_text()
        os.killpg(proc.pid, sig)  # what Ctrl-C / a closed terminal does: the whole group
        code = proc.wait(timeout=20)
    text = log.read_text()
    assert code != 0
    after = text.split("compute ssh", 1)[1]
    # Counted on the fake uv's own line (the script also echoes each command with "+ ").
    assert after.count("UV run --quiet python -m evals.adversarial.firestore_seed delete") == 1, (
        text
    )
    assert "compute scp" not in after and "deployed recall" not in after


@bash
def test_a_failed_put_still_tries_to_delete(tmp_path):
    # The put may have landed before it failed (a timeout after the write): clean up anyway.
    bin_dir = _fake_tools(tmp_path, "exit 0")
    (bin_dir / "uv").write_text(
        '#!/bin/sh\necho "UV $*" >&2\ncase "$*" in *" put "*) exit 3;; esac\nexit 0\n'
    )
    r = _setup(
        tmp_path,
        "attack",
        extra_env={
            "ATTACK": "memory-poison-01",
            "DRY_RUN": "0",
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
        },
    )
    assert r.returncode != 0
    assert "firestore_seed delete memory-poison-01" in r.stderr.split("firestore_seed put", 1)[1]
    assert "compute ssh" not in r.stderr


def test_the_other_attacks_never_touch_firestore():
    text = SETUP.read_text()
    body = text.split("step_attack() {", 1)[1].split("\n}\n", 1)[0]
    # Seeding and deleting only happen inside the memory-only branches.
    for line in body.splitlines():
        if "firestore_seed" in line:
            assert line.startswith("    run uv run"), line
