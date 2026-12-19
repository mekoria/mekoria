"""Drafts of records for the tests, and the check of a whole store."""

from pathlib import Path
from typing import Any

from conftest import CELL

from mekoria import ids
from mekoria.export import write_export
from mekoria.models import (
    Connector,
    Decision,
    Document,
    Edge,
    Event,
    Fingerprint,
    Person,
    Record,
    Source,
    Tombstone,
    Version,
)
from mekoria.sdk import Draft
from mekoria.validate import validate
from mekoria.values import sha512, timestamp
from mekoria_core import Store

LONG_AGO = "2020-01-01T00:00:00Z"


def source(cell: str, account: str = "share") -> Draft:
    fields = {"kind": "fs", "account": account}
    fields["connector"] = Connector(name="test", version="1")
    return Draft(Source, ids.source_id(cell, "fs", account), fields)


def document(source: Draft, name: str = "a.txt") -> Draft:
    fields = {"source_id": source.id, "native_id": name, "occurred_at": LONG_AGO}
    return Draft(Document, ids.document_id(source.id, name), fields)


def version(document: Draft, name: str = "1", data: bytes = b"", **more: Any) -> Draft:
    fields = {"document_id": document.id, "native_id": name, "location": "/"}
    fields |= {"content": Fingerprint(digest=sha512(data)), "occurred_at": LONG_AGO}
    return Draft(Version, ids.version_id(document.id, name), fields | more)


def person(source: Draft, value: str = "a@example.com") -> Draft:
    fields = {
        "source_id": source.id,
        "display_name": value,
        "identifiers": [{"scheme": "email", "value": value}],
    }
    return Draft(Person, ids.person_id(source.id, "email", value), fields)


def event(actor: Draft, target: Draft, action: str = "approved", **more: Any) -> Draft:
    fields = {"action": action, "actor_id": actor.id, "target_id": target.id}
    return Draft(Event, ids.uuid7(), fields | more)


def relabel(actor: Draft, target: Draft, **changes: Any) -> Draft:
    return event(actor, target, "relabeled", changes=changes)


def edge(cell: str, subject: Draft, object: Draft, evidence: list[Draft]) -> Draft:
    ends = ("derived_from", subject.id, object.id)
    fields = {
        "relation": "derived_from",
        "subject_id": subject.id,
        "object_id": object.id,
        "decided_by": {"kind": "rule", "rule": "name", "rule_version": "1"},
        "evidence": [{"record_id": one.id} for one in evidence],
    }
    return Draft(Edge, ids.edge_id(cell, *ends, "name"), fields)


def decision(person: Draft, subject: Draft) -> Draft:
    reason = {"kind": "stated", "text": "Cheaper.", "stated_by": person.id}
    fields = {"subject_id": subject.id, "statement": "Send it.", "reason": reason}
    return Draft(Decision, ids.uuid7(), fields)


def tombstone(actor: Draft, target: Draft) -> Draft:
    fields = {"target_id": target.id, "method": "key_deleted", "actor_id": actor.id}
    fields["policy"] = {"kind": "deletion_request"}
    return Draft(Tombstone, ids.uuid7(), fields)


def scene(*, people: int = 1) -> list[Draft]:
    """A Source, its people, a Document and a Version, of the cell of the tests."""
    share = source(CELL)
    found = [person(share, f"{number}@example.com") for number in range(people)]
    return [share, *found, document(share), version(document(share))]


def check_store(store: Store, directory: Path) -> list[Record]:
    """Validate an export of every record, and return the records."""
    records = list(store.records())
    assert [record.seq for record in records] == list(range(len(records)))
    path = directory / ids.uuid7()
    last = records[-1].recorded_at if records else timestamp(0)
    write_export(
        path, records, created_at=last, content=None, cell_id=store.cell_id, check=False
    )
    report = validate([path])
    assert report.result == "valid", report.failed
    return records
