"""Build the real diagnoser from config: `build_deps_from_settings()` and `create_app_from_settings()`.

WHAT: turns Settings (+ the EXECUTOR_DEV_TOKEN env var) into the production objects:
        reasoner   LLMReasoner over OpenAIChatModel (LLM_MODEL, LLM_BASE_URL, OPENAI_API_KEY)
        executor   A2AExecutorClient(EXECUTOR_URL) with a bearer-token provider
        poster     HttpxSlackPoster(SLACK_BOT_TOKEN)
        memory     FirestoreIncidentMemory if GCP_PROJECT is set, else InMemoryIncidentMemory
        checkpoints FirestoreCheckpointSaver if GCP_PROJECT is set, else LangGraph's in-memory one
      plus the FastAPI app (service.create_service) that closes every HTTP client on shutdown.
WHY:  until now only tests built the diagnoser. This is the one place where config becomes
      objects, so `python -m diagnoser` (and later the Cloud Run image) and the tests share it.
HOW:  `startup_problems()` lists EVERYTHING that's missing or unsafe at once (never the secret
      values), and `build_deps_from_settings()` refuses to build while the list isn't empty.
      Failing at startup is better than failing on the first incident or the first Slack click.

Executor auth, two modes (the client-side mirror of `python -m executor`):
  * local dev: EXECUTOR_DEV_TOKEN (>= 32 chars), sent only to a localhost EXECUTOR_URL;
  * deployed (Cloud Run -> the VM): no dev token and a non-local EXECUTOR_URL. Each call carries a
    Google-signed ID token for the service's own account (diagnoser-sa), fetched from the
    metadata server, with audience EXECUTOR_AUDIENCE or else EXECUTOR_URL: the same default the
    executor's verifier uses (executor/__main__.py), so the two agree without extra config.

Persistence: with GCP_PROJECT set, incident memory and graph checkpoints live in Firestore
(FIRESTORE_DATABASE, default "(default)"), so a restart or redeploy keeps both: past incidents
and incidents paused for approval. Without it (local runs) both live in this process and a
restart loses them; the startup log says which.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI
from langgraph.checkpoint.base import BaseCheckpointSaver

from approval.slack_client import HttpxSlackPoster, SlackPoster
from config import Settings
from diagnoser.a2a_client import A2AExecutorClient
from diagnoser.graph import contract_serializer
from diagnoser.llm import ChatModel
from diagnoser.openai_chat import chat_model_from_settings
from diagnoser.ports import DiagnoserDeps, PolicySource
from diagnoser.reasoner import LLMReasoner
from diagnoser.service import create_service
from memory.checkpointer import FirestoreCheckpointSaver
from memory.docstore import DocStore, firestore_docstore
from memory.firestore_memory import FirestoreIncidentMemory
from memory.store import IncidentMemory, InMemoryIncidentMemory
from obs.logging import get_logger

log = get_logger(__name__)

DEV_TOKEN_ENV = "EXECUTOR_DEV_TOKEN"  # noqa: S105 (the variable NAME, not a secret)
DEV_TOKEN_MIN_CHARS = 32  # same rule as the executor's dev mode
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
# --- output kept per command when checkpoints are in Firestore ------------------------------
# WHY: the whole `observations` list is ONE Firestore document (a checkpoint blob, and again a
# pending write each time a node adds to it), and a document holds at most 1 MiB
# (memory/checkpointer.py MAX_VALUE_BYTES). With the defaults (16 KiB of stdout + 16 KiB of
# stderr per call, 30 tool calls, health checks of up to 5 curls) the worst case is ~1.5 MiB,
# so a long incident with big outputs would fail mid-way when its state is saved. Found by
# Om's review of #51 (2026-12-03).
# HOW: on Firestore the diagnoser keeps only as much of each output as lets the most
# observations one incident can collect fit (firestore_output_cap). Real diagnostic output is
# far smaller (`docker logs --tail 100`: a few KiB), so this only trims the rare huge answer,
# tail kept, as MAX_OUTPUT_BYTES already does. tests/test_firestore_stores.py serializes that
# worst case and checks it fits.
OBSERVATION_OVERHEAD_BYTES = 2_048  # everything in one serialized Observation but the outputs
MIN_FIRESTORE_OUTPUT_CAP_BYTES = 1_024  # below this, refuse to start (startup_problems)


def max_observations(settings: Settings) -> int:
    """The most observations one incident can collect under these caps.

    Every diagnostic, fix and health check counts one tool call, and the graph stops at
    MAX_TOOL_CALLS, except that one approved fix and its health check may finish past it
    (no budget check after an approval: route_after_approval), hence +1. A health check runs
    up to 1 + len(waits) curls for its one tool call, and there are at most MAX_REPLANS + 1
    of them (each failed one replans or escalates: route_after_health).
    """
    from diagnoser.nodes import health_check_waits  # here: nodes imports a lot

    extra_curls = len(health_check_waits(settings.health_settle_s, settings.health_retry_initial_s))
    return settings.max_tool_calls + 1 + (settings.max_replans + 1) * extra_curls


def firestore_output_cap(settings: Settings) -> int:
    """Bytes of each stdout (and each stderr) that keep the largest observations list under
    one Firestore document."""
    from memory.checkpointer import MAX_VALUE_BYTES

    per_observation = MAX_VALUE_BYTES // max_observations(settings)
    return (per_observation - OBSERVATION_OVERHEAD_BYTES) // 2


def diagnoser_output_cap(settings: Settings) -> int:
    """Bytes of each command's stdout (and of its stderr) the diagnoser keeps in its state."""
    if settings.gcp_project:
        return min(settings.max_output_bytes, firestore_output_cap(settings))
    return settings.max_output_bytes


class StartupError(RuntimeError):
    """Config isn't good enough to run. `problems` names each issue (never a secret value)."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("diagnoser can't start:\n  - " + "\n  - ".join(problems))
        self.problems = problems


def _is_local(url: str) -> bool:
    return (urlsplit(url).hostname or "") in LOCAL_HOSTS


def startup_problems(settings: Settings, env: Mapping[str, str]) -> list[str]:
    """Every reason the real diagnoser can't run with this config. Empty list = OK."""
    problems: list[str] = []
    # LLM
    if not settings.llm_model:
        problems.append("LLM_MODEL is not set")
    if not settings.openai_api_key and not settings.llm_base_url:
        problems.append("OPENAI_API_KEY is not set (needed unless LLM_BASE_URL is set)")
    # Incident intake and Slack approval
    if not settings.incident_api_token:
        problems.append("INCIDENT_API_TOKEN is not set (POST /incidents would refuse everything)")
    if not settings.slack_bot_token:
        problems.append("SLACK_BOT_TOKEN is not set (approval requests can't be posted)")
    if not settings.slack_signing_secret:
        problems.append("SLACK_SIGNING_SECRET is not set (every click would be refused)")
    if not settings.slack_channel_id:
        problems.append("SLACK_CHANNEL_ID is not set")
    if not settings.approver_ids:
        problems.append("APPROVER_ALLOWLIST is empty (nobody could approve a fix)")
    try:
        settings.approval_key_bytes()
    except ValueError as exc:
        problems.append(str(exc))  # the message names the variable, never the value
    # Executor auth
    dev_token = env.get(DEV_TOKEN_ENV, "")
    if not dev_token:
        if _is_local(settings.executor_url):
            problems.append(
                f"{DEV_TOKEN_ENV} is not set: a local executor needs the same "
                f"{DEV_TOKEN_ENV} it was started with (Google ID tokens are for a remote one)"
            )
        # else: deployed mode, Google ID tokens (id_token_provider); nothing to check here,
        # the metadata server only exists on GCP and the first call says so if it's missing.
    elif len(dev_token) < DEV_TOKEN_MIN_CHARS:
        problems.append(f"{DEV_TOKEN_ENV} must be at least {DEV_TOKEN_MIN_CHARS} characters")
    elif not _is_local(settings.executor_url):
        problems.append(
            f"{DEV_TOKEN_ENV} is only sent to a localhost executor; EXECUTOR_URL points elsewhere"
        )
    # Firestore checkpoints: the caps must leave room for some output per command
    if settings.gcp_project and firestore_output_cap(settings) < MIN_FIRESTORE_OUTPUT_CAP_BYTES:
        problems.append(
            f"MAX_TOOL_CALLS / MAX_REPLANS / HEALTH_SETTLE_S are too high for Firestore "
            f"checkpoints: up to {max_observations(settings)} observations per incident would "
            f"leave under {MIN_FIRESTORE_OUTPUT_CAP_BYTES} bytes of output per command in a 1 MiB "
            f"document"
        )
    return problems


@dataclass
class Built:
    """What create_service needs, plus the cleanups to run on shutdown."""

    deps: DiagnoserDeps
    poster: SlackPoster
    closers: list[Callable[[], Awaitable[None]]] = field(default_factory=list)
    checkpointer: BaseCheckpointSaver | None = None  # None = the graph's in-memory default


def _static_token(token: str) -> Callable[[], Awaitable[str]]:
    async def provider() -> str:
        return token

    return provider


# Google ID tokens live 1 hour; refresh well before that so a token never expires in flight.
ID_TOKEN_REUSE_S = 45 * 60


def _fetch_google_id_token(audience: str) -> str:
    """A Google-signed ID token for this process's service account (blocking).

    On Cloud Run that's the service's account (diagnoser-sa), from the metadata server.
    Adapted from https://cloud.google.com/run/docs/authenticating/service-to-service — the
    google-auth call Google documents for service-to-service auth.
    """
    import google.auth.transport.requests
    from google.oauth2 import id_token

    return id_token.fetch_id_token(google.auth.transport.requests.Request(), audience)


def id_token_provider(
    audience: str,
    *,
    fetch: Callable[[str], str] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> Callable[[], Awaitable[str]]:
    """Token provider for the A2A client: a cached Google ID token for `audience`.

    The fetch is blocking (google-auth), so it runs in a thread; one lock means concurrent
    requests after expiry fetch once, not once each.
    """
    cached: dict[str, float | str] = {}
    lock = asyncio.Lock()

    async def provider() -> str:
        async with lock:
            fetched_at = cached.get("at")
            if not isinstance(fetched_at, float) or clock() - fetched_at >= ID_TOKEN_REUSE_S:
                # Looked up at call time (not bound as a default) so tests can replace it.
                get = fetch or _fetch_google_id_token
                cached["token"] = await asyncio.to_thread(get, audience)
                cached["at"] = clock()
            return str(cached["token"])

    return provider


def executor_token_provider(settings: Settings, env: Mapping[str, str]):
    """The dev token for a local executor, else Google ID tokens (see the module docstring)."""
    if env.get(DEV_TOKEN_ENV):
        return _static_token(env[DEV_TOKEN_ENV])
    return id_token_provider(settings.executor_audience or settings.executor_url)


def build_reasoner(settings: Settings, chat: ChatModel, policy: PolicySource) -> LLMReasoner:
    """The LLMReasoner for `settings`: the ONE place its limits come from config.

    WHY a function: the eval harness (`evals/harness.py`, `--agent diagnoser`) builds the same
    reasoner as `python -m diagnoser`. With two constructor calls they drifted: on #22 + #24 with
    LLM_MAX_OUTPUT_TOKENS=8192, this file's reasoner had 8192 and the harness's the default 4096
    (probed 2026-11-30), so the eval wouldn't have measured the configured diagnoser. Anything
    that builds a production reasoner calls this; a new setting is added here once.
    `policy` is normally the executor client (its Agent Card supplies the policy text).
    """
    return LLMReasoner(
        chat,
        policy,
        max_hypotheses=settings.max_hypotheses,
        max_iterations=settings.max_iterations,
        max_tool_calls=settings.max_tool_calls,
        max_replans=settings.max_replans,
        max_output_tokens=settings.llm_max_output_tokens,
    )


def build_deps_from_settings(
    settings: Settings,
    *,
    env: Mapping[str, str] | None = None,
    executor_http: httpx.AsyncClient | None = None,
    llm_http: httpx.AsyncClient | None = None,
    slack_http: httpx.AsyncClient | None = None,
    docstore: DocStore | None = None,
) -> Built:
    """The real objects for `settings`. The `*_http` clients are for tests (MockTransport /
    ASGITransport); in production leave them None and each component gets its own client.
    `docstore` replaces Firestore in tests (memory.docstore.InMemoryDocStore); it is only used
    when GCP_PROJECT is set, as Firestore would be.
    Raises StartupError listing every problem if the config isn't usable."""
    env = os.environ if env is None else env
    problems = startup_problems(settings, env)
    if problems:
        raise StartupError(problems)

    executor = A2AExecutorClient(
        settings.executor_url,
        token_provider=executor_token_provider(settings, env),
        http_client=executor_http,
        max_output_bytes=diagnoser_output_cap(settings),
    )
    chat = chat_model_from_settings(settings, http_client=llm_http)
    # The executor's Agent Card supplies the policy text for the prompt.
    reasoner = build_reasoner(settings, chat, executor)
    bot_token = settings.slack_bot_token  # checked by startup_problems; re-checked for mypy/-O
    if bot_token is None:
        raise StartupError(["SLACK_BOT_TOKEN is not set (approval requests can't be posted)"])
    slack_client = slack_http or httpx.AsyncClient()
    poster = HttpxSlackPoster(bot_token.get_secret_value(), slack_client)
    # Firestore for both stores when a GCP project is configured (Cloud Run); else in-process.
    memory: IncidentMemory
    checkpointer: BaseCheckpointSaver | None
    if settings.gcp_project:
        docs = docstore or firestore_docstore(settings.gcp_project, settings.firestore_database)
        memory = FirestoreIncidentMemory(docs)
        # The same class allowlist as the in-memory saver (graph.contract_serializer).
        checkpointer = FirestoreCheckpointSaver(docs, serde=contract_serializer())
        persistence = f"firestore ({settings.firestore_database})"
    else:
        memory, checkpointer = InMemoryIncidentMemory(), None
        persistence = "in-process (lost on restart, incl. incidents paused for approval)"
    deps = DiagnoserDeps(
        reasoner=reasoner,
        executor=executor,
        memory=memory,
        settings=settings,
    )
    log.info(
        "diagnoser built",
        extra={
            "executor_url": settings.executor_url,
            "llm_model": settings.llm_model,
            "llm_base_url": settings.llm_base_url or "openai",
            "prompts": reasoner.prompt_refs,
            "memory_and_checkpoints": persistence,
            "output_cap_bytes": diagnoser_output_cap(settings),
        },
    )
    return Built(
        deps,
        poster,
        closers=[executor.aclose, chat.aclose, slack_client.aclose],
        checkpointer=checkpointer,
    )


def create_app_from_settings(settings: Settings, **kwargs) -> FastAPI:
    """The full diagnoser app for `settings`; closes its HTTP clients on shutdown."""
    built = build_deps_from_settings(settings, **kwargs)
    return create_service(built.deps, built.poster, built.checkpointer, on_shutdown=built.closers)
