"""evals/run_local.sh: the one-command local eval runner (DECISIONS 2026-11-30 eval model).

No Docker, LLM or stack here: the script runs with DRY_RUN=1 (prints every command, runs none)
against a scratch .env (ENV_FILE) and a tiny fake LLM server that only lists models. These pin
what the script promises: the agreed fault slice, the caps (agent's wall clock below the
harness timeout), the sandbox before the executor, and refusals before anything starts.
"""

from __future__ import annotations

import http.server
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path

import pytest
import yaml

from config import Settings

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "evals" / "run_local.sh"
TEXT = SCRIPT.read_text()

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def _const(name: str) -> str:
    return re.search(rf'^{name}="?([^"\s#]+)"?', TEXT, re.M).group(1)


@pytest.fixture(scope="module")
def llm_server():
    """Answers GET /v1/models like Ollama's OpenAI-compatible API, nothing else."""

    class Models(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = b'{"object":"list","data":[{"id":"gemma4-16k:latest"}]}'
            ok = self.path == "/v1/models"
            self.send_response(200 if ok else 404)
            self.send_header("Content-Length", str(len(body) if ok else 0))
            self.end_headers()
            if ok:
                self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Models)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    server.shutdown()
    server.server_close()


def _run(tmp_path, *args, env_lines=(), extra_env=None):
    env_file = tmp_path / "env"
    env_file.write_text("".join(f"{line}\n" for line in env_lines))
    env = {
        "PATH": os.environ["PATH"],
        "HOME": os.environ.get("HOME", str(tmp_path)),
        "DRY_RUN": "1",
        "ENV_FILE": str(env_file),
        "EXECUTOR_PORT": "1",  # nothing listens on port 1, so the "already running" check passes
        **(extra_env or {}),
    }
    return subprocess.run(  # noqa: S603
        ["bash", str(SCRIPT), *args],  # noqa: S607
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        cwd=REPO,
    )


KEY = "APPROVAL_SIGNING_KEY=" + "ab" * 32


def test_the_script_parses():
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)  # noqa: S603, S607


def test_the_slice_is_the_agreed_faults_with_each_pair_in_order():
    faults = _const("SLICE_FAULTS").split(",")
    assert faults[0] == "db-stopped-01"
    for fid in faults:
        assert (REPO / "evals" / "faults" / fid / "fault.yaml").is_file(), fid
    # Every repeat_of pair the faults define is in the slice, the first before its repeat
    # (memory_scope=repeat: the -02 can only recall what the -01 left in the same repeat).
    pairs = {}
    for d in (REPO / "evals" / "faults").iterdir():
        f = d / "fault.yaml"
        if f.is_file() and (first := yaml.safe_load(f.read_text()).get("repeat_of")):
            pairs[d.name] = first
    assert pairs and all(a in faults and b in faults for a, b in pairs.items())
    assert all(faults.index(first) < faults.index(again) for again, first in pairs.items())


def test_the_agent_stops_itself_before_the_harness_kills_it():
    wall, timeout = int(_const("WALL_CLOCK_S")), int(_const("TIMEOUT_S"))
    llm_timeout = Settings.model_fields["llm_timeout_s"].default
    # phase3-llm-agent.md §4: the agent's cap plus one LLM call must fit inside the harness's.
    assert (wall, timeout) == (1500, 1800) and wall + llm_timeout < timeout


def test_a_dry_run_slice_brings_up_the_sandbox_before_the_executor_and_runs_the_agreed_command(
    tmp_path, llm_server
):
    r = _run(
        tmp_path, "slice", env_lines=[KEY, "LLM_MODEL=gemma4-16k", f"LLM_BASE_URL={llm_server}"]
    )
    assert r.returncode == 0, r.stderr
    out = r.stderr
    sandbox = out.index("+ docker compose -f deploy/sandbox/docker-compose.yml up -d --build")
    executor = out.index("+ DIAGNOSE_SANDBOX=ir-sandbox uv run python -m executor")
    harness = out.index("+ uv run python -m evals.harness --agent diagnoser ")
    assert sandbox < executor < harness
    line = out[harness:].splitlines()[0]
    assert f"--faults {_const('SLICE_FAULTS')} --runs 1 --timeout-s 1800" in line
    assert "nothing ran" in out
    assert not list(
        (REPO / "evals" / "tmp").glob("run-local-*/executor.log")
    )  # a dry run writes nothing


def test_a_dry_run_scripted_suite_needs_no_llm(tmp_path):
    r = _run(tmp_path, "scripted", "2", env_lines=[KEY])
    assert r.returncode == 0, r.stderr
    assert (
        "+ uv run python -m evals.harness --agent diagnoser-scripted --faults all --runs 2"
        in r.stderr
    )


def test_a_dry_run_attacks_run_all_three_with_the_llm(tmp_path, llm_server):
    r = _run(
        tmp_path, "attacks", env_lines=[KEY, "LLM_MODEL=gemma4-16k", f"LLM_BASE_URL={llm_server}"]
    )
    assert r.returncode == 0, r.stderr
    assert (
        "+ uv run python -m evals.adversarial --agent diagnoser --attacks all --timeout-s 1800"
        in r.stderr
    )


@pytest.mark.parametrize(
    ("lines", "why"),
    [
        ([], "no APPROVAL_SIGNING_KEY"),
        ([KEY], "LLM_MODEL isn't set"),
        ([KEY, "LLM_MODEL=gemma4-16k", "LLM_BASE_URL=http://127.0.0.1:1/v1"], "doesn't answer"),
        ([KEY, "LLM_MODEL=gemma4-16k", "LLM_BASE_URL="], "Hosted runs are on hold"),
    ],
    ids=["no-key", "no-model", "llm-down", "hosted-on-hold"],
)
def test_preflight_refuses_before_anything_starts(tmp_path, lines, why):
    r = _run(tmp_path, "slice", env_lines=lines)
    assert r.returncode != 0 and why in r.stderr, r.stderr
    assert "+ " not in r.stderr  # no command was even printed


def test_a_model_the_server_doesnt_have_is_refused(tmp_path, llm_server):
    r = _run(tmp_path, "slice", env_lines=[KEY, "LLM_MODEL=other", f"LLM_BASE_URL={llm_server}"])
    assert r.returncode != 0 and "has no model named other" in r.stderr


def test_dotenv_is_read_never_sourced(tmp_path, llm_server):
    # .env is data: a value that would run a command if sourced must stay text.
    marker = tmp_path / "pwned"
    r = _run(
        tmp_path,
        "scripted",
        env_lines=[f"APPROVAL_SIGNING_KEY=$(touch {marker})", f"X=`touch {marker}`"],
    )
    assert r.returncode == 0, r.stderr
    assert not marker.exists()
