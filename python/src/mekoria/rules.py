"""Rules of the spec that no schema can express, and that several parts need.

The validator, the models and the store of a cell share them. `broken_rules` needs one
record only. `broken_labels` and `broken_destruction` also need the record that an Event
or a Tombstone targets. Each function takes records that their schemas accept.
"""

from collections.abc import Iterator

from mekoria.ids import id_name, uuid5
from mekoria.schema import RECORD_TYPES
from mekoria.values import instant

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


def can_be_held(record: dict) -> bool:
    """Tell whether a record can have the label `hold` (section 3.4)."""
    return record["type"] in ("version", "document")


def can_be_withdrawn(record: dict) -> bool:
    """Tell whether a `relabeled` Event can give a record the label `withdrawn`
    (section 3.4)."""
    if record["type"] == "event":
        return record["action"] not in ("relabeled", "embedded")
    return record["type"] in ("edge", "decision")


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
    if record["type"] == "edge" and record["subject_id"] == record["object_id"]:
        yield "edge-ends", "its subject_id and object_id are the same"
    if record["type"] == "event" and "changes" in record:
        changes = record["changes"]
        for name in changes.get("set", {}).keys() & set(changes.get("unset", [])):
            yield "relabel-names", f"{name} is in both set and unset"


def broken_labels(event: dict, target: dict) -> Iterator[tuple[str, str]]:
    """Yield the check of section 8.3 and a message for each label that a `relabeled`
    Event gives its target, and that the target cannot have (section 4.5).

    target needs only its `type`, and its `action` if it is an Event.
    """
    given = event["changes"].get("set", {})
    kind = f"a record of type {target['type']}"
    if "action" in target:
        kind = f"{kind} with the action {target['action']}"
    if "hold" in given and not can_be_held(target):
        yield "relabel-target", f"it gives a hold to {kind}"
    if "withdrawn" in given and not can_be_withdrawn(target):
        yield "relabel-target", f"it withdraws {kind}"


def broken_destruction(
    tombstone: dict, target: dict, labels: dict, document_labels: dict | None
) -> Iterator[tuple[str, str]]:
    """Yield the check of section 8.3 and a message for each rule on holds and retention
    that a Tombstone breaks (section 4.8).

    target is the Version. labels has its effective labels at the position of the
    Tombstone, and document_labels has those of its Document. If a validator does not
    have the Document, it gives None, and no hold of the Document is found. Whoever
    destroys the content must not give None.
    """
    name = f"the version {target['id']}"
    document = f"the document {target['document_id']}"
    for held, found in ((name, labels), (document, document_labels or {})):
        if "hold" in found:
            yield "tombstone-hold", f"{held} has a hold, {_short(found['hold'][0])}"

    policy = tombstone["policy"]
    if policy["kind"] != "retention":
        return
    retention = labels.get("retention")
    if retention is None:
        yield "tombstone-policy", f"{name} has no retention label"
        return
    if retention["policy"] != policy["reference"]:
        message = f"the policy is {_short(policy['reference'])}, and {name} has"
        yield "tombstone-policy", f"{message} {_short(retention['policy'])}"
    until = retention.get("delete_after")
    if until and instant(tombstone["occurred_at"]) < instant(until):
        yield "tombstone-early", f"the retention of {name} ends at {until}"


def _short(text: str) -> str:
    """Return a text from a record for a message. It can be long."""
    return repr(text if len(text) <= 100 else f"{text[:100]}…")
