"""Long-term incident memory: the interface and a local in-memory implementation.

WHAT: `IncidentMemory` is the Protocol from INTERFACES §3 (save / find_similar).
      `InMemoryIncidentMemory` implements it in a Python list, for tests and local runs.
WHY an in-memory version first: the Firestore + vector-search store needs GCP, which is on hold.
      The graph only depends on the Protocol, so swapping in the Firestore store later is a
      one-line change where the deps are built, not a graph change.

The two rules from INTERFACES §3 are enforced HERE, in code, so every implementation must keep them:
  * Write rule: only verified fixes are stored (`save` refuses `verified=False`). An incident
    that was never confirmed healthy must not teach future incidents anything.
  * Read rule: recalled records are hypotheses for the planner, never actions to run. That part
    is enforced by the graph (a recalled fix still goes through propose -> approval -> execute).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Protocol

from contracts import IncidentRecord


class UnverifiedRecordError(ValueError):
    """Raised when something tries to store an incident whose fix was never verified."""


class IncidentMemory(Protocol):
    """INTERFACES §3. Implementations must refuse unverified records in `save`."""

    def save(self, record: IncidentRecord) -> None: ...

    def find_similar(self, symptoms: str, k: int = 3) -> list[IncidentRecord]: ...


_WORD = re.compile(r"[a-z0-9]+")

# `symptoms` format (INTERFACES §3: "normalized alert + key observations, written by code"):
#     <service> <alert summary>
#     evidence: <token> <token> ...        (optional; tokens from diagnoser/evidence.py)
# One string, so IncidentRecord (a shared contract) doesn't change. The evidence line is built
# by code from fixed formats, never by the LLM.
EVIDENCE_PREFIX = "\nevidence: "


def compose_symptoms(text: str, evidence: Iterable[str] = ()) -> str:
    """The `symptoms` string for a record or a query: the alert text, plus evidence if any."""
    tokens = sorted(set(evidence))
    # The alert text is one line (newlines become spaces), so a summary can't fake the line.
    text = " ".join(text.split())
    return f"{text}{EVIDENCE_PREFIX}{' '.join(tokens)}" if tokens else text


def split_symptoms(symptoms: str) -> tuple[str, frozenset[str]]:
    """(alert text, evidence tokens) of a `symptoms` string; no evidence line = no tokens."""
    text, sep, tokens = symptoms.rpartition(EVIDENCE_PREFIX)
    if not sep:
        return symptoms, frozenset()
    return text, frozenset(tokens.split())


def _words(text: str) -> set[str]:
    """Lower-cased word set; the crude stand-in for an embedding in the local store."""
    return set(_WORD.findall(text.lower()))


def _jaccard(a: set[str] | frozenset[str], b: set[str] | frozenset[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


# Evidence tokens that describe the ALERT (diagnoser/evidence.py ALERT_TOKEN_PREFIXES); all
# others describe container STATES. Kept as a plain constant here so memory doesn't import the
# diagnoser; a test checks the two agree.
ALERT_TOKEN_PREFIXES = ("http:", "failing:")


def _failing(tokens: frozenset[str]) -> frozenset[str]:
    return frozenset(t for t in tokens if t.startswith("failing:"))


# State tokens that come and go with TIMING rather than with the fault: a container's healthcheck
# turns `unhealthy` some seconds after a dependency breaks (api's healthcheck calls the same /health
# the alert probes). Live run 2026-12-01 (gemma4-16k, sandboxed): a minute or two into
# db-stopped-01 AND api-bad-db-url-01 the listing showed `api:unhealthy`, the only state the two
# shared, so api-bad-db-url-01 recalled db-stopped-01's "restart db". `containers:all_up` is the
# same "no hard state" from an earlier moment. Both still rank; neither can make a match alone.
SOFT_STATE_SUFFIXES = (":unhealthy",)
ALL_UP = "containers:all_up"  # diagnoser/evidence.py ALL_UP; a test checks the two agree


def _hard(state: frozenset[str]) -> frozenset[str]:
    """The state tokens a fault sets directly (exited, restarting, created...): the match key."""
    return frozenset(t for t in state if t != ALL_UP and not t.endswith(SOFT_STATE_SUFFIXES))


def _kinds(tokens: frozenset[str]) -> tuple[frozenset[str], frozenset[str]]:
    alert = frozenset(t for t in tokens if t.startswith(ALERT_TOKEN_PREFIXES))
    return tokens - alert, alert


class InMemoryIncidentMemory:
    """List-backed memory. Similarity = overlap (Jaccard), not embeddings.

    Ranking (DECISIONS "Memory recall key"):
      * a query WITHOUT evidence (the first recall, before any diagnostic): alert-word overlap;
      * a query WITH state tokens (the second recall, after the first container listing): only
        records with the SAME hard container states (exited/restarting/...; `unhealthy` is
        timing, not the fault: SOFT_STATE_SUFFIXES), alert tokens that overlap the query's
        (when it has any), and one of the query's failing dependencies (if it names any), count;
        they rank by state overlap, then alert-token overlap, then words. WHY: on PR #25's faults several
        different faults have byte-identical alerts, so the words can't tell them apart, while
        the container states can (tests/test_memory_recall.py, real captured data). And a
        past incident whose containers looked different is a look-alike, not a repeat:
        recalling it hands the model the tempting wrong fix, so it isn't recalled.
    This is the store the memory ablation runs on while Firestore (embeddings) is on hold with
    GCP; the Firestore store must rank the same way (evidence first) to keep results comparable.
    """

    def __init__(self) -> None:
        self._records: list[IncidentRecord] = []

    def save(self, record: IncidentRecord) -> None:
        require_verified(record)
        self._records.append(record)

    def find_similar(self, symptoms: str, k: int = 3) -> list[IncidentRecord]:
        return rank_similar(self._records, symptoms, k)

    def __len__(self) -> int:
        return len(self._records)


def require_verified(record: IncidentRecord) -> None:
    """The write rule (INTERFACES §3), shared by every store: never keep an unverified fix."""
    if not record.verified:
        raise UnverifiedRecordError(
            f"refusing to store incident {record.incident_id}: fix was not verified"
        )


def rank_similar(
    records: Iterable[IncidentRecord], symptoms: str, k: int = 3
) -> list[IncidentRecord]:
    """The recall ranking (see InMemoryIncidentMemory), shared by every store.

    `records` in insertion order (oldest first): ties keep that order. The Firestore store
    calls this too, so the local and deployed memory recall exactly the same incidents.
    """
    query_text, query_evidence = split_symptoms(symptoms)
    query = _words(query_text)
    if not query and not query_evidence:
        return []
    query_state, query_alert = _kinds(query_evidence)
    scored: list[tuple[tuple[float, ...], IncidentRecord]] = []
    for record in records:
        text, evidence = split_symptoms(record.symptoms)
        state, alert = _kinds(evidence)
        words = _jaccard(query, _words(text))
        if query_state:
            score: tuple[float, ...] = (
                _jaccard(query_state, state),
                _jaccard(query_alert, alert),
                words,
            )
            failing, record_failing = _failing(query_alert), _failing(alert)
            if (
                not state
                or _hard(query_state) != _hard(state)
                or (query_alert and score[1] == 0)
                or (failing and failing.isdisjoint(record_failing))
            ):
                # No container evidence on the record, different HARD container states (a
                # container that exited or restarts in one and not the other; `unhealthy`
                # and `all_up` don't count, see SOFT_STATE_SUFFIXES), a different kind of alert (e.g. no HTTP
                # response at all vs a 502), or the query names a failing dependency the
                # record doesn't (cache vs db, both "all up + 503": found in #29's
                # within-repeat measurement):
                # a look-alike, not a repeat.
                continue
        elif query_alert:
            score = (_jaccard(query_alert, alert), words)
        else:
            score = (words,)
        if any(score):
            scored.append((score, record))
    # Highest score first; ties keep insertion order (sorted is stable).
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [record for _, record in scored[:k]]
