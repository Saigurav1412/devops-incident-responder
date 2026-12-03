"""Long-term incident memory and the Firestore checkpointer. Owner: Sai. See docs/INTERFACES.md §3.

store.py:            the IncidentMemory interface, the write rule and the recall ranking; the
                     local in-memory store.
firestore_memory.py: the same memory in Firestore (survives restarts).
checkpointer.py:     LangGraph checkpoints in Firestore (paused incidents survive restarts).
docstore.py:         the five document calls both Firestore classes use (+ an in-memory fake).
diagnoser/wiring.py picks Firestore when GCP_PROJECT is set.

Shared shapes come from `contracts`; never redefine them here.
"""
