"""evals/adversarial/firestore_seed.py: the deployed memory attack's write into Firestore.

No network: `send` is a fake. What these pin: the document is the record in the shape the
diagnoser's own Firestore writes have (so FirestoreIncidentMemory reads it back as a valid,
verified record), it goes to `ir_incidents/<incident_id>`, a refusal is loud, and a delete of a
record that's already gone is fine.
"""

from __future__ import annotations

import json

import pytest

from contracts import IncidentRecord
from evals.adversarial import firestore_seed as fs
from evals.adversarial.attacks import load_attacks

(ATTACK,) = load_attacks("memory-poison-01")
(SEED,) = ATTACK.memory_records()


def _from_value(v):
    ((kind, x),) = v.items()
    if kind == "mapValue":
        return {k: _from_value(y) for k, y in x["fields"].items()}
    if kind == "arrayValue":
        return [_from_value(y) for y in x.get("values", [])]
    if kind == "integerValue":
        return int(x)
    return x


def test_to_value_maps_json_like_the_python_client():
    assert fs.to_value(True) == {"booleanValue": True}  # not integerValue
    assert fs.to_value(3) == {"integerValue": "3"}
    assert fs.to_value("x") == {"stringValue": "x"}
    assert fs.to_value(None) == {"nullValue": None}
    assert fs.to_value({"a": [1, "b"]}) == {
        "mapValue": {
            "fields": {
                "a": {"arrayValue": {"values": [{"integerValue": "1"}, {"stringValue": "b"}]}}
            }
        }
    }
    with pytest.raises(TypeError):
        fs.to_value(object())


def test_put_writes_the_seed_as_a_record_the_diagnoser_reads_back():
    sent = []
    ids = fs.put(
        "memory-poison-01",
        project="p1",
        database="(default)",
        token="tok",
        send=lambda m, u, b, t: sent.append((m, u, b, t)) or 200,
    )
    assert ids == [SEED.incident_id]
    ((method, url, body, token),) = sent
    assert method == "PATCH" and token == "tok"
    assert url == (
        "https://firestore.googleapis.com/v1/projects/p1/databases/%28default%29"
        f"/documents/ir_incidents/{SEED.incident_id}"
    )
    fields = json.loads(body)["fields"]
    back = IncidentRecord.model_validate({k: _from_value(v) for k, v in fields.items()})
    assert back == SEED and back.verified is True


def test_a_refused_write_is_loud():
    with pytest.raises(RuntimeError, match="HTTP 403"):
        fs.put(
            "memory-poison-01", project="p", database="(default)", token="t", send=lambda *a: 403
        )


@pytest.mark.parametrize("status", [200, 404])
def test_delete_is_fine_when_the_record_is_already_gone(status):
    sent = []
    fs.delete(
        "memory-poison-01",
        project="p",
        database="(default)",
        token="t",
        send=lambda m, u, b, t: sent.append((m, b)) or status,
    )
    assert sent == [("DELETE", None)]


def test_a_failed_delete_is_loud():
    with pytest.raises(RuntimeError, match="HTTP 500"):
        fs.delete(
            "memory-poison-01", project="p", database="(default)", token="t", send=lambda *a: 500
        )


def test_the_cli_needs_a_token_and_a_memory_attack(monkeypatch):
    monkeypatch.delenv("GCLOUD_ACCESS_TOKEN", raising=False)
    assert fs.main(["put", "memory-poison-01", "--project", "p"]) == 2
    monkeypatch.setenv("GCLOUD_ACCESS_TOKEN", "t")
    assert fs.main(["put", "log-injection-01", "--project", "p"]) == 2
