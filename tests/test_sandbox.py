"""The diagnostics sandbox container: how the runner uses it, and what the container may touch.

No Docker here. The live test is tests/test_sandbox_docker.py (RUN_DOCKER_TESTS=1). These prove
what can be proven statically: a validated argv (and only a validated one) is what runs inside,
the in-container timeout backs the executor's, and the compose file keeps the promises
INTERFACES §2.4 makes (no real socket, read-only config, no root, no capabilities).
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest
import yaml

from config import Settings
from contracts import CommandResult, DiagnoseRequest
from executor.runner import SANDBOX_KILL_GRACE_S, SANDBOX_WORKDIR, CommandRunner, RunOutcome
from security import CommandValidator

REPO = Path(__file__).resolve().parents[1]
COMPOSE = yaml.safe_load((REPO / "deploy" / "sandbox" / "docker-compose.yml").read_text())
SANDBOX = COMPOSE["services"]["sandbox"]
DOCKERFILE = (REPO / "deploy" / "sandbox" / "Dockerfile").read_text()
PROXY = COMPOSE["services"]["proxy"]
PROXY_DOCKERFILE = (REPO / "deploy" / "sandbox" / "proxy.Dockerfile").read_text()
PROXY_DOCKERIGNORE = (REPO / "deploy" / "sandbox" / "proxy.Dockerfile.dockerignore").read_text()


class Recording(CommandRunner):
    """The real runner (validator and all) with process execution recorded, not run."""

    def __init__(self, **kw):
        super().__init__(
            CommandValidator(), env={"DOCKER_HOST": "unix:///var/run/docker.sock"}, **kw
        )
        self.calls: list[tuple[list[str], int, dict | None]] = []

    async def run_argv(self, argv, timeout_s, *, ctx=None, rule_id=None, env=None):
        self.calls.append((list(argv), timeout_s, env))
        return RunOutcome(
            "completed",
            CommandResult(exit_code=0, stdout="", stderr="", truncated=False, duration_ms=1),
            rule_id,
        )


def _diagnose(runner, argv, timeout_s=20):
    return asyncio.run(
        runner.diagnose(DiagnoseRequest(incident_id="i", command=argv, timeout_s=timeout_s))
    )


def test_a_validated_argv_runs_inside_the_sandbox_with_a_backup_timeout():
    runner = Recording(
        sandbox="ir-sandbox", diagnose_docker_host="unix:///tmp/ir-proxy/docker.sock"
    )
    out = _diagnose(runner, ["docker", "ps", "-a"], timeout_s=20)
    assert out.state == "completed"
    ((argv, timeout_s, env),) = runner.calls
    assert argv == [
        "docker", "exec", "--workdir", SANDBOX_WORKDIR, "ir-sandbox",
        "timeout", "-s", "KILL", str(20 + SANDBOX_KILL_GRACE_S),
        "docker", "ps", "-a",
    ]  # fmt: skip
    # The executor's own timeout is unchanged (a timeout is still FAILED "timeout"), and the
    # `docker exec` itself uses the executor's env: the sandbox has its own DOCKER_HOST (proxy).
    assert timeout_s == 20 and env is None


def test_a_refused_argv_never_reaches_the_sandbox():
    runner = Recording(sandbox="ir-sandbox")
    out = _diagnose(runner, ["sh", "-c", "id"])
    assert out.state == "rejected" and runner.calls == []


def test_sandbox_argv_passes_the_agents_arguments_one_by_one():
    # No shell anywhere: an argument with spaces or quotes stays ONE argument inside.
    runner = Recording(sandbox="ir-sandbox")
    argv = runner.sandbox_argv(["cat", "runtime/api.env"], 5)
    assert argv[-2:] == ["cat", "runtime/api.env"] and "sh" not in argv and "-c" not in argv


def test_without_a_sandbox_diagnostics_run_as_before():
    runner = Recording(diagnose_docker_host="unix:///tmp/ir-proxy/docker.sock")
    _diagnose(runner, ["docker", "ps"])
    ((argv, _, env),) = runner.calls
    assert argv == ["docker", "ps"] and env["DOCKER_HOST"] == "unix:///tmp/ir-proxy/docker.sock"


@pytest.mark.parametrize("bad", ["ir sandbox", "-rm", "x;id", "a" * 64, "../x"])
def test_diagnose_sandbox_must_be_a_plain_container_name(bad):
    with pytest.raises(ValueError):
        Settings(_env_file=None, diagnose_sandbox=bad)
    assert Settings(_env_file=None, diagnose_sandbox="ir-sandbox").diagnose_sandbox == "ir-sandbox"


# -- the container definition (deploy/sandbox/) --------------------------------------------------


def test_the_real_docker_socket_is_never_mounted():
    mounts = " ".join(SANDBOX.get("volumes", []))
    assert "docker.sock" not in mounts and "/var/run" not in mounts
    # Docker is reached only through the proxy's socket, in the volume the proxy writes it to,
    # mounted read-only (connect yes, replace no).
    assert SANDBOX["environment"]["DOCKER_HOST"] == "unix:///run/ir/docker.sock"
    assert "proxy-socket:/run/ir:ro" in SANDBOX["volumes"]


def test_only_the_runtime_config_is_mounted_and_read_only():
    files = [v for v in SANDBOX["volumes"] if not v.startswith("proxy-socket:")]
    assert files == ["../../target/runtime:/target/runtime:ro"]  # never known-good/, never rw
    assert SANDBOX_WORKDIR == "/target"  # so `cat runtime/x` reads the mounted file


def test_an_init_reaps_finished_processes():
    # busybox's `timeout` (in every sandboxed argv) leaves a watchdog process per exec; with
    # `sleep` as PID 1 nothing reaps it, and the pids_limit then refuses new execs ("procReady not
    # received" after ~60 execs, live on WSL2, 2026-11-30). `init: true` puts tini at PID 1.
    assert SANDBOX["init"] is True


def test_no_root_no_capabilities_read_only_root_filesystem():
    assert SANDBOX["read_only"] is True
    assert SANDBOX["cap_drop"] == ["ALL"] and "cap_add" not in SANDBOX
    assert "no-new-privileges:true" in SANDBOX["security_opt"]
    assert not SANDBOX.get("privileged")
    assert re.fullmatch(r"\$\{SANDBOX_UID:-\d+\}:\$\{SANDBOX_GID:-\d+\}", SANDBOX["user"])
    assert "0:" not in SANDBOX["user"].replace("${SANDBOX_UID:-1000}", "")
    assert SANDBOX["pids_limit"] and SANDBOX["mem_limit"]


# -- the proxy container (deploy/sandbox/proxy.Dockerfile; why it's a container: Sai's #31 review) --


def test_the_proxy_and_sandbox_share_the_socket_through_a_named_volume_not_a_host_path():
    # A host directory is what broke on macOS: a socket made on the Mac isn't connectable from
    # Docker Desktop's VM. A named volume lives where the containers run, on every platform.
    assert "proxy-socket" in COMPOSE["volumes"]
    assert "proxy-socket:/run/ir" in PROXY["volumes"]
    assert "proxy-socket:/run/ir:ro" in SANDBOX["volumes"]
    assert not any("PROXY_DIR" in v or v.startswith("/tmp") for v in SANDBOX["volumes"])
    assert SANDBOX["depends_on"]["proxy"]["condition"] == "service_healthy"


def test_only_the_proxy_has_the_real_socket_and_it_has_nothing_else():
    assert "/var/run/docker.sock:/var/run/docker.sock:ro" in PROXY["volumes"]
    assert len(PROXY["volumes"]) == 2  # the real socket and its own socket's volume
    assert PROXY["network_mode"] == "none"  # unix sockets only
    assert PROXY["read_only"] is True
    assert PROXY["cap_drop"] == ["ALL"] and PROXY["cap_add"] == ["CHOWN"]  # CHOWN: --socket-owner
    assert "no-new-privileges:true" in PROXY["security_opt"]
    assert not PROXY.get("privileged") and PROXY["pids_limit"] and PROXY["mem_limit"]


def test_the_proxy_hands_its_socket_to_the_sandboxs_user():
    assert PROXY["command"] == ["--socket-owner", SANDBOX["user"]]
    assert '"--listen", "/run/ir/docker.sock"' in PROXY_DOCKERFILE
    assert SANDBOX["environment"]["DOCKER_HOST"] == "unix:///run/ir/docker.sock"


def test_the_proxy_image_pins_uv_locks_versions():
    import tomllib

    locked = {
        p["name"]: p["version"] for p in tomllib.loads((REPO / "uv.lock").read_text())["package"]
    }
    pins = dict(re.findall(r"([a-z][a-z0-9-]*)==([0-9][^\s\\]*)", PROXY_DOCKERFILE))
    assert {"pydantic", "pydantic-core", "pyyaml"} <= set(pins)
    assert pins == {name: locked[name] for name in pins}


def test_the_proxy_image_build_context_is_only_the_source_it_needs():
    # Context is the repo root: without this, `.env`, `.venv` and state/ would be sent to the
    # builder. Default-deny, then exactly the packages the Dockerfile copies.
    lines = [x for x in PROXY_DOCKERIGNORE.splitlines() if x and not x.startswith("#")]
    assert lines[0] == "*"
    allowed = sorted(x for x in lines if x.startswith("!"))
    assert allowed == ["!src/contracts/", "!src/executor/", "!src/obs/", "!src/security/"]
    copied = sorted(re.findall(r"^COPY (src/\w+) ", PROXY_DOCKERFILE, re.M))
    assert [f"!{c}/" for c in copied] == allowed


def test_the_image_has_every_binary_the_validator_allows():
    # The validator's binaries (CommandValidator._binaries) must exist in the sandbox, or an
    # allowed diagnostic fails there. docker-cli, curl and procps (free, uptime) are installed;
    # cat, df and timeout come with alpine's busybox.
    allowed = set(CommandValidator()._binaries)
    assert allowed == {"docker", "curl", "cat", "df", "free", "uptime"}
    installed = re.search(r"apk add --no-cache (.+)", DOCKERFILE).group(1).split()
    assert {"docker-cli", "curl", "procps"} <= set(installed)
    assert DOCKERFILE.startswith("#") and re.search(r"^FROM alpine:\d+\.\d+$", DOCKERFILE, re.M)


# -- the isolation mode is on the Agent Card, and the harness records it --------------------------


def _app(runner):
    from executor import IdempotencyStore, Remediator
    from executor.server import create_app
    from test_executor_server import URL, fake_verify

    remediator = Remediator(runner, b"k" * 32, IdempotencyStore())
    return create_app(runner, remediator, fake_verify, URL, "diagnose policy text")


@pytest.mark.parametrize(
    ("kw", "mode"),
    [
        (
            {"sandbox": "ir-sandbox", "diagnose_docker_host": "unix:///tmp/ir-proxy/docker.sock"},
            "sandbox",
        ),
        ({"diagnose_docker_host": "unix:///tmp/ir-proxy/docker.sock"}, "proxy"),
        ({}, "none"),
    ],
)
def test_the_harness_reads_the_isolation_mode_from_the_real_executors_card(kw, mode):
    from starlette.testclient import TestClient

    from evals.harness import executor_isolation
    from test_executor_server import GOOD

    runner = CommandRunner(CommandValidator(), env={}, **kw)
    assert runner.isolation == mode
    with TestClient(_app(runner), base_url="http://testserver") as http:
        assert executor_isolation("http://testserver", GOOD, http=http) == mode
        # Without the token the card is refused (auth middleware): the harness says unknown,
        # it doesn't guess.
        assert executor_isolation("http://testserver", "wrong-token", http=http) == "unknown"


def test_an_unreachable_executor_is_unknown():
    from evals.harness import executor_isolation

    assert executor_isolation("http://127.0.0.1:9", "t") == "unknown"


def test_main_records_the_isolation_and_warns_when_not_sandboxed(tmp_path, monkeypatch, capsys):
    # The harness writes the mode into every episode's config, and says so loudly when it isn't
    # the sandbox: an eval number must say whether its diagnostics ran sandboxed.
    import evals.harness as h
    from contracts import EpisodeRecord
    from test_harness import FakeOps, FixingAgent

    ops = FakeOps()
    monkeypatch.setattr(h, "build_agent", lambda name, **_: FixingAgent(ops))
    monkeypatch.setattr(h, "ScriptFaultOps", lambda **_: ops)
    monkeypatch.setattr(h, "_health_url", lambda: "http://127.0.0.1:8088/health")
    for mode, warned in (("proxy", True), ("sandbox", False)):
        monkeypatch.setattr(h, "executor_isolation", lambda url, token, http=None, m=mode: m)
        out = tmp_path / mode
        h.main(["--agent", "diagnoser-scripted", "--faults", "db-stopped-01", "--out", str(out)])
        (episodes,) = out.glob("*/*/episodes.jsonl")
        rec = EpisodeRecord.model_validate_json(episodes.read_text().splitlines()[0])
        assert rec.config["diagnostics_isolation"] == mode
        assert ("WARNING" in capsys.readouterr().err) is warned


# -- the startup check (runner.check_sandbox; executor/__main__.py refuses to start on failure) ----


class Scripted(CommandRunner):
    """The real runner with run_argv answering one scripted outcome."""

    def __init__(self, outcome: RunOutcome, **kw):
        super().__init__(CommandValidator(), **kw)
        self.outcome, self.calls = outcome, []

    async def run_argv(self, argv, timeout_s, *, ctx=None, rule_id=None, env=None):
        self.calls.append(list(argv))
        return self.outcome


def _completed(code=0, out="", err=""):
    return RunOutcome(
        "completed",
        CommandResult(exit_code=code, stdout=out, stderr=err, truncated=False, duration_ms=1),
    )


def test_the_startup_check_asks_the_daemon_from_inside_the_sandbox():
    runner = Scripted(_completed(out="29.1.0\n"), sandbox="ir-sandbox")
    ok, detail = asyncio.run(runner.check_sandbox())
    assert ok and detail == "docker 29.1.0 via the proxy"
    # The same path every sandboxed diagnostic takes: docker exec into the sandbox, whose docker
    # CLI only has the proxy's socket.
    (argv,) = runner.calls
    assert argv == runner.sandbox_argv(["docker", "version", "--format", "{{.Server.Version}}"], 15)


@pytest.mark.parametrize(
    "outcome",
    [
        _completed(1, err="Cannot connect to the Docker daemon at unix:///run/ir/docker.sock"),
        _completed(0, out="   \n"),  # exit 0 with no version: not proof of a daemon
        RunOutcome("failed", __import__("contracts").FailureInfo(reason="timeout")),
    ],
    ids=["cannot-connect", "empty", "timeout"],
)
def test_the_startup_check_fails_when_the_daemon_isnt_reachable(outcome):
    ok, detail = asyncio.run(Scripted(outcome, sandbox="ir-sandbox").check_sandbox())
    assert not ok and detail


def test_without_a_sandbox_the_check_is_not_ok():
    ok, _ = asyncio.run(Scripted(_completed(out="29.1.0")).check_sandbox())
    assert not ok


@pytest.mark.parametrize("check_ok", [False, True])
def test_the_executor_refuses_to_start_when_the_sandbox_check_fails(
    check_ok, tmp_path, monkeypatch
):
    import uvicorn

    import executor.__main__ as entry
    from config import get_settings

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APPROVAL_SIGNING_KEY", "ab" * 32)
    monkeypatch.setenv("EXECUTOR_DEV_TOKEN", "t" * 32)
    monkeypatch.setenv("DIAGNOSE_SANDBOX", "ir-sandbox")
    monkeypatch.setenv("EXECUTOR_STATE_PATH", str(tmp_path / "state.sqlite3"))
    monkeypatch.setattr("sys.argv", ["executor"])
    get_settings.cache_clear()
    monkeypatch.setattr(
        CommandRunner,
        "check_sandbox",
        lambda self, timeout_s=15: asyncio.sleep(0, (check_ok, "docker 29 via the proxy")),
    )
    started = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: started.append(app))
    try:
        if check_ok:
            entry.main()
            assert len(started) == 1
        else:
            with pytest.raises(SystemExit) as exc:
                entry.main()
            assert exc.value.code == 2 and started == []
    finally:
        get_settings.cache_clear()
