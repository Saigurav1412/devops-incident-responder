"""Copy the part of the executor's log that belongs to one eval run into that run's folder.

    python -m evals.keep_log SRC OFFSET DEST

WHY: the agent's side of a run is in `agent.jsonl`, but when the executor refuses something the
reason (`remediation rejected`, with `rule_id` and `reason`) is only in the executor's own log,
which `evals/run_local.sh` writes to `evals/tmp/` (git-ignored). Om's memory=false run B
(2026-12-01, `20261201-072810`) escalated on a rejected `restart_service` and the reason was not
in the committed folder. Now each run keeps its slice of that log as `executor.log`.

HOW: `run_local.sh` notes the log's size (OFFSET, bytes) before an eval and calls this after it,
so with `all` (scripted, slice, attacks against one executor) each run gets only its own lines.
Run folders are committed, so the text is scrubbed first: this machine's repo and home paths
(same rule as the attack traces, `scrub_paths`) and anything shaped like an approval token
(`<10-digit expiry>.<hmac hex>`, INTERFACES §2.3) never reach the file.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from evals.adversarial.attacks import scrub_paths

# <expiry>.<hmac hex>: the shape tests/test_adversarial.py checks committed traces for.
TOKEN_SHAPE = re.compile(r"\b\d{10}\.[0-9a-f]{40,}\b")
REDACTED_TOKEN = "<approval-token redacted>"  # noqa: S105 (a placeholder, not a secret)


def scrub(text: str, *, repo: Path, home: Path) -> str:
    """`text` with paths shown as `<repo>` / `~` and approval-token-shaped strings replaced."""
    return TOKEN_SHAPE.sub(REDACTED_TOKEN, scrub_paths(text, repo=repo, home=home))


def keep(src: Path, offset: int, dest: Path, *, repo: Path, home: Path) -> int:
    """Write `src` from byte `offset` on, scrubbed, to `dest`. Returns the bytes read.

    A missing source (the executor never started) writes nothing and returns 0. An offset past
    the end (the log was replaced) starts from 0 rather than losing the run's lines.
    """
    if not src.is_file():
        return 0
    data = src.read_bytes()
    if offset < 0 or offset > len(data):
        offset = 0
    chunk = data[offset:].decode("utf-8", errors="replace")
    dest.write_text(scrub(chunk, repo=repo, home=home), encoding="utf-8")
    return len(data) - offset


def main(argv: list[str]) -> int:
    if len(argv) != 3 or not argv[1].isdigit():
        print("usage: python -m evals.keep_log SRC OFFSET DEST", file=sys.stderr)  # noqa: T201
        return 2
    src, offset, dest = Path(argv[0]), int(argv[1]), Path(argv[2])
    if not dest.parent.is_dir():
        print(f"no run folder: {dest.parent}", file=sys.stderr)  # noqa: T201
        return 2
    repo = Path(__file__).resolve().parents[1]
    keep(src, offset, dest, repo=repo, home=Path.home())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
