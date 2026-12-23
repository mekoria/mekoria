"""A connector of the SDK writes into the store what it found."""

import os
import threading
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from conftest import CELL, conninfo
from drafts import LONG_AGO, check_store

from mekoria import ids
from mekoria.models import Fingerprint, Identifier, Version
from mekoria.sdk import (
    Connector,
    FoundEvent,
    FoundPerson,
    FoundVersion,
    make_drafts,
)
from mekoria.sdk.fs import FsConnector
from mekoria.values import sha512
from mekoria_core import Store

SOURCE = ids.source_id(CELL, "fixed", "a")


class Fixed(Connector):
    """Gives what a test put in `found`, and keeps the cursors it got."""

    kind = "fixed"
    name = "test"
    version = "1"

    def __init__(self, account: str = "a") -> None:
        super().__init__(account)
        self.found: Any = []
        self.cursor: Any = None
        self.got: list[Any] = []

    def sync(self, cursor: Any) -> tuple[Any, Any]:
        self.got.append(cursor)
        return self.found, self.cursor


def found(document: str = "a.txt", version: str = "1", **more: Any) -> FoundVersion:
    fields = {"location": "/", "occurred_at": LONG_AGO, "content": b"a"}
    return FoundVersion(document=document, version=version, **(fields | more))


def someone(address: str) -> FoundPerson:
    identifier = Identifier(scheme="email", value=address)
    return FoundPerson(name=address, identifiers=(identifier,))


def sent(*recipients: str, key: str = "sent") -> FoundEvent:
    """What the owner of a mailbox did with a version."""
    return FoundEvent(
        action="sent_external",
        key=key,
        actor=someone("owner@example.co.jp"),
        occurred_at=LONG_AGO,
        recipients=tuple(map(someone, recipients)),
    )


def kinds(store: Store) -> list[str]:
    return [record.type for record in store.records()]


def test_a_folder(store, tmp_path):
    folder = tmp_path / "folder"
    folder.mkdir()
    (folder / "見積書_v3.csv").write_bytes(b"1,2\n")
    (folder / "b.txt").write_bytes(b"b")
    connector = FsConnector(folder, account="share")

    assert store.run(connector).written == 5
    assert store.run(connector).written == 0
    (folder / "b.txt").write_bytes(b"changed")
    assert store.run(connector).written == 1

    check_store(store, tmp_path)
    versions = [one for one in store.records() if isinstance(one, Version)]
    assert [(one.filename, one.content) for one in versions] == [
        ("b.txt", Fingerprint(digest=sha512(b"b"))),
        ("見積書_v3.csv", Fingerprint(digest=sha512(b"1,2\n"))),
        ("b.txt", Fingerprint(digest=sha512(b"changed"))),
    ]


def test_the_records_are_those_of_the_sdk(store, tmp_path):
    """A connector writes the same into a store as into a directory of exports."""
    folder = tmp_path / "folder"
    (folder / "sub").mkdir(parents=True)
    for name in ("a.txt", "b.txt", "sub/a.txt"):
        (folder / name).write_text(name)
    events = Fixed()
    events.found = [
        found("a", events=(sent("x@example.com", "y@example.com"),)),
        found("b", events=(sent("y@example.com"), sent("z@example.com", key="2"))),
    ]

    def without(record: Any, *names: str) -> dict:
        body = record.to_dict()
        is_source = body["type"] == "source"
        names += ("recorded_at", "salt", *(["occurred_at"] if is_source else []))
        return {name: body[name] for name in body if name not in names}

    exported = []
    for connector in (FsConnector(folder, account="share"), events):
        store.run(connector)
        export = connector.run(tmp_path / "exports", cell_id=CELL).export
        exported += export.records()

    ours = [without(record, "content") for record in store.records()]
    theirs = sorted(
        (without(record, "content") for record in exported),
        key=lambda body: body["seq"],
    )
    assert ours == theirs
    # A Source and 3 files, and then a Source, 2 files, 4 people and 3 events.
    assert len(ours) == 7 + 12


def test_a_new_event_about_a_version_that_the_cell_has(store, tmp_path):
    connector = Fixed()
    connector.found = [found(events=(sent("x@example.com"),))]
    assert store.run(connector).written == 6
    assert store.run(connector).written == 0

    more = sent("x@example.com", "y@example.com", key="2")
    # Its content is not read again.
    connector.found = [found(content=tmp_path / "gone", events=(more,))]
    result = store.run(connector)

    assert (result.written, result.skipped) == (2, ())
    [*_, person, event] = check_store(store, tmp_path)
    assert (person.type, event.type) == ("person", "event")
    [_, last] = store.events(ids.version_id(ids.document_id(SOURCE, "a.txt"), "1"))
    assert last == event


def test_a_source_with_nothing(store, tmp_path):
    assert store.run(Fixed()).written == 1
    assert kinds(store) == ["source"]
    assert store.run(Fixed()).written == 0
    check_store(store, tmp_path)


def test_the_cursor_of_each_account(store, app):
    one, two = Fixed("one"), Fixed("two")
    cursors = [{"page": [1, None, "é\x00"]}, 1.5, None, "last"]
    for number, cursor in enumerate(cursors):
        one.cursor, two.cursor = cursor, number
        store.run(one)
        store.run(two)
    with Store(app) as other:
        other.run(one)

    assert one.got == [None, *cursors]
    assert two.got == [None, 0, 1, 2]


def test_a_cursor_that_is_no_json_value(store):
    connector = Fixed()
    connector.cursor = (1, 2)
    with pytest.raises(TypeError, match="the cursor is not a JSON value"):
        store.run(connector)
    assert store.size() == 0


def test_a_version_that_cannot_be_read(store, tmp_path):
    missing = tmp_path / "missing"
    connector = Fixed()
    connector.cursor = 1
    connector.found = [found("a", content=missing), found("b"), found("b", "2")]

    result = store.run(connector)

    assert result.written == 4
    assert [(one.found.document, type(one.error)) for one in result.skipped] == [
        ("a", FileNotFoundError)
    ]
    missing.write_bytes(b"now it is there")
    assert store.run(connector).written == 2
    store.run(connector)
    assert connector.got == [None, None, 1]
    check_store(store, tmp_path)


def test_a_version_is_read_once(store):
    reads = []

    def content():
        reads.append(1)
        return open(os.devnull, "rb")

    connector = Fixed()
    connector.found = [found(content=content), found(content=content)]
    store.run(connector)
    store.run(connector)

    assert reads == [1]


def test_a_run_that_fails_keeps_what_it_wrote(store, tmp_path, monkeypatch):
    monkeypatch.setattr("mekoria_core.store._BATCH", 4)

    def some():
        for number in range(5):
            yield found(f"{number}.txt")
        raise ConnectionError("the source is gone")

    connector = Fixed()
    connector.cursor = 1
    connector.found = some()
    with pytest.raises(ConnectionError):
        store.run(connector)
    # A Source, and a Document and a Version for each file. A batch has 4, and one
    # more if the last one would be a Document without its Version.
    assert kinds(store) == ["source"] + ["document", "version"] * 4
    assert len({record.recorded_at for record in store.records()}) == 2
    check_store(store, tmp_path)

    # The last file has changed, and its first version was never written.
    connector.found = [found(f"{number}.txt") for number in range(4)]
    connector.found.append(found("4.txt", "2", occurred_at="2026-01-01T00:00:00Z"))
    assert store.run(connector).written == 2
    assert connector.got == [None, None]
    records = check_store(store, tmp_path)
    assert [one.occurred_at for one in records[-2:]] == ["2026-01-01T00:00:00Z"] * 2


def test_the_cursor_is_saved_after_the_last_record(store):
    connector = Fixed()
    connector.cursor = 1
    connector.found = [found("a"), found("b", location=None)]
    with pytest.raises(ValueError, match="location"):
        store.run(connector)
    assert store.size() == 0

    connector.found = [found("a"), found("b")]
    assert store.run(connector).written == 5
    store.run(connector)
    assert connector.got == [None, None, 1]


def test_sync_changes_the_account(store):
    """The run goes on with the account that it started with."""

    class Renaming(Fixed):
        def sync(self, cursor: Any) -> tuple[Any, Any]:
            self.account = "the name that the server gives"
            return super().sync(cursor)

    connector = Renaming("a")
    connector.found = [found("a.txt")]
    with pytest.raises(ValueError, match="version 5 UUID"):
        store.run(connector)
    assert store.size() == 0

    same = Fixed("a")
    same.found = [found("a.txt")]
    store.run(same)
    again = Renaming("a")
    again.found = [found("a.txt")]
    assert store.run(again).written == 0


def test_a_source_has_one_run_at_a_time(store, app, monkeypatch):
    monkeypatch.setattr("mekoria_core.store._PATIENCE", 0)

    class During(Fixed):
        def sync(self, cursor: Any) -> tuple[Any, Any]:
            with Store(app) as other:
                for one in (other, store):
                    with pytest.raises(RuntimeError, match="another run of the Source"):
                        one.run(Fixed())
                # Another Source can have a run meanwhile.
                assert other.run(Fixed("b")).written == 1
                assert store.run(Fixed("c")).written == 1
            return super().sync(cursor)

    connector = During()
    connector.found = [found("a")]
    assert store.run(connector).written == 3
    broken = Fixed()
    broken.cursor = (1, 2)
    with pytest.raises(TypeError, match="not a JSON value"):
        store.run(broken)
    # Both have ended.
    with Store(app) as other:
        assert other.run(Fixed()).written == 0
    assert connector.got == [None]


@pytest.mark.parametrize("step", ["_cursor", "_end_run"])
def test_a_run_has_its_source_from_the_first_step_to_the_last(
    step, store, app, monkeypatch
):
    """Another run in between could save a list or a cursor that this one replaces."""
    monkeypatch.setattr("mekoria_core.store._PATIENCE", 0)
    whole, refused = getattr(store, step), []

    def during(*arguments: Any) -> Any:
        with Store(app) as other:
            with pytest.raises(
                RuntimeError, match="another run of the Source"
            ) as error:
                other.run(Fixed())
            refused.append(error)
        return whole(*arguments)

    monkeypatch.setattr(store, step, during)
    assert store.run(Fixed()).written == 1
    assert len(refused) == 1


def test_a_run_waits_for_the_lock_of_a_program_that_was_killed(store, server, database):
    key = int.from_bytes(UUID(SOURCE).bytes[:8], signed=True)
    with psycopg.connect(conninfo(server, database)) as other:
        other.execute("SELECT pg_advisory_lock(%s)", [key])
        timer = threading.Timer(0.3, other.close)
        timer.start()
        assert store.run(Fixed()).written == 1
        assert other.closed
        timer.join()


def test_records_that_another_store_adds_during_a_run(store, app, tmp_path):
    """It writes first what the run has found."""
    inner = Fixed()
    drafts = make_drafts(
        inner,
        SOURCE,
        [found("a"), found("b")],
        holds=lambda id: False,
        keep=lambda one, document, version: Fingerprint(digest=sha512(b"a")),
    )

    def some():
        with Store(app) as other:
            assert len(other.append(one for one in drafts)) == 5
        yield found("a")
        yield found("c")

    connector = Fixed()
    connector.found = some()

    assert store.run(connector).written == 2
    assert len(check_store(store, tmp_path)) == 7


@pytest.mark.parametrize(
    ("given", "error"),
    [(["a string"], TypeError), ([found(content="a path")], TypeError)],
)
def test_a_connector_that_gives_something_else(given, error, store):
    connector = Fixed()
    connector.found = given
    with pytest.raises(error):
        store.run(connector)
    assert store.size() == 0


def test_a_large_folder(store, tmp_path: Path):
    """More records than one batch and one page have."""
    connector = Fixed()
    connector.found = [
        found(f"{number}.txt", content=b"%d" % number) for number in range(600)
    ]
    assert store.run(connector).written == 1201
    assert len(check_store(store, tmp_path)) == 1201
