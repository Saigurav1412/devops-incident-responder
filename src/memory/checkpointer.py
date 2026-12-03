"""LangGraph checkpoints in Firestore: a paused incident survives a Cloud Run restart or redeploy.

WHAT: `FirestoreCheckpointSaver(docs, serde)` is a LangGraph `BaseCheckpointSaver` on a DocStore
      (memory/docstore.py). Three collections, all keyed by a hash of their natural key:
        checkpoints         one per checkpoint: the checkpoint minus channel values, metadata,
                            parent id
        checkpoint_blobs    one per (channel, version): the channel's value, stored once and
                            shared by every checkpoint that has that version
        checkpoint_writes   pending writes of a checkpoint's tasks
WHY:  the graph pauses in `request_approval` (interrupt) until a human clicks in Slack, which
      can be many minutes later. With LangGraph's InMemorySaver the paused state lives in the
      instance; a restart, scale-down or redeploy loses the incident. DECISIONS "Firestore
      checkpointer" leaned towards a community package. This is our own, because:
      (a) it uses the graph's `contract_serializer()` allowlist, so a tampered document can't
      make LangGraph re-create an arbitrary class; (b) the one community package found
      (langgraph-checkpoint-firestore 0.4.0) is a small third-party project that also pulls
      in langchain-core.
HOW:  the storage layout and every behaviour (latest = max checkpoint id, write order, the
      "don't overwrite a regular write" rule, `list` filters) are copied from LangGraph's
      InMemorySaver (langgraph-checkpoint 4.3.2, langgraph/checkpoint/memory/__init__.py), so
      tests/test_checkpointer.py can run the same scenarios against both and expect the same
      results. Values are serialized with `serde.dumps_typed` -> (type, bytes); Firestore stores
      the bytes as a Blob. Every query is `thread_id == x` (no composite index), the rest is
      filtered in Python. The async methods run the sync ones in a worker thread: the
      Firestore client is blocking.
Adapted from https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint/langgraph/checkpoint/memory/__init__.py
— InMemorySaver's semantics, with dicts replaced by Firestore documents.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
from collections.abc import AsyncIterator, Iterator, Sequence
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    WRITES_IDX_MAP,
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    SerializerProtocol,
    get_checkpoint_id,
    get_checkpoint_metadata,
    writes_sort_key,
)

from memory.docstore import Doc, DocStore

CHECKPOINTS = "checkpoints"
BLOBS = "checkpoint_blobs"
WRITES = "checkpoint_writes"

# Firestore refuses a document over 1 MiB (1,048,576 bytes, field names and the document name
# included). A serialized value is checked against a little less, so the few other fields of
# its document always fit. The biggest value is the `observations` list: the whole list is one
# blob, and every node that adds to it writes the whole list again as a pending write.
# What keeps it under: the diagnoser's per-call output cap on Firestore (diagnoser/wiring.py
# FIRESTORE_OUTPUT_CAP_BYTES), sized by tests/test_firestore_stores.py.
MAX_VALUE_BYTES = 1_000_000


class CheckpointTooLargeError(RuntimeError):
    """A checkpoint value is bigger than one Firestore document can hold.

    Raised before anything is written for that checkpoint (or write), naming the channel and
    the size, instead of Firestore's own error halfway through. The incident can't be
    checkpointed any more, so the graph run fails; the message says why.
    """


def _key(*parts: object) -> str:
    """A Firestore-safe document id for a tuple key (ids can't contain '/'; namespaces can)."""
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


class FirestoreCheckpointSaver(BaseCheckpointSaver[str]):
    def __init__(self, docs: DocStore, *, serde: SerializerProtocol | None = None) -> None:
        super().__init__(serde=serde)
        self._docs = docs

    # --- (de)serialization helpers ---------------------------------------------------------

    def _dump(self, value: Any, what: str = "checkpoint") -> Doc:
        type_, data = self.serde.dumps_typed(value)
        if len(data) > MAX_VALUE_BYTES:
            raise CheckpointTooLargeError(
                f"{what} serializes to {len(data)} bytes; one Firestore document holds at most "
                f"{MAX_VALUE_BYTES} here (MAX_OUTPUT_BYTES and MAX_TOOL_CALLS set its size)"
            )
        return {"type": type_, "data": bytes(data)}

    def _load(self, doc: Doc) -> Any:
        return self.serde.loads_typed((doc["type"], bytes(doc["data"])))

    def _channel_values(self, thread_id: str, ns: str, versions: ChannelVersions) -> dict:
        values: dict[str, Any] = {}
        for channel, version in versions.items():
            blob = self._docs.get(BLOBS, _key(thread_id, ns, channel, version))
            if blob is None or blob["value"]["type"] == "empty":
                continue
            values[channel] = self._load(blob["value"])
        return values

    def _pending_writes(self, thread_id: str, ns: str, checkpoint_id: str) -> list:
        writes = [
            w
            for _, w in self._docs.where_equal(WRITES, "thread_id", thread_id)
            if w["checkpoint_ns"] == ns and w["checkpoint_id"] == checkpoint_id
        ]
        writes.sort(key=lambda w: writes_sort_key(w["task_path"], w["task_id"], w["idx"]))
        return [(w["task_id"], w["channel"], self._load(w["value"])) for w in writes]

    def _tuple(self, doc: Doc) -> CheckpointTuple:
        thread_id, ns, checkpoint_id = doc["thread_id"], doc["checkpoint_ns"], doc["checkpoint_id"]
        checkpoint: Checkpoint = self._load(doc["checkpoint"])
        parent = doc.get("parent_checkpoint_id")
        return CheckpointTuple(
            config={
                "configurable": {
                    "thread_id": thread_id,
                    "checkpoint_ns": ns,
                    "checkpoint_id": checkpoint_id,
                }
            },
            checkpoint={
                **checkpoint,
                "channel_values": self._channel_values(
                    thread_id, ns, checkpoint["channel_versions"]
                ),
            },
            metadata=self._load(doc["metadata"]),
            pending_writes=self._pending_writes(thread_id, ns, checkpoint_id),
            parent_config=(
                {
                    "configurable": {
                        "thread_id": thread_id,
                        "checkpoint_ns": ns,
                        "checkpoint_id": parent,
                    }
                }
                if parent
                else None
            ),
        )

    # --- BaseCheckpointSaver ---------------------------------------------------------------

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        thread_id: str = config["configurable"]["thread_id"]
        ns: str = config["configurable"].get("checkpoint_ns", "")
        if checkpoint_id := get_checkpoint_id(config):
            doc = self._docs.get(CHECKPOINTS, _key(thread_id, ns, checkpoint_id))
        else:
            # Latest = the highest checkpoint id (LangGraph's ids sort by time), as InMemorySaver.
            docs = [
                d
                for _, d in self._docs.where_equal(CHECKPOINTS, "thread_id", thread_id)
                if d["checkpoint_ns"] == ns
            ]
            doc = max(docs, key=lambda d: d["checkpoint_id"], default=None)
        if doc is None:
            return None
        found = self._tuple(doc)
        if checkpoint_id:
            # InMemorySaver returns the caller's config unchanged when an id was given.
            found = found._replace(config=config)
        return found

    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        if config:
            thread_id = config["configurable"]["thread_id"]
            found = self._docs.where_equal(CHECKPOINTS, "thread_id", thread_id)
            config_ns = config["configurable"].get("checkpoint_ns")
            config_id = get_checkpoint_id(config)
        else:
            found, config_ns, config_id = self._docs.all(CHECKPOINTS), None, None
        before_id = get_checkpoint_id(before) if before else None
        docs = [d for _, d in found]
        # Newest first within a thread; threads and namespaces grouped as InMemorySaver does.
        docs.sort(key=lambda d: d["checkpoint_id"], reverse=True)
        docs.sort(
            key=lambda d: (d["thread_id"], d["checkpoint_ns"])
        )  # stable: ids stay newest-first
        for doc in docs:
            if config_ns is not None and doc["checkpoint_ns"] != config_ns:
                continue
            if config_id and doc["checkpoint_id"] != config_id:
                continue
            if before_id and doc["checkpoint_id"] >= before_id:
                continue
            if filter:
                metadata = self._load(doc["metadata"])
                if not all(metadata.get(k) == v for k, v in filter.items()):
                    continue
            if limit is not None:
                if limit <= 0:
                    return
                limit -= 1
            yield self._tuple(doc)

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        thread_id = config["configurable"]["thread_id"]
        ns = config["configurable"]["checkpoint_ns"]
        c = checkpoint.copy()
        values: dict[str, Any] = c.pop("channel_values")  # type: ignore[misc]
        # Every value is serialized (and size-checked) before the first write, so an oversized
        # one leaves nothing half-written for this checkpoint.
        dumped = {
            channel: (
                self._dump(values[channel], f"channel {channel!r}")
                if channel in values
                else {"type": "empty", "data": b""}
            )
            for channel in new_versions
        }
        for channel, version in new_versions.items():
            value = dumped[channel]
            self._docs.set(
                BLOBS,
                _key(thread_id, ns, channel, version),
                {"thread_id": thread_id, "value": value},
            )
        # The checkpoint document goes last: once it exists, its blobs already do.
        self._docs.set(
            CHECKPOINTS,
            _key(thread_id, ns, checkpoint["id"]),
            {
                "thread_id": thread_id,
                "checkpoint_ns": ns,
                "checkpoint_id": checkpoint["id"],
                "parent_checkpoint_id": config["configurable"].get("checkpoint_id"),
                "checkpoint": self._dump(c),
                "metadata": self._dump(get_checkpoint_metadata(config, metadata)),
            },
        )
        return {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": ns,
                "checkpoint_id": checkpoint["id"],
            }
        }

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        thread_id = config["configurable"]["thread_id"]
        ns = config["configurable"].get("checkpoint_ns", "")
        checkpoint_id = config["configurable"]["checkpoint_id"]
        # Size-check every value first, as in put: nothing half-written for this task.
        dumped = [self._dump(value, f"pending write to {channel!r}") for channel, value in writes]
        for idx, (channel, _value) in enumerate(writes):
            write_idx = WRITES_IDX_MAP.get(channel, idx)
            doc_id = _key(thread_id, ns, checkpoint_id, task_id, write_idx)
            # As InMemorySaver: a regular write (idx >= 0) is kept once; special ones (errors,
            # interrupts: negative idx) are replaced.
            if write_idx >= 0 and self._docs.get(WRITES, doc_id) is not None:
                continue
            self._docs.set(
                WRITES,
                doc_id,
                {
                    "thread_id": thread_id,
                    "checkpoint_ns": ns,
                    "checkpoint_id": checkpoint_id,
                    "task_id": task_id,
                    "idx": write_idx,
                    "channel": channel,
                    "value": dumped[idx],
                    "task_path": task_path,
                },
            )

    def delete_thread(self, thread_id: str) -> None:
        for collection in (WRITES, BLOBS, CHECKPOINTS):
            for doc_id, _ in list(self._docs.where_equal(collection, "thread_id", thread_id)):
                self._docs.delete(collection, doc_id)

    def get_next_version(self, current: str | None, channel: None) -> str:
        # Same version format as InMemorySaver: zero-padded counter + random tiebreak.
        if current is None:
            current_v = 0
        elif isinstance(current, int):
            current_v = current
        else:
            current_v = int(current.split(".")[0])
        return f"{current_v + 1:032}.{random.random():016}"  # noqa: S311 (not security)

    # --- async: the Firestore client is blocking, so run the sync methods in a thread -------

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        return await asyncio.to_thread(self.get_tuple, config)

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        items = await asyncio.to_thread(
            lambda: list(self.list(config, filter=filter, before=before, limit=limit))
        )
        for item in items:
            yield item

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        return await asyncio.to_thread(self.put, config, checkpoint, metadata, new_versions)

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        await asyncio.to_thread(self.put_writes, config, writes, task_id, task_path)

    async def adelete_thread(self, thread_id: str) -> None:
        await asyncio.to_thread(self.delete_thread, thread_id)
