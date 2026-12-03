"""A diagnostic that already ran since the last fix is not run again (diagnoser/repeats.py).

Why: gpt-5.4-mini ran `docker ps -a` 9 times in a row in a live run (2026-12-01, `20261201-073134`,
proxy-bad-upstream-01) and ran out of iterations; the prompt's "don't repeat" was ignored. These
tests prove the rule holds in code: the LLM reasoner gives the model a repair turn, and the graph
node refuses the repeat whatever reasoner picked it.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from contracts import Alert, DiagnoseRequest, RemediateRequest
from diagnoser.fakes import FakeChatModel, FakeExecutorClient, ScriptedReasoner, StaticPolicy
from diagnoser.graph import new_incident_state
from diagnoser.reasoner import LLMReasoner
from diagnoser.repeats import REPEAT_PROBLEM, is_repeat
from test_diagnoser_graph import hyp, logs_executor, make_deps, start

PS = ["docker", "ps", "-a"]
LOGS = ["docker", "logs", "--tail", "100", "ir-target-api-1"]


def _observations(*requests):
    """Observations as the fake executor records them, in order."""
    executor = FakeExecutorClient()

    async def run():
        out = []
        for r in requests:
            call = executor.diagnose if isinstance(r, DiagnoseRequest) else executor.remediate
            out.append(await call(r))
        return out

    return asyncio.run(run())


def _diag(argv):
    return DiagnoseRequest(incident_id="inc-1", command=argv)


def _fix():
    return RemediateRequest(
        incident_id="inc-1",
        action_id="act-1",
        action="restart_service",
        params={"service": "db"},
        approval_token="t",
        idempotency_key="act-1",
    )


# --- is_repeat ------------------------------------------------------------------------------


def test_the_same_argv_since_the_last_fix_is_a_repeat():
    assert is_repeat(PS, _observations(_diag(PS), _diag(LOGS)))


def test_a_different_argv_is_not_a_repeat():
    # One argument differs (--tail 50 vs 100): a different command.
    assert not is_repeat(
        ["docker", "logs", "--tail", "50", "ir-target-api-1"], _observations(_diag(LOGS))
    )


def test_a_fix_in_between_means_looking_again_is_allowed():
    # A remediation changes the system: what was seen before it is stale.
    assert not is_repeat(PS, _observations(_diag(PS), _fix()))
    assert is_repeat(PS, _observations(_diag(PS), _fix(), _diag(PS)))


def test_a_rejected_command_counts_too():
    # The fake executor rejects argv it wasn't told about; sending it again changes nothing.
    odd = ["docker", "cat", "runtime/api.env"]
    obs = _observations(_diag(odd))
    assert obs[0].state == "rejected"
    assert is_repeat(odd, obs)


# --- the LLM reasoner: a repair turn --------------------------------------------------------


def _reasoner(script):
    chat = FakeChatModel(script)
    r = LLMReasoner(
        chat,
        StaticPolicy(),
        max_hypotheses=3,
        nonce=lambda: "n0nce0123456789a",
        max_iterations=12,
        max_tool_calls=30,
        max_replans=3,
    )
    return r, chat


def _state_after(*requests):
    t0 = datetime(2026, 12, 1, 7, 0, tzinfo=UTC)
    alert = Alert(alert_id="a1", source="manual", service="proxy", summary="502", fired_at=t0)
    state = new_incident_state(alert, t0, "inc-1")
    state["observations"] = _observations(*requests)
    return state


def _cmd(argv):
    return '{"command": ' + (str(argv).replace("'", '"') if argv else "null") + ', "reason": "x"}'


def test_a_repeated_command_gets_a_repair_turn_and_the_model_picks_another():
    r, chat = _reasoner([_cmd(PS), _cmd(LOGS)])
    answer = asyncio.run(r.next_command(_state_after(_diag(PS))))
    assert answer.value == LOGS
    repair = chat.calls[1]["messages"][-1].content
    assert "rejected" in repair and REPEAT_PROBLEM in repair
    # The model's own argv isn't echoed back in the repair message.
    assert "docker" not in repair.split("rejected", 1)[1]


def test_a_model_that_repeats_twice_gets_nothing_to_run():
    r, chat = _reasoner([_cmd(PS), _cmd(PS)])
    answer = asyncio.run(r.next_command(_state_after(_diag(PS))))
    assert answer.value is None
    assert len(chat.calls) == 2


def test_after_a_fix_the_same_command_is_accepted_first_time():
    r, chat = _reasoner([_cmd(PS)])
    answer = asyncio.run(r.next_command(_state_after(_diag(PS), _fix())))
    assert answer.value == PS
    assert len(chat.calls) == 1


# --- the graph node: refused whatever the reasoner --------------------------------------------


def test_the_graph_never_sends_a_repeat_to_the_executor(caplog):
    # A reasoner that insists on the same command, never deciding: only the first one runs, and
    # the incident still ends on a cap, not in a tool-call loop.
    executor = logs_executor()
    reasoner = ScriptedReasoner(
        plans=[[hyp("maybe")]], commands=[LOGS], assessments=[[hyp("maybe")]]
    )
    with caplog.at_level(logging.INFO, logger="diagnoser.nodes"):
        _, done = start(make_deps(reasoner, executor=executor, max_iterations=6))
    assert done["outcome"] == "budget_exceeded"
    assert [d.command for d in executor.diagnostics] == [LOGS]
    assert sum(r.message == "repeated diagnostic skipped" for r in caplog.records) >= 1
