"""diagnoser/fix_check.py: a fix the executor would refuse never reaches the human.

Om's memory=false run B (2026-12-01, `20261201-072810`): `restart_service` without `service` was
approved, then refused by the executor (`remediate.params`, "Field required"). These tests pin the
check to the executor's REAL policy text (Remediator.summary() over remediation.yaml), and show
the reasoner repairs such a proposal before it is returned.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from diagnoser.fakes import FakeChatModel, StaticPolicy
from diagnoser.fix_check import catalog_from_summary, proposal_problem
from diagnoser.ports import ReasonerError
from diagnoser.reasoner import LLMReasoner
from executor.remediation import IdempotencyStore, Remediator, load_policy

REPO = Path(__file__).resolve().parents[1]


def _summary() -> str:
    rem = Remediator(None, b"k" * 32, IdempotencyStore(), target_dir=REPO / "target")  # type: ignore[arg-type]
    return rem.summary()


SUMMARY = _summary()
POLICY = load_policy()


def test_the_parser_reads_every_enabled_action_of_the_real_policy():
    # If Om's summary format changes, this fails instead of the check silently passing all.
    catalog, _ = catalog_from_summary(SUMMARY)
    enabled = set(POLICY.enabled_actions)
    assert set(catalog) == enabled
    if "restart_service" in enabled:
        assert catalog["restart_service"] == {"service": frozenset(POLICY.services)}
    if "restore_config" in enabled:
        assert set(catalog["restore_config"]) == {"service", "file"}
        assert catalog["restore_config"]["service"] == frozenset(POLICY.config_files)
    if "scale_memory_limit" in enabled:
        assert set(catalog["scale_memory_limit"]) == {"service", "mb"}


@pytest.mark.parametrize(
    ("action", "params", "why"),
    [
        ("restart_service", {}, "needs the params service"),  # run 20261201-072810
        ("restart_service", {"name": "api"}, "needs the params service"),
        ("restart_service", {"service": "api", "force": "yes"}, "doesn't take force"),
        ("restart_service", {"service": "ir-target-api-1"}, "service must be one of"),
        ("prune_path", {"path": "/"}, "isn't available"),
        ("reboot_host", {}, "isn't available"),
    ],
    ids=["no-params", "wrong-name", "extra", "container-name", "disabled", "unknown"],
)
def test_proposals_the_executor_would_refuse_are_caught(action, params, why):
    problem = proposal_problem(action, params, SUMMARY)
    assert problem is not None and why in problem, problem


def test_runnable_proposals_pass():
    svc = POLICY.services[0]
    assert proposal_problem("restart_service", {"service": svc}, SUMMARY) is None
    for svc, rule in POLICY.config_files.items():
        params = {"service": svc, "file": rule.file}
        assert proposal_problem("restore_config", params, SUMMARY) is None
    for svc, r in POLICY.memory_limits.items():
        params = {"service": svc, "mb": str(r.min_mb)}
        assert proposal_problem("scale_memory_limit", params, SUMMARY) is None
        bad = {"service": svc, "mb": "lots"}
        assert "whole number" in proposal_problem("scale_memory_limit", bad, SUMMARY)


def test_a_summary_it_cant_read_lets_everything_through():
    # Fail open: the executor still enforces; this check only saves a human click.
    assert proposal_problem("restart_service", {}, "REMEDIATE-POLICY") is None


PLAN_FREE = '{"action": "restart_service", "params": [], "rationale": "db is down"}'
GOOD = '{"action": "restart_service", "params": [{"name": "service", "value": "db"}], "rationale": "db is down"}'


def _reasoner(script):
    chat = FakeChatModel(script)
    r = LLMReasoner(
        chat,
        StaticPolicy(remediate=SUMMARY),
        max_hypotheses=3,
        nonce=lambda: "n0nce0123456789a",
        max_iterations=12,
        max_tool_calls=30,
        max_replans=3,
    )
    return r, chat


def _state():
    from datetime import UTC, datetime

    from contracts import Alert
    from diagnoser.graph import new_incident_state

    t0 = datetime(2026, 12, 1, 7, 0, tzinfo=UTC)
    alert = Alert(alert_id="a1", source="manual", service="db", summary="db down", fired_at=t0)
    return new_incident_state(alert, t0, "inc-1")


def test_a_proposal_missing_its_param_gets_a_repair_turn():
    r, chat = _reasoner([PLAN_FREE, GOOD])
    answer = asyncio.run(r.propose(_state()))
    assert answer.value.params == {"service": "db"}
    repair = chat.calls[1]["messages"][-1].content
    assert "rejected" in repair and "needs the params service" in repair


def test_a_proposal_still_wrong_after_repair_escalates_without_asking_a_human():
    r, chat = _reasoner([PLAN_FREE, PLAN_FREE])
    with pytest.raises(ReasonerError):
        asyncio.run(r.propose(_state()))
    assert len(chat.calls) == 2
