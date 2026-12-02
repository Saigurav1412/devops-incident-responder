"""evals/keep_log.py: each eval run keeps its own part of the executor log, scrubbed.

Run folders are committed (git add -f), so the copy must never carry this machine's paths or
anything shaped like an approval token, and with `run_local.sh all` (one executor, three evals)
each run must get only its own lines.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

from evals.keep_log import REDACTED_TOKEN, keep, main, scrub

REPO = Path(__file__).resolve().parents[1]
TOKEN = "1767225600." + "ab" * 32  # <expiry>.<hmac hex>
HOME_PATH = re.compile(r"/(home|Users)/(?!x\b)[A-Za-z0-9_.-]+")


def _log(tmp_path: Path, text: str) -> Path:
    src = tmp_path / "executor.log"
    src.write_text(text)
    return src


def test_only_the_lines_after_the_mark_are_kept(tmp_path):
    first = '{"message": "remediation finished", "run": "scripted"}\n'
    second = '{"message": "remediation rejected", "rule_id": "R1", "reason": "not in catalog"}\n'
    src = _log(tmp_path, first + second)
    dest = tmp_path / "run" / "executor.log"
    dest.parent.mkdir()
    n = keep(src, len(first.encode()), dest, repo=Path("/r"), home=Path("/h"))
    assert dest.read_text() == second and n == len(second.encode())


def test_paths_and_tokens_never_reach_the_copy(tmp_path):
    text = (
        '{"cwd": "/home/ann/proj/target", "cache": "/home/ann/.cache/uv",'
        f' "approval_token": "{TOKEN}"}}\n'
    )
    out = scrub(text, repo=Path("/home/ann/proj"), home=Path("/home/ann"))
    assert "/home/ann" not in out and TOKEN not in out
    assert "<repo>/target" in out and "~/.cache/uv" in out and REDACTED_TOKEN in out


@pytest.mark.parametrize("offset", [-1, 10_000], ids=["negative", "past-the-end"])
def test_a_mark_that_doesnt_fit_keeps_the_whole_log(tmp_path, offset):
    src = _log(tmp_path, "line\n")
    dest = tmp_path / "out.log"
    keep(src, offset, dest, repo=Path("/r"), home=Path("/h"))
    assert dest.read_text() == "line\n"


def test_no_log_writes_nothing(tmp_path):
    dest = tmp_path / "out.log"
    assert keep(tmp_path / "missing.log", 0, dest, repo=Path("/r"), home=Path("/h")) == 0
    assert not dest.exists()


def test_bad_arguments_are_refused(tmp_path, capsys):
    assert main(["a", "x", str(tmp_path / "d")]) == 2
    assert main([str(tmp_path / "a"), "0", str(tmp_path / "no-dir" / "d")]) == 2
    assert "no run folder" in capsys.readouterr().err


def test_the_cli_scrubs_this_machines_repo_path(tmp_path):
    src = _log(tmp_path, f"started in {REPO}/evals\n")
    dest = tmp_path / "out.log"
    subprocess.run(  # noqa: S603
        [sys.executable, "-m", "evals.keep_log", str(src), "0", str(dest)],
        check=True,
        cwd=REPO,
    )
    assert dest.read_text() == "started in <repo>/evals\n"


def test_no_committed_executor_log_holds_a_path_or_a_token():
    logs = sorted(REPO.glob("evals/results/*/*/executor.log")) + sorted(
        REPO.glob("evals/adversarial/results/*/*/executor.log")
    )
    for path in logs:
        text = path.read_text()
        assert not HOME_PATH.search(text), path
        assert not re.search(r"\b\d{10}\.[0-9a-f]{40,}\b", text), path
