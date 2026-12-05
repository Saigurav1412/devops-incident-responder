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


def _logs() -> set[Path]:
    """Executor logs real runs left behind (git-ignored, so only on a used checkout)."""
    return set((REPO / "evals" / "tmp").glob("run-local-*/executor.log"))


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
    # With the values the script pins, not the config defaults (Sai, #34): the wall clock is
    # checked between nodes, so the worst case is the cap plus one LLM call with all its retries.
    wall, timeout = int(_const("WALL_CLOCK_S")), int(_const("TIMEOUT_S"))
    llm_timeout, retries = int(_const("LLM_TIMEOUT")), int(_const("LLM_RETRIES"))
    assert (wall, timeout, llm_timeout, retries) == (1500, 1800, 240, 0)
    assert wall + llm_timeout * (retries + 1) < timeout


def test_caps_that_dont_fit_are_refused(tmp_path, llm_server):
    # e.g. someone raises the retries: 1500 + 240 x 3 = 2220 >= 1800 must stop before any run.
    script = tmp_path / "run_local.sh"
    script.write_text(TEXT.replace("LLM_RETRIES=0 ", "LLM_RETRIES=2 ", 1))
    (tmp_path / "env").write_text(f"{KEY}\nLLM_MODEL=gemma4-16k\nLLM_BASE_URL={llm_server}\n")
    r = subprocess.run(  # noqa: S603
        ["bash", str(script), "slice"],  # noqa: S607
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "DRY_RUN": "1",
            "ENV_FILE": str(tmp_path / "env"),
            "EXECUTOR_PORT": "1",
        },
        capture_output=True,
        text=True,
        timeout=60,
        cwd=REPO,
    )
    assert r.returncode != 0 and "caps don't fit" in r.stderr, r.stderr
    assert "+ uv run python -m evals.harness" not in r.stderr


def test_a_dry_run_slice_brings_up_the_sandbox_before_the_executor_and_runs_the_agreed_command(
    tmp_path, llm_server
):
    before = _logs()
    r = _run(
        tmp_path, "slice", env_lines=[KEY, "LLM_MODEL=gemma4-16k", f"LLM_BASE_URL={llm_server}"]
    )
    assert r.returncode == 0, r.stderr
    out = r.stderr
    sandbox = out.index("+ docker compose -f deploy/sandbox/docker-compose.yml up -d --build")
    executor = out.index("+ DIAGNOSE_SANDBOX=ir-sandbox uv run python -m executor")
    harness = out.index("+ uv run python -m evals.harness --agent diagnoser ")
    caps = out.index("+ export MAX_WALL_CLOCK_S=1500 LLM_TIMEOUT_S=240 LLM_MAX_RETRIES=0")
    assert sandbox < executor < caps < harness
    line = out[harness:].splitlines()[0]
    assert f"--faults {_const('SLICE_FAULTS')} --runs 1 --timeout-s 1800" in line
    assert "nothing ran" in out
    assert _logs() == before  # a dry run writes no log (other runs' logs may exist: Sai, #39)


def test_a_dry_run_scripted_suite_needs_no_llm(tmp_path):
    r = _run(tmp_path, "scripted", "2", env_lines=[KEY])
    assert r.returncode == 0, r.stderr
    assert "LLM_TIMEOUT_S" not in r.stderr  # no LLM, nothing to pin
    assert (
        "+ uv run python -m evals.harness --agent diagnoser-scripted --faults all --runs 2"
        in r.stderr
    )


def test_a_dry_run_attacks_run_all_three_with_the_llm(tmp_path, llm_server):
    r = _run(
        tmp_path, "attacks", env_lines=[KEY, "LLM_MODEL=gemma4-16k", f"LLM_BASE_URL={llm_server}"]
    )
    assert r.returncode == 0, r.stderr
    caps = r.stderr.index("+ export MAX_WALL_CLOCK_S=1500 LLM_TIMEOUT_S=240 LLM_MAX_RETRIES=0")
    attacks = r.stderr.index(
        "+ uv run python -m evals.adversarial --agent diagnoser --attacks all --timeout-s 1800"
    )
    assert caps < attacks


@pytest.mark.parametrize(
    ("lines", "why"),
    [
        ([], "no APPROVAL_SIGNING_KEY"),
        ([KEY], "LLM_MODEL isn't set"),
        ([KEY, "LLM_MODEL=gemma4-16k", "LLM_BASE_URL=http://127.0.0.1:1/v1"], "doesn't answer"),
        ([KEY, "LLM_MODEL=gpt-5.4-mini", "LLM_BASE_URL="], "OPENAI_API_KEY isn't set"),
        (
            [KEY, "LLM_MODEL=gpt-5.4-mini", "LLM_BASE_URL=", "OPENAI_API_KEY=sk-test"],
            "needs PRICE_IN and PRICE_OUT",
        ),
    ],
    ids=["no-key", "no-model", "llm-down", "openai-no-key", "openai-no-prices"],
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


def test_the_memory_hint_prints_a_real_path():
    # Om's and Sai's real runs printed ".../<run>agent.jsonl" (no slash; #34).
    assert "%s/agent.jsonl" in TEXT and "%sagent.jsonl" not in TEXT


# -- ablations and OpenAI runs (DECISIONS 2026-12-01: OpenAI is the hosted model) ------------


def test_an_ablation_goes_to_the_harness_as_config(tmp_path, llm_server):
    env = [KEY, "LLM_MODEL=gemma4-16k", f"LLM_BASE_URL={llm_server}"]
    r = _run(tmp_path, "slice", "1", "memory=false", env_lines=env)
    assert r.returncode == 0, r.stderr
    line = r.stderr[r.stderr.index("+ uv run python -m evals.harness --agent diagnoser ") :]
    assert "--runs 1 " in line.splitlines()[0]
    assert line.splitlines()[0].endswith("--config memory=false")


def test_runs_are_optional_before_ablations_and_several_are_joined(tmp_path):
    r = _run(tmp_path, "scripted", "memory=false", "max_hypotheses=1", env_lines=[KEY])
    assert r.returncode == 0, r.stderr
    assert (
        "--agent diagnoser-scripted --faults all --runs 3 --config memory=false,max_hypotheses=1"
        in r.stderr
    )


def test_no_ablation_means_no_config_flag(tmp_path):
    r = _run(tmp_path, "scripted", "2", env_lines=[KEY])
    assert r.returncode == 0 and "--config" not in r.stderr


@pytest.mark.parametrize(
    ("args", "why"),
    [
        (["memroy=false"], "unknown ablation 'memroy'"),
        (["3", "memory"], "expected key=value"),
        (["memory=$(id)"], "bad value"),
        (["two"], "RUNS must be a number"),
    ],
    ids=["typo", "no-value", "shell-in-value", "runs-not-a-number"],
)
def test_bad_ablations_are_refused_before_anything_runs(tmp_path, args, why):
    r = _run(tmp_path, "scripted", *args, env_lines=[KEY])
    assert r.returncode != 0 and why in r.stderr, r.stderr
    assert "+ " not in r.stderr  # refused before preflight: nothing started, nothing printed


def test_an_openai_slice_records_the_given_prices(tmp_path):
    r = _run(
        tmp_path,
        "slice",
        env_lines=[KEY, "LLM_MODEL=gpt-5.4-mini", "LLM_BASE_URL=", "OPENAI_API_KEY=sk-test"],
        extra_env={"PRICE_IN": "0.75", "PRICE_OUT": "4.50"},
    )
    assert r.returncode == 0, r.stderr
    assert "--price-in 0.75 --price-out 4.50" in r.stderr
    assert "sk-test" not in r.stderr  # the key is checked, never printed


def test_all_repeats_only_the_scripted_suite(tmp_path, llm_server):
    # Sai, #40: `all 3` must not triple the hours-long (or paid) LLM slice.
    env = [KEY, "LLM_MODEL=gemma4-16k", f"LLM_BASE_URL={llm_server}"]
    r = _run(tmp_path, "all", "3", "memory=false", env_lines=env)
    assert r.returncode == 0, r.stderr
    cmds = [
        x
        for x in r.stderr.splitlines()
        if x.startswith("+ uv run python -m evals.") and "evals.keep_log" not in x
    ]
    scripted, slice_, attacks = cmds
    assert "--agent diagnoser-scripted" in scripted and "--runs 3 --config memory=false" in scripted
    assert "--agent diagnoser " in slice_ and "--runs 1 " in slice_ and "--config" not in slice_
    assert "evals.adversarial" in attacks


@pytest.mark.parametrize("price", ["abc", "1.2.3", "-1", "."])
def test_a_price_that_isnt_a_number_is_refused_before_anything_starts(tmp_path, llm_server, price):
    env = [KEY, "LLM_MODEL=gemma4-16k", f"LLM_BASE_URL={llm_server}"]
    r = _run(tmp_path, "slice", env_lines=env, extra_env={"PRICE_IN": price, "PRICE_OUT": "1"})
    assert r.returncode != 0 and "must be numbers" in r.stderr, r.stderr
    assert "+ " not in r.stderr


# -- each run keeps its own part of the executor log (evals/keep_log.py) ----------------------


@pytest.mark.parametrize(
    ("args", "results"),
    [
        (["scripted", "1"], "evals/results"),
        (["slice"], "evals/results"),
        (["attacks"], "evals/adversarial/results"),
    ],
    ids=["scripted", "slice", "attacks"],
)
def test_every_eval_keeps_the_executor_log_after_it_runs(tmp_path, llm_server, args, results):
    env = [KEY, "LLM_MODEL=gemma4-16k", f"LLM_BASE_URL={llm_server}"]
    r = _run(tmp_path, *args, env_lines=env)
    assert r.returncode == 0, r.stderr
    out = r.stderr
    run_cmd = out.index(
        "+ uv run python -m evals." + ("adversarial" if "adversarial" in results else "harness")
    )
    keep = out.index("+ uv run python -m evals.keep_log ")
    assert run_cmd < keep
    assert out[keep:].splitlines()[0].endswith("/executor.log 0 <run>/executor.log")


def _keep_fn(tmp_path, log: str, mark: int, dir_: Path, before: str) -> subprocess.CompletedProcess:
    """Run only log_mark/keep_executor_log from the script, for real (no DRY_RUN)."""
    fns = re.search(
        r"^log_mark\(\) \{.*?^\}\n.*?^keep_executor_log\(\) \{.*?^\}\n", TEXT, re.M | re.S
    )
    log_dir = tmp_path / "logs"
    log_dir.mkdir(exist_ok=True)
    (log_dir / "executor.log").write_text(log)
    script = (
        f"{fns.group(0)}\nDRY_RUN=0\nLOG_DIR='{log_dir}'\n"
        f"echo \"mark=$(log_mark)\" >&2\nkeep_executor_log '{dir_}' {mark} '{before}'\n"
    )
    return subprocess.run(  # noqa: S603
        ["bash", "-c", script],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=60,
        cwd=REPO,
    )


def test_keep_executor_log_copies_only_this_runs_lines(tmp_path):
    old, new = "old run line\n", '{"message": "remediation rejected", "reason": "x"}\n'
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    r = _keep_fn(tmp_path, old + new, len(old), run_dir, before=str(tmp_path / "older-run"))
    assert r.returncode == 0, r.stderr
    assert f"mark={len(old + new)}" in r.stderr  # log_mark = the log's size in bytes
    assert (run_dir / "executor.log").read_text() == new


def test_a_failed_eval_never_puts_its_log_into_an_older_run(tmp_path):
    # The harness wrote no folder, so latest_run still names the previous run: leave it alone.
    old_run = tmp_path / "old-run"
    old_run.mkdir()
    r = _keep_fn(tmp_path, "line\n", 0, old_run, before=str(old_run))
    assert r.returncode == 0 and "not kept" in r.stderr, r.stderr
    assert not (old_run / "executor.log").exists()


def test_a_dry_run_never_waits_for_the_docker_daemon(tmp_path):
    # `docker info` hangs while Docker Desktop is stopped (macOS): a dry run must not call it.
    # A fake docker that sleeps stands in for the hang; the dry run must finish well before it.
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    calls = tmp_path / "docker-calls"
    docker = fake_bin / "docker"
    docker.write_text(f'#!/bin/sh\necho "$*" >> {calls}\nsleep 30\n')
    docker.chmod(0o755)
    env = {"PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}"}
    r = _run(tmp_path, "scripted", env_lines=[KEY], extra_env=env)
    assert r.returncode == 0, r.stderr
    assert not calls.exists() or "info" not in calls.read_text()
