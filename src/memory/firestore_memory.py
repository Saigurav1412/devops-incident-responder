"""Incident memory in Firestore: survives restarts and redeploys of the Cloud Run service.

WHAT: `FirestoreIncidentMemory(docs)` implements `IncidentMemory` (INTERFACES §3) on a DocStore
      (memory/docstore.py). One document per verified incident in collection `incidents`
      (Firestore: `ir_incidents`), id = incident_id, fields = the IncidentRecord as JSON.
WHY:  the in-process store forgets everything when the instance stops, so "a redeploy shows
      memory surviving" (PHASES, demo) needs a store outside the process. Firestore is
      already created by Om's GCP setup (deploy/gcp/setup.sh, step_firestore).
HOW:
  * save: the same write rule as every store (`require_verified`: unverified fixes are never
    kept). Saving an incident id again replaces its record (the graph saves once per incident).
  * find_similar: reads every record and ranks them with `rank_similar`, the exact function
    the local store uses. So recall in the cloud matches what the evals measured locally; no
    embeddings (EMBEDDING_MODEL stays unused, DECISIONS "Memory recall key"). Fine at this
    size (one record per resolved incident); a vector index is the change if it ever grows.
  * Everything read back is DATA (AGENTS.md rule 2). A document that doesn't validate as an
    IncidentRecord (hand-edited, or written by a different version) is skipped and logged,
    never half-used. What a valid record says still only reaches the planner as a hypothesis;
    the graph enforces that (memory/store.py docstring, read rule).
"""

from __future__ import annotations

from pydantic import ValidationError

from contracts import IncidentRecord
from memory.docstore import DocStore
from memory.store import rank_similar, require_verified
from obs.logging import get_logger

log = get_logger(__name__)

COLLECTION = "incidents"


class FirestoreIncidentMemory:
    def __init__(self, docs: DocStore) -> None:
        self._docs = docs

    def save(self, record: IncidentRecord) -> None:
        require_verified(record)
        self._docs.set(COLLECTION, record.incident_id, record.model_dump(mode="json"))

    def records(self) -> list[IncidentRecord]:
        """Every valid stored record, oldest first (ties in ranking keep this order)."""
        records: list[IncidentRecord] = []
        skipped = 0
        for _doc_id, data in self._docs.all(COLLECTION):
            try:
                record = IncidentRecord.model_validate(data)
            except ValidationError:
                skipped += 1
                continue
            if not record.verified:  # can't come from save(); someone wrote it by hand
                skipped += 1
                continue
            records.append(record)
        if skipped:
            # Count only: the content of a bad document is never logged or used.
            log.warning("memory records skipped (invalid or unverified)", extra={"n": skipped})
        records.sort(key=lambda r: (r.created_at, r.incident_id))
        return records

    def find_similar(self, symptoms: str, k: int = 3) -> list[IncidentRecord]:
        return rank_similar(self.records(), symptoms, k)

    def __len__(self) -> int:
        return len(self.records())
