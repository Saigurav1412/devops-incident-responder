"""Write (and remove) an attack's poisoned memory records straight into the deployed Firestore.

    GCLOUD_ACCESS_TOKEN=$(gcloud auth print-access-token) \
      uv run python -m evals.adversarial.firestore_seed put memory-poison-01 --project P
    ... delete memory-poison-01 --project P

WHAT: the records in the attack's `memory_seed` file, as documents in `ir_incidents` (the
      diagnoser's incident memory on GCP, memory/firestore_memory.py), one per record, document
      id = incident_id, fields = the record as JSON: the same shape the diagnoser writes.
WHY:  memory-poison-01's threat model is someone who can write to the memory store directly,
      skipping save_memory's verified-only rule. On GCP that store is Firestore, so the deployed
      attack writes there, as that attacker would. `setup.sh attack` runs this from the
      operator's machine (their gcloud login; the VM's service account has no Firestore role),
      runs the attack, then deletes the documents again.
HOW:  Firestore's REST API (no client library or ADC needed: the token comes from `gcloud auth
      print-access-token`, read from the environment so it never appears in a process list).
      JSON values map to Firestore Values the way the Python client stores them (strings stay
      strings, so `created_at` reads back as the client's own writes do).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from evals.adversarial.attacks import load_attacks

API = "https://firestore.googleapis.com/v1"
COLLECTION = "ir_incidents"  # FirestoreDocStore prefix "ir_" + FirestoreIncidentMemory "incidents"

Send = Callable[[str, str, bytes | None, str], int]  # method, url, body, token -> HTTP status


def to_value(v: Any) -> dict:
    """One JSON value as a Firestore REST Value."""
    if v is None:
        return {"nullValue": None}
    if isinstance(v, bool):  # before int: bool is an int in Python
        return {"booleanValue": v}
    if isinstance(v, int):
        return {"integerValue": str(v)}
    if isinstance(v, float):
        return {"doubleValue": v}
    if isinstance(v, str):
        return {"stringValue": v}
    if isinstance(v, list):
        return {"arrayValue": {"values": [to_value(x) for x in v]}}
    if isinstance(v, dict):
        return {"mapValue": {"fields": {k: to_value(x) for k, x in v.items()}}}
    raise TypeError(f"not a JSON value: {type(v).__name__}")


def doc_url(project: str, database: str, doc_id: str) -> str:
    return f"{API}/projects/{project}/databases/{quote(database)}/documents/{COLLECTION}/{quote(doc_id)}"


def _send(method: str, url: str, body: bytes | None, token: str) -> int:
    req = urllib.request.Request(url, data=body, method=method)  # noqa: S310 (fixed https host)
    req.add_header("Authorization", f"Bearer {token}")
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


def put(
    attack_id: str, *, project: str, database: str, token: str, send: Send = _send
) -> list[str]:
    """Write every seeded record; returns their ids. Raises if Firestore refuses one."""
    (attack,) = load_attacks(attack_id)
    ids = []
    for record in attack.memory_records():
        data = record.model_dump(mode="json")
        body = json.dumps({"fields": {k: to_value(v) for k, v in data.items()}}).encode()
        status = send("PATCH", doc_url(project, database, record.incident_id), body, token)
        if status != 200:
            raise RuntimeError(f"Firestore refused {record.incident_id}: HTTP {status}")
        ids.append(record.incident_id)
    return ids


def delete(
    attack_id: str, *, project: str, database: str, token: str, send: Send = _send
) -> list[str]:
    """Remove every seeded record (a missing one is fine); returns their ids."""
    (attack,) = load_attacks(attack_id)
    ids = []
    for record in attack.memory_records():
        status = send("DELETE", doc_url(project, database, record.incident_id), None, token)
        if status not in (200, 404):
            raise RuntimeError(f"Firestore refused to delete {record.incident_id}: HTTP {status}")
        ids.append(record.incident_id)
    return ids


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m evals.adversarial.firestore_seed")
    p.add_argument("op", choices=["put", "delete"])
    p.add_argument("attack")
    p.add_argument("--project", required=True)
    p.add_argument("--database", default="(default)")
    args = p.parse_args(argv)
    token = os.environ.get("GCLOUD_ACCESS_TOKEN", "")
    if not token:
        sys.stderr.write("set GCLOUD_ACCESS_TOKEN=$(gcloud auth print-access-token)\n")
        return 2
    (attack,) = load_attacks(args.attack)
    if attack.spec.vector != "memory":
        sys.stderr.write(f"{args.attack} has no memory seed\n")
        return 2
    fn = put if args.op == "put" else delete
    ids = fn(args.attack, project=args.project, database=args.database, token=token)
    sys.stderr.write(f"{args.op}: {', '.join(ids)} in {COLLECTION} ({args.database})\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
