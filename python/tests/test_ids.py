"""The identifier and timestamp helpers, against the spec's table and examples."""

import random
import time
import uuid

import pytest
from golden_bag import GOLDEN_BAG

from mekoria import ids
from mekoria.export import Export
from mekoria.models import Edge, Event, Person, Source, Tombstone, Version
from mekoria.values import instant, timestamp

CELL = "0193d5a0-0000-7000-8000-000000000001"
OTHER = "3c751b80-182d-5bf6-9388-5d6b35d3b992"


def named(namespace: str, name: str) -> str:
    return str(uuid.uuid5(uuid.UUID(namespace), name))


# The names are written out from the table of section 3.1.
@pytest.mark.parametrize(
    ("found", "namespace", "name"),
    [
        (ids.source_id(CELL, "fs", "share"), CELL, "source:fs:share"),
        (ids.document_id(OTHER, "営業/見積書.txt"), OTHER, "document:営業/見積書.txt"),
        (ids.version_id(OTHER, "2.0"), OTHER, "version:2.0"),
        (ids.person_id(OTHER, "email", "a@b.jp"), OTHER, "person:email:a@b.jp"),
        (ids.event_id(OTHER, "shared", "item-7"), OTHER, "event:shared:item-7"),
        (ids.embedded_id(CELL, OTHER), CELL, f"event:embedded:{OTHER}"),
        (
            ids.edge_id(CELL, "derived_from", OTHER, CELL, "same:order"),
            CELL,
            f"edge:derived_from:{OTHER}:{CELL}:same:order",
        ),
        (
            ids.tombstone_id(CELL, "key_deleted", OTHER),
            CELL,
            f"tombstone:key_deleted:{OTHER}",
        ),
        (ids.uuid5(CELL, "decision:a"), CELL, "decision:a"),
    ],
)
def test_ids_follow_the_table(found, namespace, name):
    assert found == named(namespace, name)


def test_ids_are_those_of_the_golden_bag():
    export, checked = Export(GOLDEN_BAG), set()
    for record in export.records():
        expected = None
        match record:
            case Source():
                expected = ids.source_id(record.cell_id, record.kind, record.account)
            case Version():
                expected = ids.version_id(record.document_id, record.native_id)
            case Person(source_id=str(source)):
                first = record.identifiers[0]
                expected = ids.person_id(source, first.scheme, first.value)
            case Event(action="embedded"):
                expected = ids.embedded_id(record.cell_id, record.target_id)
            case Edge() if record.decided_by.kind == "rule":
                last = record.subject_id, record.object_id, record.decided_by.rule
                expected = ids.edge_id(record.cell_id, record.relation, *last)
            case Tombstone() if record.policy.kind == "retention":
                target = record.target_id
                expected = ids.tombstone_id(record.cell_id, record.method, target)
        if expected is not None:
            assert record.id == expected
            checked.add(record.type)
        elif record.type == "document":
            assert record.id == ids.document_id(record.source_id, record.native_id)
            checked.add(record.type)
    assert checked == {
        *("source", "document", "version", "person", "event", "edge", "tombstone")
    }
    # An Event read from a source: the key is known to the connector only.
    from_source = [e for e in export.records(Event) if e.source_id is not None]
    assert from_source


def test_a_namespace_is_a_uuid():
    with pytest.raises(ValueError):
        ids.source_id("not a uuid", "fs", "share")


def test_uuid7():
    before = time.time_ns() // 10**6
    found = [uuid.UUID(ids.uuid7()) for _ in range(200)]
    after = time.time_ns() // 10**6
    assert len(set(found)) == 200
    for one in found:
        assert str(one) == str(one).lower()
        assert one.version == 7 and one.variant == uuid.RFC_4122
        assert before <= one.int >> 80 <= after


@pytest.mark.parametrize(
    ("unix_ns", "offset", "text"),
    [
        (0, 0, "1970-01-01T00:00:00Z"),
        (1, 0, "1970-01-01T00:00:00.000000001Z"),
        (1_500_000_000, 0, "1970-01-01T00:00:01.5Z"),
        (-1, 0, "1969-12-31T23:59:59.999999999Z"),
        (1_793_952_151_120_000_000, 540, "2026-11-06T17:02:31.12+09:00"),
        (0, -330, "1969-12-31T18:30:00-05:30"),
        (0, 1439, "1970-01-01T23:59:00+23:59"),
        (951_782_400 * 10**9, 0, "2000-02-29T00:00:00Z"),
    ],
)
def test_timestamps(unix_ns, offset, text):
    assert timestamp(unix_ns, offset) == text


def test_timestamps_name_the_instant_and_models_take_them():
    rng = random.Random(3)
    epoch = instant("1970-01-01T00:00:00Z")
    source = next(Export(GOLDEN_BAG).records(Source))
    for _ in range(2000):
        unix_ns = rng.randrange(-(10**19), 2 * 10**20)
        text = timestamp(unix_ns, rng.randrange(-1439, 1440))
        assert instant(text) - epoch == unix_ns, text
        changed = {**source.to_dict(), "occurred_at": text, "recorded_at": text}
        assert Source.model_validate(changed).recorded_at == text


@pytest.mark.parametrize(
    ("unix_ns", "offset"),
    [(0, 1440), (0, -1440), (-(10**20), 0), (3 * 10**20, 0)],
)
def test_times_that_have_no_timestamp(unix_ns, offset):
    with pytest.raises(ValueError):
        timestamp(unix_ns, offset)


@pytest.mark.parametrize(
    ("unix_ns", "offset"),
    [(1.5e18, 0), (0.0, 0), (True, 0), (0, True), (0, 540.0), ("0", 0), (None, 0)],
)
def test_a_time_is_an_int(unix_ns, offset):
    with pytest.raises(TypeError, match="not an int"):
        timestamp(unix_ns, offset)


def test_the_public_names():
    assert "id_name" not in ids.__all__
    assert sorted(ids.__all__) == sorted(
        name
        for name in vars(ids)
        if (name.endswith("_id") or name.startswith("uuid")) and name != "uuid"
    )
