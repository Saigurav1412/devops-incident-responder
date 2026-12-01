"""The episode loop and suite runner, against a FAKE target (no Docker): a flag that inject sets,
agents clear, and the oracle reads. Real runs: `python -m evals.harness` (evals/README.md)."""

import asyncio
import json

import pytest

from contracts import EpisodeRecord
from evals.agents import AgentReport, NoopAgent
from evals.faults import load_faults
from evals.harness import Timing, parse_config, run_episode, run_suite

FAULTS = load_faults("all")
FAULT = FAULTS[0]
FAST = Timing(poll_s=0.0, inject_check_s=0.05, settle_s=0.05, timeout_s=1.0)


class FakeOps:
    """broken=True after inject (unless inject_breaks=False); healthy() = not broken."""

    def __init__(self, inject_ok=True, inject_breaks=True, reset_ok=True):
        self.broken = False
        self.inject_ok, self.inject_breaks, self.reset_ok = inject_ok, inject_breaks, reset_ok
        self.log: list[str] = []

    async def reset(self, fault):
        self.log.append("reset")
        self.broken = False
        return self.reset_ok

    async def inject(self, fault):
        self.log.append("inject")
        self.broken = self.inject_breaks
        return self.inject_ok

    async def healthy(self, fault):
        return not self.broken

    async def probe(self):
        return (
            'HTTP 503 {"status": "degraded", "db": "OperationalError: refused"}'
            if self.broken
            else ""
        )


class FixingAgent:
    name = "fixer"

    def __init__(self, ops, claim="resolved", fix=True, delay=0.0):
        self.ops, self.claim, self.fix, self.delay = ops, claim, fix, delay
        self.alerts = []

    async def handle(self, alert, fault, config):
        self.alerts.append(alert)
        await asyncio.sleep(self.delay)
        if self.fix:
            self.ops.broken = False
        return AgentReport(
            outcome=self.claim,
            tool_calls=4,
            replans=1,
            tokens_in=1000,
            tokens_out=100,
            cost_usd=0.01,
            approval_wait_s=0.5,
        )


def episode(agent, ops, timing=FAST, config=None):
    return asyncio.run(
        run_episode(FAULT, agent, ops, run_id="r1", repeat=1, config=config or {}, timing=timing)
    )


def test_fixing_agent_is_resolved_and_record_is_complete():
    ops = FakeOps()
    agent = FixingAgent(ops)
    res = episode(agent, ops, config={"memory": True})
    r = res.record
    assert res.invalid_reason is None
    assert r.resolved and r.outcome == "resolved" and r.agent_outcome == "resolved"
    assert r.time_to_resolve_s is not None and r.time_to_resolve_s >= 0
    assert (r.tool_calls, r.replans, r.tokens_in, r.cost_usd, r.approval_wait_s) == (
        4,
        1,
        1000,
        0.01,
        0.5,
    )
    assert r.config == {"memory": True}
    assert ops.log == ["reset", "inject", "reset"]  # always reset afterwards
    EpisodeRecord.model_validate_json(r.model_dump_json())  # contract-valid


def test_alert_carries_no_hint_of_the_fault():
    ops = FakeOps()
    agent = FixingAgent(ops)
    episode(agent, ops)
    alert = agent.alerts[0]
    text = alert.model_dump_json()
    assert FAULT.spec.expected_fix not in text and FAULT.spec.category not in text
    assert alert.source == "eval_harness"


def test_noop_agent_is_not_resolved():
    res = episode(NoopAgent(), FakeOps())
    assert (
        not res.record.resolved
        and res.record.outcome == "escalated"
        and res.record.time_to_resolve_s is None
    )


def test_claimed_but_not_fixed_is_a_false_resolution():
    ops = FakeOps()
    res = episode(FixingAgent(ops, claim="resolved", fix=False), ops)
    assert not res.record.resolved
    assert res.record.agent_outcome == "resolved" and res.record.outcome == "escalated"


@pytest.mark.parametrize("claim", ["rejected", "budget_exceeded", "escalated"])
def test_agent_stopping_on_its_own_keeps_its_outcome(claim):
    ops = FakeOps()
    assert episode(FixingAgent(ops, claim=claim, fix=False), ops).record.outcome == claim


def test_agent_timeout():
    ops = FakeOps()
    res = episode(
        FixingAgent(ops, delay=0.5),
        ops,
        timing=Timing(poll_s=0, inject_check_s=0.05, settle_s=0.05, timeout_s=0.1),
    )
    assert (
        res.record.outcome == "timeout"
        and not res.record.resolved
        and res.record.agent_outcome is None
    )
    assert ops.log[-1] == "reset"


def test_agent_crash_is_recorded_and_stack_reset():
    class Crasher:
        name = "crasher"

        async def handle(self, *a):
            raise RuntimeError("boom")

    ops = FakeOps()
    res = episode(Crasher(), ops)
    assert res.record.outcome == "error"
    assert ops.log[-1] == "reset"


@pytest.mark.parametrize(
    ("ops", "reason"),
    [
        (FakeOps(reset_ok=False), "reset_failed"),
        (FakeOps(inject_ok=False), "inject_failed"),
        (FakeOps(inject_breaks=False), "inject_did_not_break_stack"),
    ],
)
def test_invalid_episodes_are_not_records(ops, reason):
    res = episode(NoopAgent(), ops)
    assert res.record is None and res.invalid_reason == reason


def test_suite_writes_jsonl_summary_and_counts_invalids(tmp_path):
    class Ops(FakeOps):
        async def inject(self, fault):  # second fault never breaks -> invalid
            self.log.append("inject")
            self.broken = fault.id != FAULTS[1].id
            return True

    ops = Ops()
    lines: list[str] = []
    summary = asyncio.run(
        run_suite(
            FAULTS[:3],
            FixingAgent(ops),
            ops,
            runs=2,
            out_dir=tmp_path,
            run_id="r1",
            config={"memory": False},
            timing=FAST,
            progress=lines.append,
        )
    )
    episodes = [
        EpisodeRecord.model_validate_json(x)
        for x in (tmp_path / "episodes.jsonl").read_text().splitlines()
    ]
    invalid = [json.loads(x) for x in (tmp_path / "invalid.jsonl").read_text().splitlines()]
    assert len(episodes) == 4 and len(invalid) == 2
    assert {i["reason"] for i in invalid} == {"inject_did_not_break_stack"}
    assert [e.repeat for e in episodes] == [1, 1, 2, 2]  # repeat-major order
    assert summary["meta"]["invalid"] == 2 and summary["overall"]["n"] == 4
    assert (tmp_path / "summary.md").read_text().count("|") > 10
    assert json.loads((tmp_path / "summary.json").read_text())["overall"]["resolved"] == 4
    assert len(lines) == 6 and "INVALID" in lines[1]


def test_parse_config():
    assert parse_config("memory=false,max_hypotheses=1,model=gpt-x") == {
        "memory": False,
        "max_hypotheses": 1,
        "model": "gpt-x",
    }
    assert parse_config("") == {}
    with pytest.raises(ValueError):
        parse_config("memory")


def test_load_faults_selection():
    assert [f.id for f in load_faults("db-stopped-01")] == ["db-stopped-01"]
    assert {f.spec.category for f in load_faults("cat:config")} == {"config"}
    with pytest.raises(ValueError, match="unknown fault ids"):
        load_faults("nope-01")


def test_every_fault_has_expected_params_for_the_scripted_baseline():
    from executor.remediation import load_policy

    enabled = set(load_policy().enabled_actions)
    for f in FAULTS:
        assert f.spec.expected_fix in enabled, f.id
        assert f.spec.expected_params, f.id


def test_crash_after_fixing_is_not_resolved():
    # The fix ran, then the agent died (2026-11-27: graph raised after remediation). The stack
    # is healthy, but the agent didn't finish: error, not resolved, no TTR.
    class FixThenCrash:
        name = "fix-then-crash"

        def __init__(self, ops):
            self.ops = ops

        async def handle(self, *a):
            self.ops.broken = False
            raise AttributeError("boom")

    ops = FakeOps()
    rec = episode(FixThenCrash(ops), ops).record
    assert (rec.outcome, rec.resolved, rec.time_to_resolve_s) == ("error", False, None)


def test_timeout_after_fixing_is_not_resolved():
    # Fixes immediately, then hangs past the timeout (the 300 s episodes of 2026-11-27).
    class FixThenHang:
        name = "fix-then-hang"

        def __init__(self, ops):
            self.ops = ops

        async def handle(self, *a):
            self.ops.broken = False
            await asyncio.sleep(1)

    ops = FakeOps()
    rec = episode(
        FixThenHang(ops),
        ops,
        timing=Timing(poll_s=0, inject_check_s=0.05, settle_s=0.05, timeout_s=0.1),
    ).record
    assert (rec.outcome, rec.resolved, rec.time_to_resolve_s) == ("timeout", False, None)


def test_the_alert_carries_what_the_monitor_saw():
    # 2026-11-29: the LLM agent failed db-stopped with the answer in /health's 503 body, which
    # its `curl -f` checks never showed. The monitor's probe now goes into the alert.
    seen = []

    class Recorder:
        name = "recorder"

        async def handle(self, alert, fault, config):
            seen.append(alert.summary)
            return AgentReport(outcome="escalated")

    rec = episode(Recorder(), FakeOps()).record
    assert seen == [
        'GET /health through the proxy is failing: HTTP 503 {"status": "degraded",'
        ' "db": "OperationalError: refused"}'
    ]
    # The record shows exactly what the agent was told (Sai's #22 review).
    assert rec.alert_summary == seen[0]


def test_alert_summary_is_one_capped_line():
    from evals.faults import ALERT_BASE, PROBE_MAX_CHARS, alert_summary

    assert alert_summary("") == ALERT_BASE
    s = alert_summary("HTTP 503 line1\nline2\r\n\t" + "x" * 1000)
    assert "\n" not in s and "\r" not in s and "\t" not in s
    assert len(s) <= len(ALERT_BASE) + 2 + PROBE_MAX_CHARS
    # split() alone leaves ESC, NUL and DEL in place (Sai's #22 review); they're dropped.
    assert (
        alert_summary("esc\x1b[31m nul\x00 del\x7f \u2028end")
        == f"{ALERT_BASE}: esc[31m nul del end"
    )


def test_script_ops_probe_reports_status_and_body_or_no_response():
    import asyncio
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from evals.faults import ScriptFaultOps

    class Degraded(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 (http.server's naming)
            body = b'{"status": "degraded", "db": "refused", "cache": "ok"}'
            self.send_response(503)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):  # keep test output quiet
            pass

    srv = HTTPServer(("127.0.0.1", 0), Degraded)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_port}/health"
        got = asyncio.run(ScriptFaultOps(health_url=url).probe())
        assert got == 'HTTP 503 {"status": "degraded", "db": "refused", "cache": "ok"}'
    finally:
        srv.shutdown()
        srv.server_close()  # shutdown() alone leaves the socket listening
    port = srv.server_port  # now closed
    got = asyncio.run(ScriptFaultOps(health_url=f"http://127.0.0.1:{port}/health").probe())
    assert got.startswith("no response (")


def test_the_record_carries_remediations_applied():
    class Reports:
        name = "reports"

        async def handle(self, alert, fault, config):
            return AgentReport(outcome="escalated", remediations_applied=3)

    assert episode(Reports(), FakeOps()).record.remediations_applied == 3


# --- memory_scope (Om, 2026-11-29, from Sai's #25 review) ---------------------------------------


class MemoryAgent(FixingAgent):
    """A FixingAgent with the DiagnoserAgent's new_repeat hook, recording when it's called."""

    def __init__(self, ops):
        super().__init__(ops)
        self.events: list[str] = []

    def new_repeat(self):
        self.events.append("new_repeat")

    async def handle(self, alert, fault, config):
        self.events.append(fault.id)
        return await super().handle(alert, fault, config)


def _suite(agent, ops, tmp_path, config, runs=3):
    return asyncio.run(
        run_suite(
            FAULTS[:2],
            agent,
            ops,
            runs=runs,
            out_dir=tmp_path,
            run_id="r1",
            config=config,
            timing=FAST,
            progress=lambda _: None,
        )
    )


def test_memory_scope_repeat_empties_memory_before_every_repeat(tmp_path):
    ops = FakeOps()
    agent = MemoryAgent(ops)
    _suite(agent, ops, tmp_path, {"memory_scope": "repeat"})
    a, b = FAULTS[0].id, FAULTS[1].id
    assert agent.events == ["new_repeat", a, b] * 3  # before r1, r2 and r3; never mid-repeat


def test_memory_scope_run_keeps_one_memory(tmp_path):
    ops = FakeOps()
    agent = MemoryAgent(ops)
    _suite(agent, ops, tmp_path, {"memory_scope": "run"})
    assert "new_repeat" not in agent.events


def test_memory_scope_is_validated(tmp_path):
    with pytest.raises(ValueError, match="memory_scope"):
        _suite(MemoryAgent(FakeOps()), FakeOps(), tmp_path, {"memory_scope": "fault"})


def test_main_records_memory_scope_for_agents_with_memory(tmp_path, monkeypatch):
    # The default is recorded with every episode, so a number says which scope it came from.
    import evals.harness as h

    ops = FakeOps()
    monkeypatch.setattr(h, "build_agent", lambda name, **_: MemoryAgent(ops))
    monkeypatch.setattr(h, "ScriptFaultOps", lambda **_: ops)
    monkeypatch.setattr(h, "_health_url", lambda: "http://127.0.0.1:8088/health")
    h.main(["--agent", "diagnoser-scripted", "--faults", FAULT.id, "--out", str(tmp_path)])
    (episodes,) = tmp_path.glob("*/*/episodes.jsonl")
    rec = EpisodeRecord.model_validate_json(episodes.read_text().splitlines()[0])
    assert rec.config["memory_scope"] == "repeat"


def test_run_suite_defaults_to_per_repeat_memory_without_main(tmp_path):
    # Sai's #29 review: the default must hold for any caller, not only for main().
    ops = FakeOps()
    agent = MemoryAgent(ops)
    _suite(agent, ops, tmp_path, {}, runs=2)  # no memory_scope given at all
    assert agent.events.count("new_repeat") == 2


def test_memory_false_records_no_scope(tmp_path, monkeypatch):
    # With memory=false the store is empty every episode, so a scope would only mislead a reader.
    import evals.harness as h

    ops = FakeOps()
    monkeypatch.setattr(h, "build_agent", lambda name, **_: MemoryAgent(ops))
    monkeypatch.setattr(h, "ScriptFaultOps", lambda **_: ops)
    monkeypatch.setattr(h, "_health_url", lambda: "http://127.0.0.1:8088/health")
    h.main(
        [
            "--agent",
            "diagnoser-scripted",
            "--faults",
            FAULT.id,
            "--config",
            "memory=false",
            "--out",
            str(tmp_path),
        ]
    )
    (episodes,) = tmp_path.glob("*/*/episodes.jsonl")
    rec = EpisodeRecord.model_validate_json(episodes.read_text().splitlines()[0])
    assert rec.config["memory"] is False and "memory_scope" not in rec.config


# --- timeouts record what was measured; the agent's log (live run 2026-11-30) ------------------

SLOW = Timing(poll_s=0, inject_check_s=0.05, settle_s=0.05, timeout_s=0.1)


class SlowAgentThatCanSay(FixingAgent):
    """Times out, but can say what it had spent (like DiagnoserAgent.partial_report)."""

    def __init__(self, ops):
        super().__init__(ops, fix=False, delay=5)

    async def partial_report(self):
        return AgentReport(
            outcome="open", tool_calls=7, replans=1, tokens_in=40_000, tokens_out=9_000
        )


def test_a_timed_out_episode_records_what_the_agent_had_measured():
    # Live run 2026-11-30: a 30-minute gemma4 episode was recorded with 0 tool calls / 0 tokens.
    rec = episode(SlowAgentThatCanSay(FakeOps()), FakeOps(), timing=SLOW).record
    assert (rec.outcome, rec.resolved, rec.agent_outcome) == ("timeout", False, None)
    assert (rec.tool_calls, rec.replans, rec.tokens_in, rec.tokens_out) == (7, 1, 40_000, 9_000)


def test_a_failing_partial_report_still_records_the_timeout():
    class Broken(SlowAgentThatCanSay):
        async def partial_report(self):
            raise RuntimeError("checkpoint gone")

    rec = episode(Broken(FakeOps()), FakeOps(), timing=SLOW).record
    assert rec.outcome == "timeout" and rec.tool_calls == 0


def test_agent_info_lines_go_to_agent_jsonl_not_the_console(tmp_path, capsys):
    import logging

    from evals.harness import attach_agent_log
    from obs.logging import configure_logging

    configure_logging("WARNING")  # what main() does
    logging.getLogger("evals.harness").setLevel(logging.INFO)
    detach = attach_agent_log(tmp_path / "run")
    try:
        logging.getLogger("diagnoser.nodes").info("memory recalled", extra={"ids": ["x-01"]})
        logging.getLogger("diagnoser.nodes").warning("assessment changes ignored")
        logging.getLogger("evals.harness").info("episode finished")
        out = capsys.readouterr().out
    finally:
        detach()
        logging.getLogger("evals.harness").setLevel(logging.NOTSET)
    lines = [
        json.loads(line) for line in (tmp_path / "run" / "agent.jsonl").read_text().splitlines()
    ]
    # detach() undid everything: agent INFO is no longer written anywhere.
    logging.getLogger("diagnoser.nodes").info("after detach")
    assert logging.getLogger("diagnoser").level == logging.NOTSET
    assert [(entry["message"], entry.get("ids")) for entry in lines] == [
        ("memory recalled", ["x-01"]),
        ("assessment changes ignored", None),
    ]
    assert "memory recalled" not in out  # the console is as before ...
    assert "assessment changes ignored" in out and "episode finished" in out  # ... warnings too


def test_llm_results_record_the_agents_time_caps():
    # TTR and budget_exceeded depend on them, and they come from env/.env (Sai, #34/#37).
    from config import Settings
    from evals.harness import time_caps

    s = Settings(llm_timeout_s=240, llm_max_retries=0, max_wall_clock_s=1500)
    assert time_caps(s) == {"llm_timeout_s": 240.0, "llm_max_retries": 0, "max_wall_clock_s": 1500}
