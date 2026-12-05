"""ScriptFaultOps keeps the output of a failed fault script (no Docker, no network, no LLM).

WHY: on 2026-12-03 reset/inject failed right after the GCP VM resumed and nothing showed why,
because the scripts' output went to /dev/null (Sai, #91). These tests pin what is kept now.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import replace
from pathlib import Path

import httpx

from evals.faults import (
    SCRIPT_TAIL_CHARS,
    SCRIPT_TAIL_LINES,
    Fault,
    ScriptFaultOps,
    load_faults,
    output_tail,
)


def _fault_with_scripts(tmp_path: Path, reset: str, inject: str = "exit 0", oracle: str = "exit 0"):
    """A copy of a real fault whose scripts are the given shell bodies, in tmp_path."""
    real = load_faults("db-stopped-01")[0]
    for name, body in (
        (real.spec.reset, reset),
        (real.spec.inject, inject),
        (real.spec.oracle, oracle),
    ):
        script = tmp_path / name
        script.write_text(f"#!/bin/sh\n{body}\n")
        script.chmod(0o755)
    return replace(real, dir=tmp_path)


def test_a_passing_script_returns_true_and_records_nothing(tmp_path: Path) -> None:
    ops = ScriptFaultOps()
    fault = _fault_with_scripts(tmp_path, reset="echo fine; exit 0")
    assert asyncio.run(ops.reset(fault)) is True
    assert ops.last_failure is None


def test_a_failing_reset_keeps_exit_code_and_output_and_logs_a_warning(tmp_path, caplog) -> None:
    ops = ScriptFaultOps()
    fault = _fault_with_scripts(
        tmp_path, reset="echo starting; echo 'Cannot connect to the Docker daemon' >&2; exit 3"
    )
    with caplog.at_level(logging.INFO, logger="evals.faults"):
        assert asyncio.run(ops.reset(fault)) is False
    failure = ops.last_failure
    assert failure is not None
    assert failure["step"] == "reset" and failure["fault_id"] == fault.id
    assert failure["exit_code"] == 3 and failure["timed_out"] is False
    # stdout and stderr both kept, in order
    assert failure["output_tail"] == "starting\nCannot connect to the Docker daemon"
    (record,) = [r for r in caplog.records if r.getMessage() == "fault script failed"]
    assert record.levelno == logging.WARNING
    assert record.output_tail == failure["output_tail"]


def test_a_failing_oracle_is_only_info(tmp_path, caplog) -> None:
    # The oracle failing is how an injected fault is confirmed, so it isn't a warning.
    ops = ScriptFaultOps()
    fault = _fault_with_scripts(tmp_path, reset="exit 0", oracle="echo 503; exit 1")
    with caplog.at_level(logging.INFO, logger="evals.faults"):
        assert asyncio.run(ops.healthy(fault)) is False
    (record,) = [r for r in caplog.records if r.getMessage() == "fault script failed"]
    assert record.levelno == logging.INFO and record.step == "oracle"


def test_a_timeout_is_recorded_with_what_was_printed(tmp_path: Path) -> None:
    ops = ScriptFaultOps(script_timeout_s=1)
    fault = _fault_with_scripts(tmp_path, reset="echo waiting for docker; sleep 30")
    assert asyncio.run(ops.reset(fault)) is False
    failure = ops.last_failure
    assert failure is not None
    assert failure["timed_out"] is True and failure["exit_code"] is None
    assert failure["output_tail"] == "waiting for docker"


def test_a_background_child_holding_stdout_does_not_hold_up_the_script(tmp_path: Path) -> None:
    # A pipe would wait for the child; the temp file lets the script be done when it exits.
    ops = ScriptFaultOps(script_timeout_s=20)
    fault = _fault_with_scripts(tmp_path, reset="sleep 10 & exit 0")
    started = time.monotonic()
    assert asyncio.run(ops.reset(fault)) is True
    assert time.monotonic() - started < 5


def test_output_tail_keeps_the_last_lines_printable_and_capped() -> None:
    raw = "".join(f"line {i}\n" for i in range(100)).encode()
    tail = output_tail(raw).split("\n")
    assert len(tail) == SCRIPT_TAIL_LINES and tail[-1] == "line 99"
    # control characters (an ANSI escape, a NUL) are dropped; bad UTF-8 doesn't raise
    assert output_tail(b"\x1b[31mred\x1b[0m\x00 done\xff") == "[31mred[0m done�"
    assert len(output_tail(b"x" * 10_000)) == SCRIPT_TAIL_CHARS


def test_drive_prints_the_failed_script_and_its_output(tmp_path: Path, capsys) -> None:
    # smoke_deployed (what setup.sh smoke/attack runs on the VM) prints rather than logs.
    from evals.smoke_deployed import drive

    ops = ScriptFaultOps()
    fault: Fault = _fault_with_scripts(
        tmp_path, reset="exit 0", inject="echo 'Error: No such container: db' >&2; exit 1"
    )

    async def go():
        async with httpx.AsyncClient() as http:  # never used: drive stops before the alert
            return await drive(
                fault,
                diagnoser_url="https://x.invalid",
                token="t" * 32,
                ops=ops,
                http=http,
                timeout_s=5,
            )

    out = asyncio.run(go())
    assert out.setup_failed
    printed = capsys.readouterr()
    text = printed.out + printed.err
    assert "reset or inject failed" in text
    assert "inject" in text and "exit 1" in text
    assert "Error: No such container: db" in text


def test_a_passing_script_clears_an_earlier_failure(tmp_path: Path) -> None:
    # Sai's #94 review: a failing oracle from an earlier fault must not linger.
    ops = ScriptFaultOps()
    fault = _fault_with_scripts(tmp_path, reset="exit 0", oracle="exit 1")
    assert asyncio.run(ops.healthy(fault)) is False
    assert ops.last_failure is not None
    assert asyncio.run(ops.reset(fault)) is True
    assert ops.last_failure is None
