"""Shared pytest setup.

WHAT: before every test, remove from the process environment each variable that config.Settings
      reads (one per Settings field, upper-cased, as pydantic-settings matches them).
WHY:  tests already pass `_env_file=None` so a local `.env` can't leak in, but Settings also
      reads the process environment. A shell that exports OPENAI_API_KEY / SLACK_* / LLM_*
      (as a developer's terminal does after sourcing .env) turned three config tests red locally
      while CI, which has none of them, stayed green (found 2026-12-02). Tests that need a value
      pass it to Settings(...) or set it with monkeypatch themselves.
HOW:  monkeypatch.delenv restores the original environment after each test.
"""

from __future__ import annotations

import pytest

from config import Settings


@pytest.fixture(autouse=True)
def _no_settings_from_the_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
