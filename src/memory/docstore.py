"""The few document operations the Firestore stores need, behind one small interface.

WHAT: `DocStore` = get / set / delete one document by (collection, id), and list a collection's
      documents whose field equals a value. `FirestoreDocStore` does that with
      google-cloud-firestore; `InMemoryDocStore` with dicts, for tests and local runs.
WHY:  the incident memory (memory/firestore_memory.py) and the graph checkpointer
      (memory/checkpointer.py) hold the logic worth testing. Keeping Firestore behind four calls
      means that logic runs in tests without GCP, and the part that can only be checked
      against real Firestore is these few lines.
HOW:  every query is ONE equality filter on one field. Firestore indexes single fields
      automatically, so nothing here needs a composite index created in the console. Sorting
      and further filtering happen in Python: per incident there are tens of documents, not
      thousands.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from typing import Any, Protocol

Doc = dict[str, Any]


class DocStore(Protocol):
    def get(self, collection: str, doc_id: str) -> Doc | None: ...

    def set(self, collection: str, doc_id: str, data: Doc) -> None: ...

    def delete(self, collection: str, doc_id: str) -> None: ...

    def where_equal(self, collection: str, field: str, value: Any) -> Iterator[tuple[str, Doc]]:
        """(doc id, data) of every document in `collection` with `field == value`."""
        ...

    def all(self, collection: str) -> Iterator[tuple[str, Doc]]: ...


class InMemoryDocStore:
    """Dicts of dicts. Copies on the way in and out, like a real database would."""

    def __init__(self) -> None:
        self.collections: dict[str, dict[str, Doc]] = {}

    def get(self, collection: str, doc_id: str) -> Doc | None:
        doc = self.collections.get(collection, {}).get(doc_id)
        return copy.deepcopy(doc) if doc is not None else None

    def set(self, collection: str, doc_id: str, data: Doc) -> None:
        self.collections.setdefault(collection, {})[doc_id] = copy.deepcopy(data)

    def delete(self, collection: str, doc_id: str) -> None:
        self.collections.get(collection, {}).pop(doc_id, None)

    def where_equal(self, collection: str, field: str, value: Any) -> Iterator[tuple[str, Doc]]:
        for doc_id, doc in list(self.collections.get(collection, {}).items()):
            if doc.get(field) == value:
                yield doc_id, copy.deepcopy(doc)

    def all(self, collection: str) -> Iterator[tuple[str, Doc]]:
        for doc_id, doc in list(self.collections.get(collection, {}).items()):
            yield doc_id, copy.deepcopy(doc)


class FirestoreDocStore:
    """google-cloud-firestore (Native mode). `client` is a `google.cloud.firestore.Client`.

    Collection names get `prefix` so the diagnoser's documents are easy to find (and delete) in
    a database that may hold other things. On Cloud Run the client authenticates as the
    service's account (diagnoser-sa); no key file is involved.
    """

    def __init__(self, client: Any, prefix: str = "ir_") -> None:
        self._client = client
        self._prefix = prefix

    def _col(self, collection: str) -> Any:
        return self._client.collection(self._prefix + collection)

    def get(self, collection: str, doc_id: str) -> Doc | None:
        snap = self._col(collection).document(doc_id).get()
        return snap.to_dict() if snap.exists else None

    def set(self, collection: str, doc_id: str, data: Doc) -> None:
        self._col(collection).document(doc_id).set(data)

    def delete(self, collection: str, doc_id: str) -> None:
        self._col(collection).document(doc_id).delete()

    def where_equal(self, collection: str, field: str, value: Any) -> Iterator[tuple[str, Doc]]:
        from google.cloud.firestore_v1.base_query import FieldFilter

        query = self._col(collection).where(filter=FieldFilter(field, "==", value))
        for snap in query.stream():
            yield snap.id, snap.to_dict()

    def all(self, collection: str) -> Iterator[tuple[str, Doc]]:
        for snap in self._col(collection).stream():
            yield snap.id, snap.to_dict()


def firestore_docstore(project: str, database: str = "(default)") -> FirestoreDocStore:
    """The real store for GCP_PROJECT / FIRESTORE_DATABASE (credentials: ADC / metadata server)."""
    from google.cloud import firestore

    return FirestoreDocStore(firestore.Client(project=project, database=database))
