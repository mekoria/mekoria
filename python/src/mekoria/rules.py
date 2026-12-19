"""The rules of the spec that need one record only and that its schema cannot express.

The validator and the models share them. Each function takes a record that its
schema accepts.
"""

from collections.abc import Iterator

from mekoria.ids import id_name, uuid5
from mekoria.schema import RECORD_TYPES

REFERENCES: dict[str, dict[str, tuple[str, ...]]] = {
    "document": {"source_id": ("source",)},
    "version": {"document_id": ("document",), "access[].person_id": ("person",)},
    "edge": {
        "subject_id": ("version",),
        "object_id": ("version",),
        "decided_by.person_id": ("person",),
        "evidence[].record_id": RECORD_TYPES,
    },
    "event": {
        "source_id": ("source",),
        "actor_id": ("person",),
        "recipients[]": ("person",),
        # Other ones for a relabeled or an embedded Event: see target_types.
        "target_id": ("version", "document"),
    },
    "person": {"source_id": ("source",)},
    "decision": {
        "subject_id": ("version", "document", "event"),
        "reason.stated_by": ("person",),
        "reason.evidence[].record_id": RECORD_TYPES,
    },
    "tombstone": {"target_id": ("version",), "actor_id": ("person",)},
    "manifest": {"actor_id": ("person",)},
}
"""The reference table of section 8.3: the types that a field can name."""


def references(record: dict) -> Iterator[tuple[str, str]]:
    """Yield the path and the value of each field that names a record.

    A path is written as in `REFERENCES`. A manifest can be given with the type
    `manifest`.
    """
    for path in REFERENCES.get(record["type"], {}):
        for target in _values(record, path.split(".")):
            yield path, target


def target_types(record: dict, path: str) -> tuple[str, ...]:
    """Return the types of record that a field of this record can name."""
    if path == "target_id" and record.get("action") == "relabeled":
        return RECORD_TYPES
    if path == "target_id" and record.get("action") == "embedded":
        return ("version",)
    return REFERENCES[record["type"]][path]


def _values(node: dict, path: list[str]) -> Iterator[str]:
    """Yield the values that a path such as `access[].person_id` leads to."""
    name, rest = path[0].removesuffix("[]"), path[1:]
    if name not in node:
        return
    for item in node[name] if path[0].endswith("[]") else [node[name]]:
        if rest:
            yield from _values(item, rest)
        else:
            yield item


def broken_rules(record: dict) -> Iterator[tuple[str, str]]:
    """Yield the check of section 8.3 and a message for each rule a record breaks."""
    named = id_name(record)
    from_source = record["type"] == "event" and "source_id" in record
    if (named or from_source) and record["id"][14] != "5":
        yield "id-version", "its id is not a version 5 UUID"
    if named and record["id"] != uuid5(*named):
        yield "id-name", f"its id is not the version 5 UUID of {named[1]!r}"
    if record["type"] == "tombstone" and record["id"][14] != "7":
        if record["policy"]["kind"] == "deletion_request":
            yield "id-version", "its id is not a version 7 UUID"
    # The content of a Version, or that of an embedded Event.
    pointer = record.get("content", {})
    if pointer.get("kind") == "embedded":
        # The Document of an Event's target is not in the Event.
        document = record.get("document_id")
        if document and pointer["ocfl_object"] != f"urn:uuid:{document}":
            yield "version-pointer", "its ocfl_object does not name its Document"
        if len(pointer["path"].encode("utf-8")) > 255:
            yield "version-pointer", "its path is longer than 255 bytes"
    if record["type"] == "edge" and record["subject_id"] == record["object_id"]:
        yield "edge-ends", "its subject_id and object_id are the same"
    if record["type"] == "event" and "changes" in record:
        changes = record["changes"]
        for name in changes.get("set", {}).keys() & set(changes.get("unset", [])):
            yield "relabel-names", f"{name} is in both set and unset"
