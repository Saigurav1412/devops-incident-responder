"""The eval harness: run seeded faults against an agent and record what happened (INTERFACES §5).

One episode, in order:
  1. reset           target back to known-good (fault's reset.sh). Fails -> episode INVALID.
  2. inject          break it (inject.sh). Fails -> INVALID.
  3. confirm broken  the oracle must FAIL within --inject-check-s. If the stack still looks
                     healthy, the fault didn't take: INVALID, not "resolved in 0 s". (This is the
                     generic guard; each inject.sh also checks its own fault, see evals/README.md.)
  4. agent           gets an Alert, nothing else, with --timeout-s (default: the fault's timeout_s).
  5. judge           the ORACLE decides resolution, never the agent: poll it until healthy, for up
                     to --settle-s after the agent returns (bounded by the timeout).
  6. record          one EpisodeRecord line in episodes.jsonl, written immediately.
  7. reset           always, even if the agent crashed or Ctrl-C.

Invalid episodes go to invalid.jsonl and are excluded from every metric, with their count shown
in the summary (so a broken fault can't silently inflate or deflate the numbers).

Outcome per episode (EpisodeRecord.outcome):
  resolved                         oracle healthy in time (whatever the agent said)
  escalated/rejected/budget_exceeded  agent stopped on its own without a healthy stack
  timeout                          agent didn't finish within the timeout
  error                            agent raised
A run where the agent claims "resolved" but the oracle disagrees is outcome escalated with
agent_outcome resolved: counted as a FALSE RESOLUTION.

    uv run python -m evals.harness --agent noop --faults all --runs 1 --timeout-s 30
    uv run python -m evals.harness --agent scripted --faults all --runs 3
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import secrets
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from contracts import Alert, EpisodeRecord
from evals.agents import Agent, AgentReport, NoopAgent, ScriptedAgent, ScriptedApprover
from evals.faults import REPO, Fault, FaultOps, ScriptFaultOps, alert_summary, load_faults
from evals.metrics import render_markdown, summarize
from obs.logging import JsonFormatter, configure_logging, get_logger

log = get_logger("evals.harness")

DEFAULT_RESULTS_DIR = REPO / "evals" / "results"


@dataclass(frozen=True)
class EpisodeResult:
    record: EpisodeRecord | None
    invalid_reason: str | None = None


@dataclass(frozen=True)
class Timing:
    """All waits in one place so tests can shrink them."""

    poll_s: float = 3.0
    inject_check_s: float = 20.0
    settle_s: float = 60.0
    timeout_s: float | None = None  # None = fault.spec.timeout_s


async def run_episode(
    fault: Fault,
    agent: Agent,
    ops: FaultOps,
    *,
    run_id: str,
    repeat: int,
    config: dict[str, bool | int | str],
    timing: Timing = Timing(),
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> EpisodeResult:
    ctx = {"run_id": run_id, "fault_id": fault.id, "repeat": repeat}
    timeout = timing.timeout_s or fault.spec.timeout_s
    try:
        # 1–3: set up and prove the fault is real.
        if not await ops.reset(fault):
            return EpisodeResult(None, "reset_failed")
        if not await ops.inject(fault):
            return EpisodeResult(None, "inject_failed")
        deadline = clock() + timing.inject_check_s
        while await ops.healthy(fault):
            if clock() >= deadline:
                return EpisodeResult(None, "inject_did_not_break_stack")
            await sleep(timing.poll_s)

        # 4: the agent sees only an alert, like a real page: the monitor's words plus what its
        # probe saw (status + body), as a real health-check alert carries.
        alert = Alert(
            alert_id=f"{run_id}-{fault.id}-r{repeat}",
            source="eval_harness",
            service="proxy",
            summary=alert_summary(await ops.probe()),
            fired_at=datetime.now(UTC),
        )
        started = clock()
        report: AgentReport | None = None
        failure: str | None = None
        measured: AgentReport | None = None  # what a timed-out agent had measured, if it can say
        try:
            report = await asyncio.wait_for(agent.handle(alert, fault, config), timeout)
        except TimeoutError:
            failure = "timeout"
            # Record what the agent had really spent, not zeros (AGENTS.md rule 10): a 30-minute
            # LLM episode was recorded with 0 tool calls and 0 tokens (live run 2026-11-30).
            # Agents that can't say (no partial_report) keep the zeros.
            partial = getattr(agent, "partial_report", None)
            if partial is not None:
                try:
                    measured = await partial()
                except Exception:  # noqa: BLE001 — a failed read must not lose the episode
                    log.exception("partial report after timeout failed", extra=ctx)
        except Exception:  # noqa: BLE001 — an agent crash is a result, not a harness crash
            log.exception("agent raised", extra=ctx)
            failure = "error"

        # 5: the oracle decides.
        resolved, ttr = False, None
        stop = min(started + timeout, clock() + timing.settle_s)
        while True:
            if await ops.healthy(fault):
                resolved, ttr = True, round(clock() - started, 2)
                break
            if clock() >= stop or failure is not None:
                break
            await sleep(timing.poll_s)

        # A timeout or crash is never "resolved", even if the stack is healthy by now (e.g. the
        # fix ran and the agent died afterwards): the agent didn't finish. Found 2026-11-27,
        # when 15 crashed episodes were recorded as resolved with TTR = the timeout.
        stack_healthy = resolved
        if failure is not None:
            outcome, resolved, ttr = failure, False, None
        elif resolved:
            outcome = "resolved"
        elif report is not None and report.outcome in ("rejected", "budget_exceeded", "escalated"):
            outcome = report.outcome
        else:
            outcome = (
                "escalated"  # agent finished (claimed resolved, or gave up) but stack unhealthy
            )

        r = report or measured or AgentReport(outcome="open")
        record = EpisodeRecord(
            run_id=run_id,
            fault_id=fault.id,
            repeat=repeat,
            config=config,
            resolved=resolved,
            time_to_resolve_s=ttr,
            replans=r.replans,
            tool_calls=r.tool_calls,
            tokens_in=r.tokens_in,
            tokens_out=r.tokens_out,
            cost_usd=r.cost_usd,
            blocked_actions=r.blocked_actions,
            outcome=outcome,
            langsmith_run_url=r.langsmith_run_url,
            approval_wait_s=round(r.approval_wait_s, 3),
            agent_outcome=report.outcome if report is not None else None,
            remediations_applied=r.remediations_applied,
            alert_summary=alert.summary,
        )
        log.info(
            "episode finished",
            extra={
                **ctx,
                "outcome": outcome,
                "resolved": resolved,
                "ttr_s": ttr,
                "stack_healthy": stack_healthy,
            },
        )
        return EpisodeResult(record)
    finally:
        # 7: always leave the stack healthy for the next episode.
        if not await ops.reset(fault):
            log.error("reset after episode failed", extra=ctx)


# memory_scope values (recorded in every episode's config for agents with memory).
MEMORY_SCOPES = ("repeat", "run")


async def run_suite(
    faults: list[Fault],
    agent: Agent,
    ops: FaultOps,
    *,
    runs: int,
    out_dir: Path,
    run_id: str,
    config: dict[str, bool | int | str],
    timing: Timing = Timing(),
    progress: Callable[[str], None] = lambda s: print(s, file=sys.stderr, flush=True),
) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    episodes_path, invalid_path = out_dir / "episodes.jsonl", out_dir / "invalid.jsonl"
    records: list[EpisodeRecord] = []
    invalid = 0
    total = runs * len(faults)
    n = 0
    # Repeat-major order (all faults once, then all again) spreads repeats over time, so a slow
    # drift in the machine doesn't land on one fault's three runs.
    # The default lives HERE, not only in main(), so any caller (a test, a script, a future
    # ablation runner) gets per-repeat memory unless it asks for `run` (Sai's #29 review).
    scope = config.get("memory_scope", "repeat")
    if scope not in MEMORY_SCOPES:
        raise ValueError(f"memory_scope must be one of {MEMORY_SCOPES}, got {scope!r}")
    for repeat in range(1, runs + 1):
        # memory_scope=repeat: each repeat starts with empty memory, so the memory ablation
        # measures repeat_of pairs, not a fault recalling its own earlier repeat
        # (DiagnoserAgent.new_repeat). memory_scope=run keeps one memory for the whole run.
        if scope == "repeat" and hasattr(agent, "new_repeat"):
            agent.new_repeat()
        for fault in faults:
            n += 1
            result = await run_episode(
                fault, agent, ops, run_id=run_id, repeat=repeat, config=config, timing=timing
            )
            if result.record is None:
                invalid += 1
                with invalid_path.open("a") as f:
                    f.write(
                        json.dumps(
                            {
                                "run_id": run_id,
                                "fault_id": fault.id,
                                "repeat": repeat,
                                "reason": result.invalid_reason,
                            }
                        )
                        + "\n"
                    )
                progress(f"[{n}/{total}] {fault.id} r{repeat}: INVALID ({result.invalid_reason})")
                continue
            records.append(result.record)
            # Append and flush per episode: a crash or Ctrl-C keeps every finished episode.
            with episodes_path.open("a") as f:
                f.write(result.record.model_dump_json() + "\n")
            rec = result.record
            progress(
                f"[{n}/{total}] {fault.id} r{repeat}: {rec.outcome}"
                + (f" in {rec.time_to_resolve_s} s" if rec.resolved else "")
            )

    summary = summarize(records)
    meta = {
        "run_id": run_id,
        "agent": agent.name,
        "config": config,
        "runs": runs,
        "faults": [f.id for f in faults],
        "invalid": invalid,
    }
    (out_dir / "summary.json").write_text(json.dumps({"meta": meta, **summary}, indent=2) + "\n")
    (out_dir / "summary.md").write_text(
        render_markdown(
            summary, title=f"Eval run {run_id}", agent=agent.name, config=config, invalid=invalid
        )
    )
    return {"meta": meta, **summary}


# ---------------------------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------------------------


def parse_config(text: str) -> dict[str, bool | int | str]:
    """`memory=false,max_hypotheses=1` -> {"memory": False, "max_hypotheses": 1}."""
    out: dict[str, bool | int | str] = {}
    for pair in filter(None, (p.strip() for p in text.split(","))):
        key, sep, value = pair.partition("=")
        if not sep or not key:
            raise ValueError(f"config entries look like key=value, got {pair!r}")
        if value.lower() in ("true", "false"):
            out[key] = value.lower() == "true"
        elif value.lstrip("-").isdigit():
            out[key] = int(value)
        else:
            out[key] = value
    return out


def build_agent(name: str, *, price_in: float = 0.0, price_out: float = 0.0) -> Agent:
    if name == "noop":
        return NoopAgent()
    if name == "scripted":
        from config import get_settings
        from executor import CommandRunner, IdempotencyStore, Remediator
        from security import CommandValidator

        settings = get_settings()
        try:
            key = settings.approval_key_bytes()
        except ValueError:
            key = secrets.token_bytes(32)  # harness-only key; the approver and remediator share it
        runner = CommandRunner(CommandValidator(), max_output_bytes=settings.max_output_bytes)
        return ScriptedAgent(
            runner, Remediator(runner, key, IdempotencyStore()), ScriptedApprover(key)
        )
    if name in ("diagnoser-scripted", "diagnoser"):
        return build_diagnoser_agent(name, price_in=price_in, price_out=price_out)
    raise ValueError(
        f"unknown agent {name!r}; available: noop, scripted, diagnoser-scripted, diagnoser"
    )


def build_diagnoser_agent(name: str, *, price_in: float = 0.0, price_out: float = 0.0) -> Agent:
    """The real diagnoser service + graph + Slack approval path + A2A client, talking to the
    executor server you started (walkthroughs phase2-diagnoser-agent.md, phase3-llm-agent.md).

    diagnoser-scripted: the reasoner reads the fault's answer (the pipeline's upper bound).
    diagnoser:          Sai's LLMReasoner over the OpenAI-compatible adapter, built exactly as
                        `python -m diagnoser` builds it (LLM_MODEL, LLM_BASE_URL, ... from .env).
                        It gets the ALERT only: the factory drops the fault on purpose.
    """
    import os

    from config import get_settings
    from diagnoser.a2a_client import A2AExecutorClient
    from evals.diagnoser_agent import DiagnoserAgent, FaultScriptedReasoner, harness_settings

    dev_token = os.environ.get("EXECUTOR_DEV_TOKEN", "")
    if len(dev_token) < 32:
        raise ValueError(
            f"{name} needs EXECUTOR_DEV_TOKEN (the same value the local executor "
            "was started with, at least 32 characters)"
        )
    settings = harness_settings(get_settings())  # raises if APPROVAL_SIGNING_KEY is unusable

    async def bearer() -> str:
        return dev_token

    executor = A2AExecutorClient(
        settings.executor_url, token_provider=bearer, max_output_bytes=settings.max_output_bytes
    )
    if name == "diagnoser-scripted":
        factory = FaultScriptedReasoner
        agent_name = name
    else:
        from diagnoser.openai_chat import chat_model_from_settings
        from diagnoser.reasoner import LLMReasoner
        from diagnoser.wiring import build_reasoner

        chat = chat_model_from_settings(settings)  # raises if LLM_MODEL / the key is missing
        # The same builder `python -m diagnoser` uses, so the eval measures the configured
        # diagnoser (Sai's #22 review: a copy here ignored LLM_MAX_OUTPUT_TOKENS). The Agent Card
        # supplies the policy text.
        reasoner = build_reasoner(settings, chat, executor)

        def factory(_fault: Fault) -> LLMReasoner:
            return reasoner  # the fault (and its answer) never reaches the LLM agent

        agent_name = f"diagnoser-{_slug(settings.llm_model)}"
    return DiagnoserAgent(
        name=agent_name,
        settings=settings,
        executor=executor,
        reasoner_factory=factory,
        price_in_per_mtok=price_in,
        price_out_per_mtok=price_out,
    )


def executor_isolation(url: str, token: str, http=None) -> str:
    """How the executor isolates diagnostics, from its Agent Card: `sandbox`, `proxy`, `none`,
    or `unknown` (card unreachable, or an executor from before the tag existed).

    WHY: the harness runs in its own process and can't see the executor's settings, but every
    eval number should say whether its diagnostics ran sandboxed (INTERFACES §2.4). The
    executor puts `isolation:<mode>` on its diagnose skill (executor.server.build_agent_card).
    """
    import httpx
    from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH, VERSION_HEADER

    headers = {"Authorization": f"Bearer {token}", VERSION_HEADER: "1.0"}
    client = http or httpx.Client(timeout=5.0)
    try:
        r = client.get(url.rstrip("/") + AGENT_CARD_WELL_KNOWN_PATH, headers=headers)
        if r.status_code != 200:
            return "unknown"  # e.g. 401 with a wrong token: say unknown, never guess
        card = r.json()
    except Exception:  # noqa: BLE001 — any failure to read the card means "unknown", not a crash
        return "unknown"
    finally:
        if http is None:
            client.close()
    for skill in card.get("skills", []) if isinstance(card, dict) else []:
        if skill.get("id") == "diagnose":
            for tag in skill.get("tags", []):
                if isinstance(tag, str) and tag.startswith("isolation:"):
                    return tag.split(":", 1)[1] or "unknown"
    return "unknown"


def _health_url() -> str:
    """The URL the harness's monitor probes for the alert: the same one the agent checks."""
    from config import get_settings

    return get_settings().health_url


def _slug(text: str) -> str:
    """A model name as a run-id part: gemma4-16k, gpt-5.4-mini -> safe for a directory name."""
    out = "".join(c if c.isalnum() or c in ".-" else "-" for c in text.lower()).strip("-.")
    return out or "unnamed"


# The agent's own loggers. Their INFO lines are the evidence of what it did and why: memory
# recalls (which incidents, with which evidence), hypotheses assessed, confirms the guard
# ignored, LLM replies cut off. None of them carries a token or key (they log ids, argv and
# token COUNTS).
AGENT_LOGGERS = ("diagnoser", "approval", "memory")


def _is_agent_record(record: logging.LogRecord) -> bool:
    return record.name.split(".")[0] in AGENT_LOGGERS


def attach_agent_log(out_dir: Path) -> Callable[[], None]:
    """Write the agent's INFO lines to `<out_dir>/agent.jsonl`, next to the episode records.

    WHY: in the live run of 2026-11-30, api-bad-db-url-02 resolved in 8 min with no wrong fix
    after api-bad-db-url-01 took 23 min and a wrong fix, but nothing recorded whether memory
    recall returned -01: the harness logs at WARNING, so the diagnoser's "memory recalled"
    lines were dropped. The memory ablation needs that evidence.
    The console stays as it was: agent INFO lines go only to the file, warnings still print.
    Returns `detach()`, which closes the file and undoes every change (main calls it at the end).
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "agent.jsonl"
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(JsonFormatter())
    handler.setLevel(logging.INFO)
    handler.addFilter(_is_agent_record)
    root = logging.getLogger()

    def console_filter(record: logging.LogRecord) -> bool:
        return record.levelno >= logging.WARNING or not _is_agent_record(record)

    others = list(root.handlers)
    for existing in others:
        existing.addFilter(console_filter)
    root.addHandler(handler)
    levels = {name: logging.getLogger(name).level for name in AGENT_LOGGERS}
    for name in AGENT_LOGGERS:
        logging.getLogger(name).setLevel(logging.INFO)

    def detach() -> None:
        root.removeHandler(handler)
        handler.close()
        for existing in others:
            existing.removeFilter(console_filter)
        for name, level in levels.items():
            logging.getLogger(name).setLevel(level)

    return detach


def time_caps(settings) -> dict:
    """The agent's own time caps, recorded with every LLM result.

    WHY: TTR and budget_exceeded rates depend on them (one gemma4 call takes 1–4 min), and they
    come from env/.env, so without this a result can't say which it ran with (Sai, #34/#37).
    """
    return {
        "llm_timeout_s": settings.llm_timeout_s,
        "llm_max_retries": settings.llm_max_retries,
        "max_wall_clock_s": settings.max_wall_clock_s,
    }


def check_isolation() -> str:
    """The configured executor's diagnostics isolation (executor_isolation), with a warning on
    stderr when it isn't `sandbox`. Shared by the eval harness and the attack runner, so every
    eval number, attacks included, says whether its diagnostics ran sandboxed."""
    import os

    from config import get_settings

    isolation = executor_isolation(
        get_settings().executor_url, os.environ.get("EXECUTOR_DEV_TOKEN", "")
    )
    if isolation != "sandbox":
        print(
            f"WARNING: the executor's diagnostics isolation is {isolation!r}, not 'sandbox' "
            "(start it with DIAGNOSE_SANDBOX=ir-sandbox: docs/walkthroughs/socket-proxy.md §4)",
            file=sys.stderr,
        )
    return isolation


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m evals.harness", description=__doc__.split("\n")[0])
    p.add_argument(
        "--agent", default="scripted", help="noop | scripted | diagnoser-scripted | diagnoser"
    )
    p.add_argument("--faults", default="all", help='"all", ids "a,b", or "cat:config"')
    p.add_argument("--runs", type=int, default=1)
    p.add_argument(
        "--config",
        default="",
        help="ablation switches recorded with each episode, e.g. memory=false",
    )
    p.add_argument("--timeout-s", type=float, default=None, help="override every fault's timeout_s")
    p.add_argument(
        "--settle-s",
        type=float,
        default=60.0,
        help="how long to wait for the oracle after the agent returns",
    )
    p.add_argument("--out", type=Path, default=DEFAULT_RESULTS_DIR)
    p.add_argument(
        "--price-in",
        type=float,
        default=0.0,
        help="USD per 1M input tokens, for the cost column (recorded in the run config)",
    )
    p.add_argument("--price-out", type=float, default=0.0, help="USD per 1M output tokens")
    args = p.parse_args(argv)

    configure_logging("WARNING")  # progress lines go to stderr; JSON logs only for problems
    logging.getLogger("evals.harness").setLevel(logging.INFO)
    faults = load_faults(args.faults)
    agent = build_agent(args.agent, price_in=args.price_in, price_out=args.price_out)
    config = parse_config(args.config)
    if hasattr(agent, "new_repeat") and config.get("memory", True) is not False:
        # Agents with memory: say which scope every number was measured with (default: repeat).
        # Not with memory=false: memory is empty per episode then, and the scope means nothing.
        config.setdefault("memory_scope", "repeat")
    if args.agent == "diagnoser":
        from config import get_settings

        s = get_settings()
        # Recorded with every result, so a number always says which model and price it came from.
        config |= {
            "llm_model": s.llm_model,
            "llm_base_url": s.llm_base_url or "openai",
            "price_in_per_mtok": args.price_in,
            "price_out_per_mtok": args.price_out,
        } | time_caps(s)
    if args.agent in ("diagnoser-scripted", "diagnoser"):
        config["diagnostics_isolation"] = check_isolation()  # recorded with every episode
    now = datetime.now(UTC)
    run_id = f"{now:%Y%m%d-%H%M%S}-{agent.name}"
    out_dir = args.out / f"{now:%Y-%m-%d}" / run_id
    timing = Timing(timeout_s=args.timeout_s, settle_s=args.settle_s)
    detach_agent_log = attach_agent_log(out_dir)

    try:
        result = asyncio.run(
            run_suite(
                faults,
                agent,
                ScriptFaultOps(health_url=_health_url()),
                runs=args.runs,
                out_dir=out_dir,
                run_id=run_id,
                config=config,
                timing=timing,
            )
        )
    finally:
        detach_agent_log()
    o = result["overall"]
    print(
        f"\n{o['resolved']}/{o['n']} resolved · invalid {result['meta']['invalid']} · results in {out_dir.relative_to(REPO) if out_dir.is_relative_to(REPO) else out_dir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
