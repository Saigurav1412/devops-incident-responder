"""ChatModel adapter for any OpenAI-compatible chat-completions API (OpenAI, Ollama, ...).

WHAT: `OpenAIChatModel.complete()` sends the reasoner's messages with the answer's JSON schema in
      strict structured-output mode and returns the text plus token usage. `strict_schema()`
      turns a Pydantic JSON schema into the shape strict mode requires.
WHY:  decided with Om on PR #14: one adapter on the `openai` SDK, pointed at a provider by
      `LLM_BASE_URL` (empty = OpenAI), so the main eval model and a local dev model are an .env
      change, not a code change. Everything provider-independent (prompts, fencing, validation,
      repair, safe defaults, token accounting) stays in reasoner.py and is not repeated here.
HOW:  1. `response_format={"type": "json_schema", ..., "strict": True}` with the strict schema.
      2. If the server answers 400 BECAUSE OF response_format (some OpenAI-compatible servers
         don't support json_schema), retry the same call once with `{"type": "json_object"}`, and
         remember it: later calls on this instance go straight to json_object. Any other 400
         (context too long, a bad parameter) is reported, not retried. The reasoner validates
         every reply against the full Pydantic model either way, so no bound is lost.
      3. Every SDK error becomes ChatModelError("<status> <ErrorType>"): no key, no prompt, no
         response body, because the reasoner logs the message.
      4. The key: OPENAI_API_KEY only ever goes to the OpenAI API. A custom LLM_BASE_URL gets
         LLM_API_KEY, or a placeholder if that's empty (see `chat_model_from_settings`).

The model name, endpoint, key, timeout and retries all come from Settings (AGENTS.md rule 6).
"""

from __future__ import annotations

import copy
from typing import Any

import httpx
import openai
from openai import AsyncOpenAI

from config import Settings
from diagnoser.llm import ChatMessage, ChatModelError, ChatResult
from obs.logging import get_logger

log = get_logger(__name__)

# Sent instead of a key to an OpenAI-compatible server that needs none (e.g. local Ollama).
# Only used when LLM_BASE_URL is set; the OpenAI API itself always needs a real key.
NO_KEY_PLACEHOLDER = "not-needed"  # noqa: S105 (not a secret: a fixed placeholder)

# Where OPENAI_API_KEY goes when LLM_BASE_URL is empty. Passed explicitly, never None: with
# base_url=None the SDK reads the OPENAI_BASE_URL environment variable (checked 2026-11-30,
# openai 2.54.0), so a stray variable in someone's shell would receive the OpenAI key.
OPENAI_BASE_URL = "https://api.openai.com/v1"


# Adapted from https://github.com/openai/openai-python/blob/main/src/openai/lib/_pydantic.py
# (`_ensure_strict_json_schema`) — that module is private API, so the rules are copied here and
# tested against our own answer models instead of importing it.
def strict_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """A copy of `schema` that strict structured outputs accept.

    Strict mode needs, for every object: `additionalProperties: false` and every property listed
    in `required` (optional fields become required-but-nullable/defaulted in the reply; our
    Pydantic models then apply the real rules). `None` defaults are dropped and a `$ref` that has
    sibling keys is inlined.
    """
    root = copy.deepcopy(schema)
    return _strict(root, root)


def _strict(node: Any, root: dict[str, Any]) -> Any:
    if not isinstance(node, dict):
        return node
    for defs_key in ("$defs", "definitions"):
        defs = node.get(defs_key)
        if isinstance(defs, dict):
            for name, sub in defs.items():
                defs[name] = _strict(sub, root)
    if node.get("type") == "object" and "additionalProperties" not in node:
        node["additionalProperties"] = False
    props = node.get("properties")
    if isinstance(props, dict):
        node["required"] = list(props)
        node["properties"] = {k: _strict(v, root) for k, v in props.items()}
    if isinstance(node.get("items"), dict):
        node["items"] = _strict(node["items"], root)
    for key in ("anyOf", "allOf"):
        if isinstance(node.get(key), list):
            node[key] = [_strict(v, root) for v in node[key]]
    if key_all := node.get("allOf"):
        if len(key_all) == 1:
            node.update(key_all[0])
            node.pop("allOf")
    if "default" in node and node["default"] is None:
        node.pop("default")
    ref = node.get("$ref")
    if isinstance(ref, str) and len(node) > 1:
        target = _resolve(root, ref)
        node.pop("$ref")
        merged = {**copy.deepcopy(target), **node}
        return _strict(merged, root)
    return node


def _resolve(root: dict[str, Any], ref: str) -> dict[str, Any]:
    if not ref.startswith("#/"):
        raise ValueError(f"only local $refs are supported, got {ref!r}")
    node: Any = root
    for part in ref[2:].split("/"):
        node = node[part]
    if not isinstance(node, dict):
        raise ValueError(f"$ref {ref!r} doesn't point at an object")
    return node


# Words a server uses when it refuses the structured-output request itself. Matched against the
# error's `param`/`code`/message, only to decide whether to fall back; never logged (the message
# can quote the prompt).
_SCHEMA_WORDS = ("response_format", "json_schema", "structured output", "structured_output")


def _schema_refused(exc: openai.BadRequestError) -> bool:
    """Is this 400 about our response_format (fall back), or about something else (report it)?

    WHY (Om's review on #19): falling back on ANY 400 turned a "context too long" or a bad
    parameter into a second, equally doomed request, and hid the real error behind the retry.
    OpenAI sets `param="response_format"`; other servers only say it in the message.
    """
    # Not `exc.message`: the SDK fills it with the WHOLE body ("Error code: 400 - {...}"), which
    # can echo the prompt, so a word in an echoed prompt would trigger the fallback. The error
    # object's own `message` field is the server's sentence about what it refused.
    body = exc.body if isinstance(exc.body, dict) else {}
    error = body.get("error", body)  # the SDK usually unwraps {"error": {...}} already
    message = error.get("message") if isinstance(error, dict) else None
    fields = (exc.param, exc.code, message)
    text = " ".join(str(f) for f in fields if f).lower()
    return any(word in text for word in _SCHEMA_WORDS)


def _error(exc: openai.OpenAIError) -> ChatModelError:
    """Status and error type only. SDK exception messages can quote the response body."""
    status = getattr(exc, "status_code", None)
    label = f"{status} {type(exc).__name__}" if status else type(exc).__name__
    return ChatModelError(label)


class OpenAIChatModel:
    """ChatModel over `AsyncOpenAI`. One instance per process (it reuses its connection pool).

    `http_client` is for tests (an httpx.AsyncClient with a MockTransport); leave it None.
    """

    def __init__(
        self,
        *,
        model: str,
        api_key: str,
        base_url: str | None = None,
        timeout_s: float = 60.0,
        max_retries: int = 2,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        if not model:
            raise ValueError("LLM_MODEL is not set")
        self._model = model
        # Set after the server refused json_schema once and json_object worked: this backend
        # doesn't do strict mode, so don't send a request we know fails (Om's review on #19:
        # otherwise every call is two requests and a warning).
        self._json_object_only = False
        self._client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url or OPENAI_BASE_URL,  # never None: the SDK would read the env
            timeout=timeout_s,
            max_retries=max_retries,
            http_client=http_client,
        )

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        schema: dict[str, Any],
        schema_name: str,
        max_output_tokens: int,
    ) -> ChatResult:
        payload = [{"role": m.role, "content": m.content} for m in messages]
        strict = {
            "type": "json_schema",
            "json_schema": {"name": schema_name, "schema": strict_schema(schema), "strict": True},
        }
        if not self._json_object_only:
            try:
                return await self._create(payload, strict, max_output_tokens)
            except openai.BadRequestError as exc:
                if not _schema_refused(exc):
                    raise _error(exc) from None  # not about the schema: retrying won't help
                # Some OpenAI-compatible servers reject json_schema. JSON mode still gets a
                # JSON object back (our system prompt says "JSON", which JSON mode requires),
                # and the reasoner validates it against the full model.
                log.warning(
                    "json_schema refused, retrying with json_object",
                    extra={"schema_name": schema_name, "error": str(_error(exc))},
                )
        try:
            result = await self._create(payload, {"type": "json_object"}, max_output_tokens)
        except openai.OpenAIError as exc:
            raise _error(exc) from None
        if not self._json_object_only:
            self._json_object_only = True
            log.warning("json_object works here; this model instance uses it from now on", extra={})
        return result

    async def _create(
        self, messages: list[dict[str, str]], response_format: dict[str, Any], max_tokens: int
    ) -> ChatResult:
        try:
            response = await self._client.chat.completions.create(
                model=self._model,
                messages=messages,  # type: ignore[arg-type]
                response_format=response_format,  # type: ignore[arg-type]
                max_completion_tokens=max_tokens,
            )
        except openai.BadRequestError:
            raise  # complete() decides whether to fall back
        except openai.OpenAIError as exc:
            raise _error(exc) from None

        if not response.choices:
            raise ChatModelError("empty_response: no choices")
        choice = response.choices[0]
        message = choice.message
        if getattr(message, "refusal", None):
            raise ChatModelError("refusal")  # the text is not logged: it may quote the prompt
        if choice.finish_reason == "length":
            # The reply was cut off. A cut-off answer can't be valid JSON, so it's an error, and
            # the message says WHICH limit, because the fixes differ:
            #   * out ~ max_tokens: our LLM_MAX_OUTPUT_TOKENS was too small;
            #   * out well below it: the SERVER's context window is full (prompt + output).
            # The second one is what the first live runs hit (2026-11-27, gemma4 via Ollama,
            # default 4K window: in 3,327 + out 764 ~ 4,096 tokens, no answer text; with
            # num_ctx 16384 the same prompt answered correctly with 912 output tokens).
            usage = response.usage
            tokens_in = usage.prompt_tokens if usage else 0
            tokens_out = usage.completion_tokens if usage else 0
            if tokens_out >= max_tokens * 0.9:
                reason = f"output_limit: reply cut off at LLM_MAX_OUTPUT_TOKENS={max_tokens}"
            else:
                reason = (
                    f"context_window: the server stopped at {tokens_in} in + {tokens_out} out "
                    f"tokens, below LLM_MAX_OUTPUT_TOKENS={max_tokens}; raise the server's "
                    "context length (Ollama: num_ctx / OLLAMA_CONTEXT_LENGTH)"
                )
            log.warning(
                "llm reply cut off",
                extra={
                    "reason": reason.split(":")[0],
                    "tokens_in": tokens_in,
                    "tokens_out": tokens_out,
                },
            )
            raise ChatModelError(reason, input_tokens=tokens_in, output_tokens=tokens_out)
        if not message.content:
            raise ChatModelError("empty_response: no content")
        usage = response.usage
        if usage is None:
            log.warning("llm response without usage; counting 0 tokens", extra={})
        return ChatResult(
            text=message.content,
            input_tokens=usage.prompt_tokens if usage else 0,
            output_tokens=usage.completion_tokens if usage else 0,
        )

    async def aclose(self) -> None:
        await self._client.close()


def chat_model_from_settings(
    settings: Settings, *, http_client: httpx.AsyncClient | None = None
) -> OpenAIChatModel:
    """Build the adapter from config. Fails loudly on a missing model or (for OpenAI) key.

    Which key goes where (Om's review on #19): OPENAI_API_KEY is sent ONLY to the OpenAI API
    (LLM_BASE_URL empty). A custom LLM_BASE_URL gets LLM_API_KEY, or NO_KEY_PLACEHOLDER when that
    is empty (a local Ollama needs none). WHY: a typo'd or hostile base URL must never receive
    the OpenAI key; the two keys are separate so pointing at another provider is explicit.
    """
    key = llm_api_key(settings)
    if not settings.llm_base_url and not key:
        raise ValueError("OPENAI_API_KEY is not set (needed unless LLM_BASE_URL is set)")
    return OpenAIChatModel(
        model=settings.llm_model,
        api_key=key or NO_KEY_PLACEHOLDER,
        base_url=settings.llm_base_url or OPENAI_BASE_URL,  # never None, see OPENAI_BASE_URL
        timeout_s=settings.llm_timeout_s,
        max_retries=settings.llm_max_retries,
        http_client=http_client,
    )


def llm_api_key(settings: Settings) -> str:
    """The key for the configured endpoint: OPENAI_API_KEY for OpenAI, LLM_API_KEY otherwise.

    Empty string = none set. Never returns OPENAI_API_KEY when LLM_BASE_URL is set.
    """
    secret = settings.llm_api_key if settings.llm_base_url else settings.openai_api_key
    return secret.get_secret_value() if secret else ""
