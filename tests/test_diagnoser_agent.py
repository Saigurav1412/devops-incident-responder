"""The harness's DiagnoserAgent, end to end in one process, through BOTH real stacks.

Real: Sai's diagnoser service (intake auth, LangGraph graph, Slack signature check, approval
handler that mints the token), Sai's A2AExecutorClient over the a2a-sdk, and our executor server
(guard middleware, CommandValidator allowlist, Remediator gates, approval token verify).
Fake: only process execution (`run_argv`) and the network hop to Slack.

So these tests prove the harness can drive a whole incident the way production would, and that
the harness's approver goes through the same checks as a human click. No Docker, no LLM.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest
from pydantic import SecretStr

from approval.handler import parse_click
from approval.messages import approval_message
from approval.slack_signature import verify_slack_request
from config import Settings
from contracts import CommandResult, ProposedAction
from diagnoser.a2a_client import A2AExecutorClient
from evals.diagnoser_agent import (
    HARNESS_APPROVER,
    DiagnoserAgent,
    FaultScriptedReasoner,
    approve_button_values,
    harness_settings,
    signed_click,
)
from evals.faults import load_faults
from evals.harness import build_agent
from executor import CommandRunner, IdempotencyStore, Remediator
from executor.runner import RunOutcome
from executor.server import create_app
from memory.store import InMemoryIncidentMemory
from security import CommandValidator
from test_executor_server import GOOD, URL, fake_verify

from test_remediation import RecordingRunner, target  # noqa: F401 (pytest fixture)

KEY_HEX = "cd" * 32
FAULTS = {f.id: f for f in load_faults("all")}


class FakeProcessRunner(CommandRunner):
    """The real CommandRunner (so diagnose() still runs the allowlist), with process execution
    replaced. `health` scripts check_health's curl: True = exit 0, False = exit 22."""

    def __init__(self, health=(True,)):
        super().__init__(CommandValidator())
        self.health = list(health)
        self.argvs: list[list[str]] = []

    async def run_argv(self, argv, timeout_s, *, ctx=None, rule_id=None, env=None):
        self.argvs.append(list(argv))
        code = 0
        if argv[0] == "curl":
            ok = self.health.pop(0) if len(self.health) > 1 else self.health[0]
            code = 0 if ok else 22
        return RunOutcome(
            "completed",
            CommandResult(exit_code=code, stdout="ok\n", stderr="", truncated=False, duration_ms=1),
        )


def base_settings(**over) -> Settings:
    # health_settle_s=0: one health curl per check (PR #16's grace period off), so the scripted
    # `health=(False, True)` means "first fix refuted, second approved", and no test sleeps.
    # Before #16 is merged the key is simply ignored (Settings ignores unknown fields).
    fields = {
        "approval_signing_key": SecretStr(KEY_HEX),
        "max_wall_clock_s": 600,
        "health_settle_s": 0,
        **over,
    }
    return Settings.model_validate(fields)


class Rig:
    """One executor server + one DiagnoserAgent wired to it, all in-process."""

    def __init__(self, target_dir, *, health=(True,), executor_key: bytes | None = None):
        self.runner = FakeProcessRunner(health)
        self.remediation_runner = RecordingRunner()
        validator = CommandValidator()
        remediator = Remediator(
            self.remediation_runner,
            executor_key or bytes.fromhex(KEY_HEX),
            IdempotencyStore(),
            target_dir=target_dir,
        )
        app = create_app(self.runner, remediator, fake_verify, URL, validator.summary())
        http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url=URL,
            headers={"Authorization": f"Bearer {GOOD}"},
        )
        self.memory = InMemoryIncidentMemory()
        self.agent = DiagnoserAgent(
            name="diagnoser-scripted",
            settings=harness_settings(base_settings()),
            executor=A2AExecutorClient(URL, http_client=http),
            reasoner_factory=FaultScriptedReasoner,
            memory=self.memory,
            poll_s=0.01,
        )

    def handle(self, fault_id: str, config=None):
        from datetime import UTC, datetime

        from contracts import Alert

        alert = Alert(
            alert_id=f"test-{fault_id}",
            source="eval_harness",
            service="proxy",
            summary="GET /health through the proxy is failing",
            fired_at=datetime.now(UTC),
        )
        return asyncio.run(self.agent.handle(alert, FAULTS[fault_id], config or {}))


# --- whole incidents ---------------------------------------------------------------------------


def test_incident_resolves_through_both_real_stacks(target):  # noqa: F811
    rig = Rig(target)
    report = rig.handle("db-stopped-01")
    assert report.outcome == "resolved"
    assert report.replans == 0 and report.blocked_actions == 0
    assert report.tool_calls == 3  # docker ps -a, the remediation, the health curl
    assert report.approval_wait_s >= 0.0
    # The fix really went through the executor's remediation path, with the approved params.
    assert rig.remediation_runner.calls[-1][-2:] == ["restart", "db"]
    assert rig.runner.argvs[0] == ["docker", "ps", "-a"]
    assert rig.runner.argvs[-1][0] == "curl"


@pytest.mark.parametrize("fault_id", sorted(FAULTS))
def test_every_fault_expected_fix_is_accepted_by_the_executor(target, fault_id):  # noqa: F811
    # Each fault's expected fix must survive the real param validation + token check.
    report = Rig(target).handle(fault_id)
    assert report.outcome == "resolved", fault_id
    assert report.blocked_actions == 0


def test_failed_health_check_replans_and_asks_again(target):  # noqa: F811
    # First curl after the fix fails (service still starting), second passes: the graph refutes,
    # replans, proposes again, and the harness approves the NEW proposal.
    rig = Rig(target, health=(False, True))
    report = rig.handle("db-stopped-01")
    assert report.outcome == "resolved"
    assert report.replans == 1
    assert len(rig.remediation_runner.calls) == 2  # two approved fixes, two runs


def test_executor_refusing_the_token_escalates_and_saves_nothing(target):  # noqa: F811
    # Diagnoser and executor hold different keys: the executor refuses the approved fix
    # (approval_invalid). Sai's PR #7 rule: escalate, no health check, no memory record.
    rig = Rig(target, executor_key=bytes.fromhex("ef" * 32))
    report = rig.handle("db-stopped-01")
    assert report.outcome == "escalated"
    assert report.blocked_actions == 1
    assert rig.remediation_runner.calls == []
    assert not any(a[0] == "curl" for a in rig.runner.argvs)


def test_memory_is_shared_across_episodes_unless_ablated(target):  # noqa: F811
    rig = Rig(target)
    rig.handle("db-stopped-01")
    rig.handle("db-stopped-01", {"memory": False})
    rig.handle("db-stopped-01")
    # Two records: the ablated episode wrote to a throwaway store, not the shared one.
    assert len(rig.memory) == 2


# --- the pieces --------------------------------------------------------------------------------


def test_signed_click_passes_slack_verification_and_parsing():
    secret = "s" * 40
    value = {"incident_id": "inc-1", "action_id": "act-1"}
    body, headers = signed_click(secret, value, user_id=HARNESS_APPROVER, now=1_700_000_000)
    verify_slack_request(secret, headers, body, now=1_700_000_000)  # raises if wrong
    click = parse_click(body)
    assert (click.decision, click.incident_id, click.action_id, click.user_id) == (
        "approve",
        "inc-1",
        "act-1",
        HARNESS_APPROVER,
    )


def test_approve_button_value_is_found_in_the_real_message():
    proposed = ProposedAction(
        action_id="act-9", action="restart_service", params={"service": "db"}, rationale="r"
    )
    values = approve_button_values(approval_message("inc-9", proposed))
    assert values == [{"incident_id": "inc-9", "action_id": "act-9"}]


def test_harness_settings_fresh_secrets_and_approver():
    base = base_settings(approver_allowlist="U123")
    a, b = harness_settings(base), harness_settings(base)
    assert a.approver_ids == {"U123", HARNESS_APPROVER}
    assert a.incident_api_token.get_secret_value() != b.incident_api_token.get_secret_value()
    assert a.slack_signing_secret.get_secret_value() != b.slack_signing_secret.get_secret_value()
    assert a.approval_key_bytes() == base.approval_key_bytes()  # NOT replaced: executor shares it


def test_harness_settings_refuses_a_missing_key():
    with pytest.raises(ValueError):
        harness_settings(Settings.model_validate({"approval_signing_key": None}))


def test_build_agent_needs_the_executor_dev_token(monkeypatch):
    monkeypatch.delenv("EXECUTOR_DEV_TOKEN", raising=False)
    with pytest.raises(ValueError, match="EXECUTOR_DEV_TOKEN"):
        build_agent("diagnoser-scripted")


def test_an_ignored_click_fails_fast_instead_of_timing_out(target):  # noqa: F811
    # The harness's approver is NOT on the allowlist: the handler ignores its click, and the
    # agent must say so quickly rather than poll until the episode timeout.
    from evals.diagnoser_agent import ApprovalClickIgnoredError

    rig = Rig(target)
    rig.agent.settings = Settings.model_validate(
        {**rig.agent.settings.model_dump(), "approver_allowlist": "USOMEONEELSE"}
    )
    rig.agent.click_ignored_after_s = 0.05
    with pytest.raises(ApprovalClickIgnoredError):
        rig.handle("db-stopped-01")
    assert rig.remediation_runner.calls == []  # nothing ran without a valid approval


def test_max_hypotheses_ablation_reaches_the_graph(target):  # noqa: F811
    seen = []

    class Wide(FaultScriptedReasoner):
        async def plan(self, state):
            r = await super().plan(state)
            return type(r)(r.value * 3, r.tokens)  # offer 3 hypotheses

        async def assess(self, state):
            seen.append(len(state["hypotheses"]))
            return await super().assess(state)

    rig = Rig(target)
    rig.agent.reasoner_factory = Wide
    rig.handle("db-stopped-01", {"max_hypotheses": 1})
    rig.handle("db-stopped-01", {"max_hypotheses": 3})
    assert seen == [1, 3]  # the graph kept 1, then 3


def test_bad_max_hypotheses_is_refused(target):  # noqa: F811
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Rig(target).handle("db-stopped-01", {"max_hypotheses": 0})


class ExplodingMemory(InMemoryIncidentMemory):
    """Raises in save(): the graph's last node, i.e. AFTER the approval click and the fix."""

    def save(self, record):
        raise AttributeError("boom")


def test_a_graph_crash_after_approval_fails_fast(target):  # noqa: F811
    # 2026-11-27: the resume after the click raised, the service logged only the type, and the
    # harness waited out the 300 s timeout. Now it's an immediate GraphRunError.
    from evals.diagnoser_agent import GraphRunError

    rig = Rig(target)
    rig.agent.memory = ExplodingMemory()
    with pytest.raises(GraphRunError, match="after approving"):
        rig.handle("db-stopped-01")
    assert rig.remediation_runner.calls  # the fix did run before the crash


def test_a_graph_crash_at_intake_fails_fast(target):  # noqa: F811
    from evals.diagnoser_agent import GraphRunError

    class ExplodingPlan(FaultScriptedReasoner):
        async def plan(self, state):
            raise AttributeError("boom")

    rig = Rig(target)
    rig.agent.reasoner_factory = ExplodingPlan
    with pytest.raises(GraphRunError, match="after intake"):
        rig.handle("db-stopped-01")


def test_approval_wait_excludes_the_agents_work_after_the_click(target):  # noqa: F811
    # Sai's probe (#15 review): a 1.5 s remediation was reported as 1.52 s "waiting for a human",
    # because the wait was measured after the click's POST, which returns only after the resume.
    rig = Rig(target)
    rig.remediation_runner.delay = 0.5
    report = rig.handle("db-stopped-01")
    assert report.outcome == "resolved"
    assert report.approval_wait_s < 0.2


def test_every_replan_round_runs_its_diagnostic(target):  # noqa: F811
    # Health curls are `diagnose` observations too; they must not use up the scripted
    # reasoner's one-diagnostic-per-round. Round 1 fails its health check, round 2 passes.
    rig = Rig(target, health=(False, True))
    rig.handle("db-stopped-01")
    assert sum(1 for a in rig.runner.argvs if a == ["docker", "ps", "-a"]) == 2


# --- the LLM agent (`--agent diagnoser`): Sai's LLMReasoner, scripted FakeChatModel -------------

LLM_SCRIPT = [
    '{"hypotheses": [{"statement": "postgres crashed", "evidence_needed": ["db logs"]}]}',
    '{"command": ["docker", "logs", "--tail", "100", "ir-target-db-1"], "reason": "db logs"}',
    '{"assessments": [{"id": "h1", "status": "confirmed", "confidence": 0.9, "reason": "FATAL"}]}',
    '{"action": "restart_service", "params": [{"name": "service", "value": "db"}],'
    ' "rationale": "postgres exited", "rollback": null}',
]


def llm_rig(target, script=LLM_SCRIPT, **agent_kw):  # noqa: F811 (the fixture, passed on)
    from diagnoser.fakes import FakeChatModel
    from diagnoser.reasoner import LLMReasoner

    rig = Rig(target)
    chat = FakeChatModel(list(script), input_tokens=100, output_tokens=20)
    s = rig.agent.settings
    reasoner = LLMReasoner(
        chat,
        rig.agent.executor,  # the policy text comes from the REAL executor's Agent Card
        max_hypotheses=s.max_hypotheses,
        max_iterations=s.max_iterations,
        max_tool_calls=s.max_tool_calls,
        max_replans=s.max_replans,
    )
    rig.agent.reasoner_factory = lambda _fault: reasoner
    for k, v in agent_kw.items():
        setattr(rig.agent, k, v)
    return rig, chat


def test_llm_episode_runs_through_both_real_stacks(target):  # noqa: F811
    rig, chat = llm_rig(target, price_in_per_mtok=0.75, price_out_per_mtok=4.5)
    report = rig.handle("db-stopped-01")
    assert report.outcome == "resolved"
    assert rig.remediation_runner.calls[-1][-2:] == ["restart", "db"]
    assert [c["schema_name"] for c in chat.calls] == [
        "PlanAnswer",
        "CommandAnswer",
        "AssessAnswer",
        "ProposeAnswer",
    ]
    # Budget 0.4's split reaches the episode, and cost = measured tokens x the stated price.
    assert (report.tokens_in, report.tokens_out) == (400, 80)
    assert report.cost_usd == round((400 * 0.75 + 80 * 4.5) / 1e6, 6)


def test_the_llm_agent_never_sees_the_fault(target):  # noqa: F811
    # The harness hands the fault to the reasoner FACTORY; the LLM factory must drop it. Nothing
    # fault-specific (its id, its expected fix's wording) may reach any prompt.
    rig, chat = llm_rig(target)
    rig.handle("db-stopped-01")
    fault = FAULTS["db-stopped-01"]
    text = "\n".join(m.content for c in chat.calls for m in c["messages"])
    assert fault.id not in text
    assert "fixed by" not in text  # FaultScriptedReasoner's wording, as a canary
    # ...while the executor's real policy text (from its Agent Card) does reach the prompt.
    assert "restart_service" in text and "docker logs" in text


def test_token_split_falls_back_to_the_total():
    from evals.diagnoser_agent import _token_split

    assert _token_split({"tokens": 480, "tokens_in": 400, "tokens_out": 80}) == (400, 80)
    assert _token_split({"tokens": 30}) == (30, 0)  # scripted reasoners: total only
    assert _token_split({"tokens": 0, "tokens_in": 0, "tokens_out": 0}) == (0, 0)


def test_build_agent_diagnoser_needs_a_model_and_names_the_run_after_it(monkeypatch):
    import config

    monkeypatch.setenv("EXECUTOR_DEV_TOKEN", "d" * 40)
    monkeypatch.setenv("APPROVAL_SIGNING_KEY", KEY_HEX)
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:11434/v1")
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.setattr(
        config.Settings, "model_config", {**config.Settings.model_config, "env_file": None}
    )
    config.get_settings.cache_clear()
    try:
        with pytest.raises(ValueError, match="LLM_MODEL"):
            build_agent("diagnoser")
        monkeypatch.setenv("LLM_MODEL", "gemma4-16k")
        config.get_settings.cache_clear()
        agent = build_agent("diagnoser", price_in=1.0, price_out=2.0)
        assert agent.name == "diagnoser-gemma4-16k"
        assert (agent.price_in_per_mtok, agent.price_out_per_mtok) == (1.0, 2.0)
        assert agent.reasoner_factory(FAULTS["db-stopped-01"]).__class__.__name__ == "LLMReasoner"
    finally:
        config.get_settings.cache_clear()


def test_slug_makes_model_names_safe_for_run_ids():
    from evals.harness import _slug

    assert _slug("gpt-5.4-mini") == "gpt-5.4-mini"
    assert _slug("gemma4:e4b") == "gemma4-e4b"
    assert _slug("../../etc") == "etc"  # no path separators or leading dots survive
    assert _slug("") == "unnamed"


def test_remediations_applied_counts_every_fix_that_ran(target):  # noqa: F811
    # One right fix -> 1. A refuted fix + a second one -> 2 (the harness approves both).
    assert Rig(target).handle("db-stopped-01").remediations_applied == 1
    assert Rig(target, health=(False, True)).handle("db-stopped-01").remediations_applied == 2
    # A fix the executor refused didn't run.
    refused = Rig(target, executor_key=bytes.fromhex("ef" * 32)).handle("db-stopped-01")
    assert refused.remediations_applied == 0


@pytest.mark.parametrize(("scope", "stored_at_end"), [("repeat", 1), ("run", 2)])
def test_memory_scope_through_the_real_pipeline(target, tmp_path, scope, stored_at_end):  # noqa: F811
    # Two repeats of one fault. The diagnoser saves each verified fix to memory. With
    # memory_scope=repeat, r2 starts empty, so it can't recall its own r1 incident (Om's choice
    # on Sai's #25 review); with memory_scope=run it can, and the store holds both.
    from evals.harness import Timing, run_suite
    from test_harness import FakeOps

    rig = Rig(target)
    asyncio.run(
        run_suite(
            [FAULTS["db-stopped-01"]],
            rig.agent,
            FakeOps(),
            runs=2,
            out_dir=tmp_path,
            run_id="r",
            config={"memory_scope": scope},
            timing=Timing(poll_s=0.0, inject_check_s=0.0, settle_s=0.0, timeout_s=60),
            progress=lambda _: None,
        )
    )
    assert len(rig.agent.memory) == stored_at_end


def test_new_repeat_keeps_the_kind_of_store(target):  # noqa: F811
    # Sai's #29 review: new_repeat (and memory=false) must make a store of the agent's own kind,
    # not silently swap in an InMemoryIncidentMemory (e.g. Firestore later, or an instrumented
    # store in a test).
    class CountingMemory(InMemoryIncidentMemory):
        made = 0

        def __init__(self):
            super().__init__()
            CountingMemory.made += 1

    rig = Rig(target)
    rig.agent.memory_factory = CountingMemory
    rig.agent.new_repeat()
    assert isinstance(rig.agent.memory, CountingMemory) and CountingMemory.made == 1


def test_a_timed_out_llm_episode_records_what_the_graph_had_spent(target, tmp_path):  # noqa: F811
    # Live run 2026-11-30 (gemma4-16k): proxy-bad-upstream-01 ran 7 diagnostics in 30 minutes,
    # was timed out by the harness, and its record said 0 tool calls and 0 tokens. Here the
    # reasoner plans and runs one diagnostic (with token counts), then hangs in assess like a
    # slow LLM; the harness times out and must record what the checkpoint holds.
    from diagnoser.ports import Reasoned
    from evals.diagnoser_agent import FaultScriptedReasoner
    from evals.harness import Timing, run_episode
    from test_harness import FakeOps

    class SlowLLM(FaultScriptedReasoner):
        async def plan(self, state):
            answer = await super().plan(state)
            return Reasoned(answer.value, 300, tokens_in=250, tokens_out=50)

        async def next_command(self, state):
            answer = await super().next_command(state)
            return Reasoned(answer.value, 200, tokens_in=150, tokens_out=50)

        async def assess(self, state):
            await asyncio.sleep(60)  # the LLM call the harness gives up on

    rig = Rig(target)
    rig.agent.reasoner_factory = SlowLLM
    result = asyncio.run(
        run_episode(
            FAULTS["db-stopped-01"],
            rig.agent,
            FakeOps(),
            run_id="r",
            repeat=1,
            config={},
            timing=Timing(poll_s=0.0, inject_check_s=0.0, settle_s=0.0, timeout_s=1.0),
        )
    )
    rec = result.record
    assert (rec.outcome, rec.agent_outcome, rec.resolved) == ("timeout", None, False)
    assert rec.tool_calls == 1  # the docker ps -a that ran before the hang
    assert (rec.tokens_in, rec.tokens_out) == (400, 100)  # plan + next_command, not zeros
    assert rig.agent._inflight is None  # read once, not left behind for the next episode


def test_a_timeout_during_an_approval_wait_records_the_wait(target, monkeypatch):  # noqa: F811
    # Om's #33 note: if the episode timed out while the harness was waiting on an approval, the
    # wait in progress was dropped (partial_report used only finished waits). Here no one ever
    # clicks (the harness finds no button, like a human who doesn't answer), so the whole time
    # after the proposal is an approval wait, and the timeout record must say so.
    import time

    import evals.diagnoser_agent as da
    from evals.harness import Timing, run_episode
    from test_harness import FakeOps

    monkeypatch.setattr(da, "approve_button_values", lambda message: [])
    rig = Rig(target)
    started = time.monotonic()
    result = asyncio.run(
        run_episode(
            FAULTS["db-stopped-01"],
            rig.agent,
            FakeOps(),
            run_id="r",
            repeat=1,
            config={},
            timing=Timing(poll_s=0.0, inject_check_s=0.0, settle_s=0.0, timeout_s=1.5),
        )
    )
    elapsed = time.monotonic() - started
    rec = result.record
    assert rec.outcome == "timeout" and rec.tool_calls >= 1  # it diagnosed, then proposed
    # The scripted reasoner reaches the proposal within a fraction of the 1.5 s; the rest is
    # the wait. Bounded by the episode itself, so it can't count time that wasn't spent.
    assert 0.5 < rec.approval_wait_s <= elapsed, (rec.approval_wait_s, elapsed)
    assert rig.agent._waiting_since is None  # cleared, not carried into the next episode
