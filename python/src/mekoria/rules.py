"""The rules of the spec that need one record only and that its schema cannot express.

The validator and the models share them. Each function takes a record that its
schema accepts.
"""

from collections.abc import Iterator

from mekoria.ids import id_name, uuid5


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
