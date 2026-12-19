"""The identifiers of spec section 3.1.

A record made by software has a version 5 UUID, which is the same each time the
software reads the same thing. Each function below gives the one of a row of the
table in that section. A record made by a person has a version 7 UUID, which
`uuid7` makes.
"""

import secrets
import time
import uuid

# Without id_name, which is there for the package's own checks.
__all__ = [
    "document_id",
    "edge_id",
    "embedded_id",
    "event_id",
    "person_id",
    "source_id",
    "tombstone_id",
    "uuid5",
    "uuid7",
    "version_id",
]

_Name = tuple[str, str]
"""The namespace and the name of a version 5 UUID."""


def uuid5(namespace: str, name: str) -> str:
    """Return the version 5 UUID of a name in a namespace, which is a UUID."""
    return str(uuid.uuid5(uuid.UUID(namespace), name))


def uuid7() -> str:
    """Return a new version 7 UUID: the time in milliseconds, then random bits."""
    value = time.time_ns() // 10**6 << 80 | secrets.randbits(80)
    value = value & ~(0xF << 76) | 7 << 76
    value = value & ~(0b11 << 62) | 0b10 << 62
    return str(uuid.UUID(int=value))


def _source(cell_id: str, kind: str, account: str) -> _Name:
    return cell_id, f"source:{kind}:{account}"


def _document(source_id: str, native_id: str) -> _Name:
    return source_id, f"document:{native_id}"


def _version(document_id: str, native_id: str) -> _Name:
    return document_id, f"version:{native_id}"


def _person(source_id: str, scheme: str, value: str) -> _Name:
    return source_id, f"person:{scheme}:{value}"


def _event(source_id: str, action: str, key: str) -> _Name:
    return source_id, f"event:{action}:{key}"


def _embedded(cell_id: str, target_id: str) -> _Name:
    return cell_id, f"event:embedded:{target_id}"


def _edge(
    cell_id: str, relation: str, subject_id: str, object_id: str, rule: str
) -> _Name:
    return cell_id, f"edge:{relation}:{subject_id}:{object_id}:{rule}"


def _tombstone(cell_id: str, method: str, target_id: str) -> _Name:
    return cell_id, f"tombstone:{method}:{target_id}"


def source_id(cell_id: str, kind: str, account: str) -> str:
    """Return the id of a Source."""
    return uuid5(*_source(cell_id, kind, account))


def document_id(source_id: str, native_id: str) -> str:
    """Return the id of a Document."""
    return uuid5(*_document(source_id, native_id))


def version_id(document_id: str, native_id: str) -> str:
    """Return the id of a Version. The namespace is its Document."""
    return uuid5(*_version(document_id, native_id))


def person_id(source_id: str, scheme: str, value: str) -> str:
    """Return the id of a Person read from a source, from its first identifier."""
    return uuid5(*_person(source_id, scheme, value))


def event_id(source_id: str, action: str, key: str) -> str:
    """Return the id of an Event read from a source.

    key tells the Event from the others of the action in the source. The
    connector documents what it is.
    """
    return uuid5(*_event(source_id, action, key))


def embedded_id(cell_id: str, target_id: str) -> str:
    """Return the id of the `embedded` Event of a Version."""
    return uuid5(*_embedded(cell_id, target_id))


def edge_id(
    cell_id: str, relation: str, subject_id: str, object_id: str, rule: str
) -> str:
    """Return the id of an Edge that a rule decided. rule is the name of the rule."""
    return uuid5(*_edge(cell_id, relation, subject_id, object_id, rule))


def tombstone_id(cell_id: str, method: str, target_id: str) -> str:
    """Return the id of a Tombstone that a retention job writes."""
    return uuid5(*_tombstone(cell_id, method, target_id))


def id_name(record: dict) -> tuple[str, str] | None:
    """Return the namespace and the name that section 3.1 gives the id of a
    record that its schema accepts, or None if the id has no name to check.

    The validator and the models use this. It is not a part of the public
    interface, and it can change in any release. The key of an Event read from a
    source is not in the record, so its id has none.
    """
    match record["type"]:
        case "source":
            return _source(record["cell_id"], record["kind"], record["account"])
        case "document":
            return _document(record["source_id"], record["native_id"])
        case "version":
            return _version(record["document_id"], record["native_id"])
        case "person" if "source_id" in record:
            first = record["identifiers"][0]
            return _person(record["source_id"], first["scheme"], first["value"])
        case "event" if record["action"] == "embedded":
            return _embedded(record["cell_id"], record["target_id"])
        case "edge" if record["decided_by"]["kind"] == "rule":
            ends = record["subject_id"], record["object_id"]
            rule = record["decided_by"]["rule"]
            return _edge(record["cell_id"], record["relation"], *ends, rule)
        case "tombstone" if (
            record["policy"]["kind"] == "retention" and record["id"][14] == "5"
        ):
            return _tombstone(record["cell_id"], record["method"], record["target_id"])
    return None
