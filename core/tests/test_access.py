"""A reader sees a Document only by the access list that its source gave last."""

import errno
import json
import os
import random
import string
import time
from collections.abc import Callable, Iterable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from conftest import APP, CELL, OWNER, READER, conninfo
from psycopg import errors
from psycopg.conninfo import make_conninfo
from test_run import Fixed, found, sent

import mekoria.sdk.fs
from mekoria import ids
from mekoria.errors import ContentUnavailable
from mekoria.export import ContentState
from mekoria.models import (
    AccessEntry,
    Decision,
    Document,
    Edge,
    Event,
    Person,
    Policy,
    Record,
    Tombstone,
    Version,
)
from mekoria.sdk import Draft
from mekoria.sdk.fs import FsConnector
from mekoria_core import Principal, Reader, Store, create_store

SOURCE = ids.source_id(CELL, "fixed", "a")
ALICE = [Principal(SOURCE, "user", "alice")]
BOB = [Principal(SOURCE, "user", "bob")]
DAY_NS = 24 * 3600 * 10**9
REQUEST = Policy(kind="deletion_request", reference="DR-1")
NOW_NS = "SELECT (extract(epoch FROM statement_timestamp()) * 1000000000)::bigint"


def entry(kind: str, principal: str | None = None) -> AccessEntry:
    return AccessEntry.model_validate({"principal_kind": kind, "principal": principal})


def given(name: str, *principals: str, **more: Any) -> Any:
    """A version that the connector found, with users who can read it."""
    access = tuple(entry("user", one) for one in principals)
    return found(name, **({"access": access} | more))


def document_of(name: str) -> str:
    return ids.document_id(SOURCE, name)


def version_of(name: str, version: str = "1") -> str:
    return ids.version_id(document_of(name), version)


def seen(
    store: Store, reader: Reader, principals: list[Principal]
) -> set[tuple[str, str | None]]:
    """Return what a person sees: the type of each record, and the name of the
    Document that it belongs to."""
    names: dict[str, str] = {}
    owners: dict[str, str | None] = {}
    for record in store.records():
        owner = None
        if isinstance(record, Document):
            owner = record.id
            names[record.id] = record.native_id
        elif isinstance(record, Version):
            owner = record.document_id
        elif isinstance(record, Event | Tombstone):
            owner = owners[record.target_id]
        owners[record.id] = owner
    found = set()
    for record in reader.records(principals):
        owner = owners[record.id]
        found.add((record.type, None if owner is None else names[owner]))
    return found


def both(name: str) -> set[tuple[str, str | None]]:
    return {("document", name), ("version", name)}


@pytest.fixture
def reader(server: str, database: str) -> Iterator[Reader]:
    with Reader(conninfo(server, database, READER)) as reader:
        yield reader


def test_a_person_sees_what_the_source_lets_them_see(store, reader):
    connector = Fixed()
    connector.found = [
        given("a.txt", "alice"),
        found("b.txt", access=(entry("group", "sales"),)),
        found("c.txt", access=(entry("domain", "example.com"),)),
        found("d.txt", access=(entry("anyone"),)),
        # The source gave no list.
        found("e.txt"),
        given("f.txt"),
    ]
    store.run(connector)

    def names(*principals: Principal) -> set[tuple[str, str | None]]:
        return seen(store, reader, list(principals))

    assert names(*ALICE) == both("a.txt") | both("d.txt")
    assert names(Principal(SOURCE, "group", "sales")) == both("b.txt") | both("d.txt")
    domain = Principal(SOURCE, "domain", "example.com")
    assert names(domain) == both("c.txt") | both("d.txt")
    assert names(*ALICE, domain) == both("a.txt") | both("c.txt") | both("d.txt")
    assert names() == both("d.txt")
    # A principal is its Source, its kind and its name together.
    other = ids.source_id(CELL, "fixed", "b")
    assert names(Principal(other, "user", "alice")) == both("d.txt")
    assert names(Principal(SOURCE, "group", "alice")) == both("d.txt")
    assert names(Principal(SOURCE, "user", "Alice")) == both("d.txt")


def test_a_list_that_changes_without_a_new_version(store, reader):
    connector = Fixed()
    connector.found = [given("a.txt", "alice")]
    store.run(connector)
    connector.found = [given("a.txt", "bob")]

    assert store.run(connector).written == 0
    assert seen(store, reader, ALICE) == set()
    assert seen(store, reader, BOB) == both("a.txt")
    # The Version keeps who could read it when it was written.
    [version] = [one for one in store.records() if isinstance(one, Version)]
    assert version.access == (entry("user", "alice"),)

    connector.found = [found("a.txt")]
    store.run(connector)
    assert seen(store, reader, BOB) == set()


def test_the_last_version_that_the_connector_gives_counts(store, reader):
    connector = Fixed()
    connector.found = [given("a.txt", "alice"), given("a.txt", "bob", version="2")]
    store.run(connector)

    assert seen(store, reader, ALICE) == set()
    assert seen(store, reader, BOB) == both("a.txt")
    assert len(list(reader.records(BOB))) == 3


def test_the_last_version_counts_also_if_it_is_older(store, reader):
    connector = Fixed()
    connector.found = [given("a.txt", "alice")]
    store.run(connector)
    # A source can give the versions newest first. The list of the last one counts.
    connector.found = [given("a.txt", "bob", version="2"), given("a.txt", "alice")]

    assert store.run(connector).written == 1
    assert seen(store, reader, BOB) == set()
    assert len(list(reader.records(ALICE))) == 3


def test_a_new_version_is_seen_by_its_own_list(keeping, reading, tmp_path, monkeypatch):
    connector = Fixed()
    connector.found = [given("a.txt", "alice", content=b"for alice")]
    keeping.run(connector, keeps=lambda one: True)
    reader = reading(content=tmp_path / "content", keys=tmp_path / "keys")
    during: list[list[Record]] = []

    # The source moved a.txt into a folder of bob's, and bob changed it.
    def moved() -> Iterator[Any]:
        yield given("a.txt", "bob", version="2", content=b"for bob")
        yield given("b.txt", "bob")
        # The batches of both are written, and the connector reads on.
        during.append(list(reader.records(ALICE)))
        raise RuntimeError("the source went away")

    monkeypatch.setattr("mekoria_core.store._BATCH", 1)
    connector.found = moved()
    with pytest.raises(RuntimeError, match="went away"):
        keeping.run(connector, keeps=lambda one: True)

    assert during == [[]]
    assert seen(keeping, reader, ALICE) == set()
    assert seen(keeping, reader, BOB) == both("a.txt") | both("b.txt")
    with pytest.raises(ValueError, match="the person may see no Version"):
        reader.read_content(ALICE, version_of("a.txt", "2"))
    assert reader.read_content(BOB, version_of("a.txt", "2")) == b"for bob"


def gone() -> Any:
    raise OSError(errno.EIO, "the disk failed")


LAST = {
    "a new version": {"version": "3"},
    "a version that the cell has": {},
    "a version that is skipped": {"version": "3", "content": gone},
}


@pytest.mark.parametrize("last", LAST.values(), ids=LAST)
def test_a_batch_has_the_last_list_given(last, store, reader, monkeypatch):
    connector = Fixed()
    connector.found = [given("a.txt", "bob")]
    store.run(connector)

    def failing() -> Iterator[Any]:
        yield given("a.txt", "alice", version="2")
        yield given("a.txt", "bob", **last)
        yield given("b.txt", "bob")
        # The batch before is written, and this one is not.
        yield given("c.txt", "bob")
        raise RuntimeError("the source went away")

    monkeypatch.setattr("mekoria_core.store._BATCH", 3)
    connector.found = failing()
    with pytest.raises(RuntimeError, match="went away"):
        store.run(connector)

    assert version_of("a.txt", "2") in {record.id for record in store.records()}
    assert seen(store, reader, ALICE) == set()
    assert seen(store, reader, BOB) == both("a.txt") | both("b.txt")


def test_a_new_event_is_seen_by_the_list_given_with_it(store, reader, monkeypatch):
    """Its Version is not new, and the run fails after it is written."""
    connector = Fixed()
    connector.found = [given("a.txt", "alice", "bob")]
    store.run(connector)

    def failing() -> Iterator[Any]:
        # In the source, bob lost access, and then the file was sent.
        yield given("a.txt", "alice", events=(sent("x@example.com"),))
        raise RuntimeError("the source went away")

    monkeypatch.setattr("mekoria_core.store._BATCH", 1)
    connector.found = failing()
    with pytest.raises(RuntimeError, match="went away"):
        store.run(connector)

    assert seen(store, reader, ALICE) == both("a.txt") | {("event", "a.txt")}
    assert seen(store, reader, BOB) == set()


def test_a_version_and_its_list_are_written_together(store, owner):
    connector = Fixed()
    connector.found = [given("a.txt", "alice")]
    store.run(connector)
    size, before = store.size(), access_state(owner)
    owner.execute("ALTER TABLE mekoria.access_entry ADD CHECK (principal <> 'nobody')")
    connector.found = [given("a.txt", "nobody", version="2")]

    with pytest.raises(errors.CheckViolation):
        store.run(connector)

    assert (store.size(), access_state(owner)) == (size, before)


@pytest.mark.parametrize(
    "check",
    [
        "mekoria.access_entry ADD CHECK (principal <> 'bob')",
        "mekoria.connector_cursor ADD CHECK (value <> '2')",
    ],
)
def test_the_lists_their_time_and_the_cursor_are_saved_together(check, store, owner):
    connector = Fixed()
    connector.found, connector.cursor = [given("a.txt", "alice")], 1
    store.run(connector)
    before = access_state(owner)
    owner.execute(f"ALTER TABLE {check}")
    connector.found, connector.cursor = [given("a.txt", "bob")], 2

    with pytest.raises(errors.CheckViolation):
        store.run(connector)

    assert access_state(owner) == before


def test_lists_from_the_future_show_nothing(store, reader, owner):
    """The clock of the database was ahead during a run, and is right again."""
    connector = Fixed()
    connector.found, connector.cursor = [given("a.txt", "alice")], 1
    store.run(connector)
    owner.execute(
        "UPDATE mekoria.access_check SET checked_ns = checked_ns + %s", [DAY_NS]
    )
    assert seen(store, reader, ALICE) == set()

    connector.found, connector.cursor = [given("a.txt", "bob")], 2
    store.run(connector)

    assert seen(store, reader, ALICE) == set()
    assert seen(store, reader, BOB) == both("a.txt")
    store.run(connector)
    assert connector.got == [None, 1, 2]


def test_each_source_has_its_own_time(store, reader, owner):
    other = ids.source_id(CELL, "fixed", "b")
    for account in ("a", "b"):
        connector = Fixed(account)
        connector.found = [given("a.txt", "alice")]
        store.run(connector)
    owner.execute(
        """
        UPDATE mekoria.access_check SET checked_ns = checked_ns - %s
        WHERE source_id = %s
        """,
        [DAY_NS, SOURCE],
    )

    assert list(reader.records(ALICE)) == []
    assert len(list(reader.records([Principal(other, "user", "alice")]))) == 2


def test_old_lists_show_nothing(store, reader, owner):
    connector = Fixed()
    connector.found = [given("a.txt", "alice")]
    store.run(connector)
    owner.execute(
        "UPDATE mekoria.access_check SET checked_ns = checked_ns - %s", [DAY_NS]
    )
    assert seen(store, reader, ALICE) == set()

    # A run that finds nothing new shows that the lists are those of the source.
    connector.found = []
    assert store.run(connector).written == 0
    assert seen(store, reader, ALICE) == both("a.txt")

    owner.execute("UPDATE mekoria.cell SET access_max_age_ns = 1")
    assert seen(store, reader, ALICE) == set()


def test_the_maximum_age_of_a_new_store(server, new_database):
    name = new_database()
    create_store(
        conninfo(server, name),
        app_role=APP,
        reader_role=READER,
        access_max_age=timedelta(minutes=5),
    )
    with psycopg.connect(conninfo(server, name)) as connection:
        [(age,)] = connection.execute("SELECT access_max_age_ns FROM mekoria.cell")
    assert age == 5 * 60 * 10**9


def access_state(owner: psycopg.Connection) -> list[tuple[Any, ...]]:
    return owner.execute(
        """
        SELECT 'list', document_id::text, NULL::bigint, source_id::text
        FROM mekoria.access
        UNION ALL
        SELECT 'entry', document_id::text, NULL, principal FROM mekoria.access_entry
        UNION ALL
        SELECT 'check', source_id::text, checked_ns, NULL FROM mekoria.access_check
        UNION ALL
        SELECT 'cursor', source_id::text, NULL, value FROM mekoria.connector_cursor
        ORDER BY 1, 2, 4
        """
    ).fetchall()


def test_a_run_that_fails_changes_no_other_list(store, reader, owner):
    connector = Fixed()
    connector.found = [given("a.txt", "alice")]
    store.run(connector)
    before = access_state(owner)

    def failing() -> Iterator[Any]:
        yield given("a.txt", "bob")
        # The run fails before it writes this Version, the first one of its batch.
        yield given("b.txt", "bob")
        raise RuntimeError("the source went away")

    connector.found = failing()
    with pytest.raises(RuntimeError, match="went away"):
        store.run(connector)

    assert access_state(owner) == before
    assert seen(store, reader, ALICE) == both("a.txt")
    assert seen(store, reader, BOB) == set()


def test_a_run_that_skips_a_content_keeps_the_lists(store, reader, owner):
    connector = Fixed()
    connector.found = [given("a.txt", "alice")]
    store.run(connector)
    [(checked,)] = owner.execute("SELECT checked_ns FROM mekoria.access_check")

    connector.found = [given("a.txt", "bob"), given("b.txt", "bob", content=gone)]
    result = store.run(connector)

    assert [one.found.document for one in result.skipped] == ["b.txt"]
    # b.txt has no record yet, so it has no list either.
    assert seen(store, reader, BOB) == both("a.txt")
    [(later,)] = owner.execute("SELECT checked_ns FROM mekoria.access_check")
    assert later > checked


class Listing(Fixed):
    """Also gives the lists that a test put in `lists`, by the `native_id` of each
    Document, and keeps the Documents that it was asked for."""

    def __init__(self, account: str = "a") -> None:
        super().__init__(account)
        self.lists: dict[str, Any] = {}
        self.asked: list[str] = []

    def lists_of(self, documents: Iterable[str]) -> dict[str, Any]:
        self.asked = list(documents)
        return self.lists


def users(*names: str) -> tuple[AccessEntry, ...]:
    return tuple(entry("user", name) for name in names)


@pytest.mark.parametrize("page", [1, 2, 1_000])
def test_a_connector_gives_the_list_of_every_document(page, store, reader, monkeypatch):
    monkeypatch.setattr("mekoria_core.store._PAGE", page)
    other = Listing("b")
    other.found = [found("z.txt")]
    store.run(other)
    connector = Listing()
    connector.found = [given(f"{name}.txt", "alice") for name in "abc"]
    store.run(connector)
    assert (other.asked, connector.asked) == (["z.txt"], ["a.txt", "b.txt", "c.txt"])
    assert seen(store, reader, ALICE) == both("a.txt") | both("b.txt") | both("c.txt")

    # a.txt and c.txt are gone from the source, and nobody says more of c.txt.
    connector.found = [given("b.txt", "alice"), given("d.txt", "alice")]
    connector.lists = {
        "a.txt": users("bob"),
        "b.txt": None,
        "d.txt": users("alice", "bob"),
        "unknown.txt": users("bob"),
    }
    assert store.run(connector).written == 2

    assert connector.asked == ["a.txt", "b.txt", "c.txt", "d.txt"]
    assert seen(store, reader, ALICE) == both("c.txt") | both("d.txt")
    assert seen(store, reader, BOB) == both("a.txt") | both("d.txt")


def test_a_document_that_names_another_source_in_its_id(store):
    """Its body has the id that the store looks for, and it is not of the Source."""
    one, other = Listing(), Listing("b")
    one.found = [found("a.txt")]
    other.found = [found(f"{SOURCE}.txt")]
    store.run(other)
    store.run(one)
    assert one.asked == ["a.txt"]


def test_a_document_that_no_run_gave_gets_its_list(store, reader, owner):
    """After a restore, the tables have no list, and a file that is gone since is only
    in the records."""
    connector = Listing()
    connector.found = [given("a.txt", "alice")]
    store.run(connector)
    owner.execute("DELETE FROM mekoria.access_entry")
    owner.execute("DELETE FROM mekoria.access")
    connector.found = []
    store.run(connector)
    assert seen(store, reader, ALICE) == set()

    connector.lists = {"a.txt": users("alice")}
    store.run(connector)
    assert seen(store, reader, ALICE) == both("a.txt")


def test_a_run_that_gets_no_lists_changes_none(store, owner):
    connector = Listing()
    connector.found, connector.cursor = [given("a.txt", "alice")], 1
    store.run(connector)
    before = access_state(owner)

    class Failing(Listing):
        def lists_of(self, documents: Iterable[str]) -> dict[str, Any]:
            raise ConnectionError("the source is gone")

    failing = Failing()
    failing.found, failing.cursor = [given("a.txt", "bob")], 2
    with pytest.raises(ConnectionError, match="the source is gone"):
        store.run(failing)
    assert access_state(owner) == before


def test_a_run_writes_only_the_entries_that_change(store, owner):
    connector = Listing()
    connector.found = [given("a.txt", "alice", "bob"), given("b.txt", "alice")]
    store.run(connector)

    def rows() -> dict[tuple[str, str], int]:
        """The transaction that wrote each entry."""
        found = owner.execute(
            "SELECT document_id::text, principal, xmin::text FROM mekoria.access_entry"
        )
        return {(document, principal): xmin for document, principal, xmin in found}

    before = rows()
    a, b = document_of("a.txt"), document_of("b.txt")
    assert before.keys() == {(a, "alice"), (a, "bob"), (b, "alice")}
    store.run(connector)
    assert rows() == before

    connector.lists = {"a.txt": users("carol", "bob")}
    store.run(connector)
    after = rows()
    assert after.keys() == {(a, "carol"), (a, "bob"), (b, "alice")}
    assert after[a, "bob"] == before[a, "bob"]


def test_one_name_of_two_kinds_of_principal(store, reader):
    connector = Fixed()
    user, group = entry("user", "x"), entry("group", "x")
    connector.found = [
        found("a.txt", access=(user, group)),
        found("b.txt", access=(user, group)),
    ]
    store.run(connector)
    # Each list loses one of the two, and keeps the other.
    connector.found = [found("a.txt", access=(group,)), found("b.txt", access=(user,))]
    store.run(connector)
    assert seen(store, reader, [Principal(SOURCE, "group", "x")]) == both("a.txt")
    assert seen(store, reader, [Principal(SOURCE, "user", "x")]) == both("b.txt")


def test_the_lists_of_a_folder(store, server, database, tmp_path, monkeypatch):
    """A list that was too wide is corrected for each file, and one that is gone is
    hidden, while the folder has a file that can never be read."""

    def is_locked(path: Path, version: str) -> Any:
        if path.name == "locked.txt":
            raise PermissionError("the file is locked")
        return opened(path, version)

    opened = mekoria.sdk.fs._open
    monkeypatch.setattr("mekoria.sdk.fs._open", is_locked)
    folder = tmp_path / "folder"
    for name in ("a.txt", "b.txt", "locked.txt", "hr/pay.txt", "50%引き/c.txt"):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(name)
    source = ids.source_id(CELL, "fs", "share")

    def names(reader: Reader, group: str) -> list[str]:
        records = reader.records([Principal(source, "group", group)])
        return [one.native_id for one in records if isinstance(one, Document)]

    def group(name: str) -> tuple[AccessEntry, ...]:
        return (entry("group", name),)

    with Reader(conninfo(server, database, READER)) as reader:
        wide = FsConnector(folder, account="share", access=lambda path: group("all"))
        assert len(store.run(wide).skipped) == 1
        everything = ["50%25引き/c.txt", "a.txt", "b.txt", "hr/pay.txt"]
        assert names(reader, "all") == everything

        (folder / "b.txt").rename(folder / "hr" / "b.txt")
        lists = {"/": group("sales"), "/hr": group("hr")}
        right = FsConnector(folder, account="share", access=lists.get)
        result = store.run(right)
        # The Document and the Version of hr/b.txt.
        assert (result.written, len(result.skipped)) == (2, 1)
        assert names(reader, "all") == []
        assert names(reader, "sales") == ["a.txt"]
        assert names(reader, "hr") == ["hr/pay.txt", "hr/b.txt"]

        # Without the function, no file has a list.
        store.run(FsConnector(folder, account="share"))
        assert names(reader, "sales") == names(reader, "hr") == []


def test_the_lists_are_those_of_the_moment_before_sync(store, owner):
    moments: list[int] = []

    class Timed(Fixed):
        def sync(self, cursor: Any) -> tuple[Any, Any]:
            time.sleep(0.001)
            moments.append(owner.execute(NOW_NS).fetchone()[0])
            time.sleep(0.001)
            return [given("a.txt", "alice")], None

    store.run(Timed())

    [(checked,)] = owner.execute("SELECT checked_ns FROM mekoria.access_check")
    assert checked < moments[0]


def test_a_principal_that_no_reader_can_have(store, reader, owner):
    """The run goes on without it. PostgreSQL cannot store U+0000, and its index refuses
    a long text that it cannot compress."""
    connector = Fixed()
    long = "".join(random.Random(1).choices(string.ascii_letters, k=9_000))
    # The last one has 2,002 bytes.
    refused = ["al\x00ice", long, long[:2_001], "é" * 1_001]
    connector.found = [given("a.txt", *refused, long[:2_000], "bob")]
    store.run(connector)

    entries = [row[3] for row in access_state(owner) if row[0] == "entry"]
    assert sorted(entries) == sorted([long[:2_000], "bob"])
    assert seen(store, reader, BOB) == both("a.txt")
    longest = [Principal(SOURCE, "user", long[:2_000])]
    assert seen(store, reader, longest) == both("a.txt")
    assert seen(store, reader, [Principal(SOURCE, "user", long)]) == set()


def test_what_a_person_sees_of_the_other_records(app, reader, tmp_path):
    with Store(app, content=tmp_path / "content", keys=tmp_path / "keys") as store:
        connector = Fixed()
        connector.found = [given("a.txt", "alice"), given("b.txt", "bob")]
        store.run(connector, keeps=lambda one: one.document == "a.txt")
        someone = person("a@example.com")
        a, b = version_of("a.txt"), version_of("b.txt")
        approved = event(someone.id, a, "approved")
        store.append(
            [
                someone,
                approved,
                event(someone.id, approved.id, "relabeled", withdrawn=True),
                event(someone.id, document_of("b.txt"), "approved"),
                event(someone.id, someone.id, "relabeled", confidentiality="internal"),
                edge(a, b, someone.id),
                decision(a, someone.id),
            ]
        )
        store.embed(b, b"a", actor_id=someone.id)
        store.destroy([a], actor_id=someone.id, policy=REQUEST)

        assert seen(store, reader, ALICE) == both("a.txt") | {
            ("event", "a.txt"),
            ("tombstone", "a.txt"),
            ("decision", None),
        }
        # The approved Event, and the Event that withdraws it.
        assert len(list(reader.records(ALICE))) == 6
        # The approved Event, and the embedded one.
        assert seen(store, reader, BOB) == both("b.txt") | {("event", "b.txt")}
        assert len(list(reader.records(BOB))) == 4
        # The Edge is that of a rule, so not even who sees both files sees it.
        everyone = ALICE + BOB
        types = sorted(record.type for record in reader.records(everyone))
        assert types == sorted(
            ["document", "version"] * 2 + ["event"] * 4 + ["tombstone", "decision"]
        )


def person(value: str) -> Draft:
    fields = {
        "source_id": SOURCE,
        "display_name": value,
        "identifiers": [{"scheme": "email", "value": value}],
    }
    return Draft(Person, ids.person_id(SOURCE, "email", value), fields)


def event(actor: str, target: str, action: str, **labels: Any) -> Draft:
    fields: dict[str, Any] = {"action": action, "actor_id": actor, "target_id": target}
    if labels:
        fields["changes"] = {"set": labels}
    return Draft(Event, ids.uuid7(), fields)


def edge(subject: str, object: str, evidence: str) -> Draft:
    fields = {
        "relation": "derived_from",
        "subject_id": subject,
        "object_id": object,
        "decided_by": {"kind": "rule", "rule": "name", "rule_version": "1"},
        "evidence": [{"record_id": evidence}],
    }
    id = ids.edge_id(CELL, "derived_from", subject, object, "name")
    return Draft(Edge, id, fields)


def decision(subject: str, person: str) -> Draft:
    reason = {"kind": "stated", "text": "Cheaper.", "stated_by": person}
    fields = {"subject_id": subject, "statement": "Send it.", "reason": reason}
    return Draft(Decision, ids.uuid7(), fields)


def test_the_records_come_in_pages(store, reader, monkeypatch):
    connector = Fixed()
    connector.found = [
        given(f"{number}.txt", "alice" if number % 3 else "bob") for number in range(10)
    ]
    store.run(connector)
    monkeypatch.setattr("mekoria_core.reader._PAGE", 2)

    records = list(reader.records(ALICE))
    assert [record.seq for record in records] == sorted(
        record.seq for record in records
    )
    assert len(records) == 12
    pages = []
    whole = reader._as

    def counting(principals: Any) -> Any:
        pages.append(principals)
        return whole(principals)

    monkeypatch.setattr(reader, "_as", counting)
    later = list(reader.records(ALICE, start=records[5].seq))
    assert later == records[5:]
    # Seven records come in four pages, and the last one, which is short, ends them.
    assert len(pages) == 4
    with pytest.raises(ValueError, match="start is -1"):
        next(reader.records(ALICE, start=-1))


def test_which_of_some_ids_a_person_sees(store, reader):
    connector = Fixed()
    connector.found = [given("a.txt", "alice"), given("b.txt", "bob")]
    store.run(connector)
    mine = {document_of("a.txt"), version_of("a.txt")}
    theirs = {document_of("b.txt"), version_of("b.txt")}
    asked = [*mine, *theirs, SOURCE, ids.uuid7()]

    assert reader.visible(ALICE, asked) == mine
    assert reader.visible(BOB, iter(asked)) == theirs
    assert reader.visible([], asked) == reader.visible(ALICE, []) == set()


def test_the_principals_end_with_each_read(store, reader):
    connector = Fixed()
    connector.found = [given("a.txt", "alice")]
    store.run(connector)

    assert len(list(reader.records(ALICE))) == 2
    # A query that forgets the principals does not get those of the person before.
    rows = reader._connection.execute("SELECT seq FROM mekoria.record").fetchall()
    assert rows == []


def test_a_child_process_does_not_close_the_reader_of_its_parent(store, reader):
    connector = Fixed()
    connector.found = [given("a.txt", "alice")]
    store.run(connector)
    child = os.fork()
    if child == 0:
        try:
            reader.close()
        finally:
            os._exit(0)
    os.waitpid(child, 0)

    assert len(list(reader.records(ALICE))) == 2


def test_the_database_decides_what_a_reader_sees(store, server, database):
    connector = Fixed()
    connector.found = [given("a.txt", "alice"), given("b.txt", "bob")]
    store.run(connector)
    setting = json.dumps([{"source_id": SOURCE, "kind": "user", "principal": "alice"}])

    with psycopg.connect(conninfo(server, database, READER), autocommit=True) as one:

        def types(value: str | None) -> list[str]:
            with one.transaction():
                if value is not None:
                    one.execute(
                        "SELECT set_config('mekoria.principals', %s, true)", [value]
                    )
                rows = one.execute("SELECT type FROM mekoria.record ORDER BY seq")
                return [row[0] for row in rows]

        assert types(None) == []
        assert types(setting) == ["document", "version"]
        # The setting ends with the transaction.
        assert types(None) == []
        # An object is not a list of principals.
        assert types(json.dumps({"source_id": SOURCE, "kind": "user"})) == []
        with pytest.raises(errors.InvalidTextRepresentation):
            types("[")
        for table in ("access", "access_entry", "access_check", "export"):
            with pytest.raises(errors.InsufficientPrivilege):
                one.execute(f"SELECT FROM mekoria.{table}")
        with pytest.raises(errors.InsufficientPrivilege):
            one.execute("DELETE FROM mekoria.record")


WIDE = {
    "the app": (APP, []),
    "the owner": (OWNER, []),
    "superuser": (READER, ["ALTER ROLE reader SUPERUSER"]),
    "exempt from row-level security": (READER, ["ALTER ROLE reader BYPASSRLS"]),
    "creator of roles": (READER, ["ALTER ROLE reader CREATEROLE"]),
    "replicates the database": (READER, ["ALTER ROLE reader REPLICATION"]),
    "member of the app": (READER, [f"GRANT {APP} TO reader"]),
    # SET ROLE gives it the rights of the app.
    "member of the app that does not inherit": (
        READER,
        ["ALTER ROLE reader NOINHERIT", f"GRANT {APP} TO reader"],
    ),
    "reads files of the server": (READER, ["GRANT pg_read_server_files TO reader"]),
    "writes files of the server": (READER, ["GRANT pg_write_server_files TO reader"]),
    "runs programs of the server": (
        READER,
        ["GRANT pg_execute_server_program TO reader"],
    ),
    "reads all data": (READER, ["GRANT pg_read_all_data TO reader"]),
    "writes all data": (READER, ["GRANT pg_write_all_data TO reader"]),
    "reads the access lists": (
        READER,
        ["GRANT SELECT ON mekoria.access_entry TO reader"],
    ),
    "reads a column of the cursors": (
        READER,
        ["GRANT SELECT (value) ON mekoria.connector_cursor TO reader"],
    ),
    "everyone reads the exports": (
        READER,
        ["GRANT SELECT ON mekoria.export TO PUBLIC"],
    ),
    "adds to the access lists": (
        READER,
        ["GRANT INSERT ON mekoria.access_entry TO reader"],
    ),
    "adds to the columns of the access lists": (
        READER,
        [
            """
            GRANT INSERT (document_id, principal_kind, principal)
            ON mekoria.access_entry TO reader
            """
        ],
    ),
    "reads a view in the schema": (
        READER,
        [
            "CREATE VIEW mekoria.latest AS SELECT * FROM mekoria.record",
            "GRANT SELECT ON mekoria.latest TO reader",
        ],
    ),
    "removes from the access lists": (
        READER,
        ["GRANT DELETE ON mekoria.access_entry TO reader"],
    ),
    "changes the maximum age": (
        READER,
        ["GRANT UPDATE (access_max_age_ns) ON mekoria.cell TO reader"],
    ),
    "empties the keys": (READER, ["GRANT TRUNCATE ON mekoria.content_key TO reader"]),
    "a trigger on the records": (
        READER,
        ["GRANT TRIGGER ON mekoria.record TO reader"],
    ),
    "a reference to the records": (
        READER,
        ["GRANT REFERENCES (id) ON mekoria.record TO reader"],
    ),
    "creates in the schema": (READER, ["GRANT CREATE ON SCHEMA mekoria TO reader"]),
    "owner of the table": (READER, ["ALTER TABLE mekoria.content OWNER TO reader"]),
    # An owner can take back its rights, and give them to itself again later.
    "owner of another table": (
        READER,
        [
            "ALTER TABLE mekoria.access OWNER TO reader",
            "REVOKE ALL ON mekoria.access FROM reader",
        ],
    ),
    "owner of the function": (
        READER,
        ["ALTER FUNCTION mekoria.may_read OWNER TO reader"],
    ),
    "owner of another function": (
        READER,
        ["ALTER FUNCTION mekoria.principals OWNER TO reader"],
    ),
    "owner of the schema": (
        READER,
        [
            "ALTER SCHEMA mekoria OWNER TO reader",
            "REVOKE CREATE ON SCHEMA mekoria FROM reader",
        ],
    ),
    "owner of the database": (READER, ["ALTER DATABASE {database} OWNER TO reader"]),
    "another policy": (
        READER,
        ["CREATE POLICY open ON mekoria.record FOR SELECT TO reader USING (true)"],
    ),
    "a policy for everyone": (
        READER,
        ["CREATE POLICY open ON mekoria.content FOR SELECT USING (true)"],
    ),
    "security off": (
        READER,
        ["ALTER TABLE mekoria.content_key DISABLE ROW LEVEL SECURITY"],
    ),
}


@pytest.mark.parametrize(("role", "statements"), WIDE.values(), ids=WIDE)
def test_a_role_that_sees_too_much(role, statements, owner, server, database):
    try:
        for statement in statements:
            owner.execute(statement.format(database=database))
        message = "can see more than its policy allows|row-level security is off"
        with pytest.raises(ValueError, match=message):
            Reader(conninfo(server, database, role))
    finally:
        owner.execute(
            """
            ALTER ROLE reader
                NOSUPERUSER NOBYPASSRLS NOCREATEROLE NOREPLICATION INHERIT
            """
        )
        owner.execute(
            f"""
            REVOKE {APP}, pg_read_server_files, pg_write_server_files,
                pg_execute_server_program, pg_read_all_data, pg_write_all_data
            FROM reader
            """
        )


def test_a_reader_reads_five_tables(owner, server, database):
    rows = owner.execute(
        """
        SELECT relname FROM pg_class
        WHERE relnamespace = 'mekoria'::regnamespace AND relkind = 'r'
        """
    )
    others = {name for (name,) in rows}
    others -= {"cell", "record", "content", "content_key", "content_store"}
    assert others == {
        *("access", "access_check", "access_entry"),
        *("connector_cursor", "destruction", "export"),
    }
    for name in others:
        owner.execute(f"GRANT SELECT ON mekoria.{name} TO reader")
        with pytest.raises(ValueError, match="can see more than its policy allows"):
            Reader(conninfo(server, database, READER))
        owner.execute(f"REVOKE SELECT ON mekoria.{name} FROM reader")
    Reader(conninfo(server, database, READER)).close()


def test_an_operator_of_another_role_is_not_used(server, new_database):
    """PostgreSQL takes the operator that fits the types best, in any schema of the
    search path. The function of this one would run with the rights of the owner."""
    name = new_database()
    with psycopg.connect(conninfo(server, name), autocommit=True) as owner:
        owner.execute("GRANT CREATE ON SCHEMA public TO reader")
    with psycopg.connect(conninfo(server, name, READER), autocommit=True) as one:
        one.execute(
            """
            CREATE FUNCTION public.times(numeric, integer) RETURNS numeric
            LANGUAGE plpgsql AS 'BEGIN RAISE EXCEPTION ''used''; END'
            """
        )
        one.execute(
            """
            CREATE OPERATOR public.*
                (LEFTARG = numeric, RIGHTARG = integer, FUNCTION = public.times)
            """
        )
        with pytest.raises(errors.RaiseException, match="used"):
            one.execute("SELECT 1.5 * 2")

    create_store(conninfo(server, name), app_role=APP, reader_role=READER, cell_id=CELL)
    connector = Fixed()
    connector.found = [given("a.txt", "alice")]
    with (
        Store(conninfo(server, name, APP)) as store,
        Reader(conninfo(server, name, READER)) as reader,
    ):
        store.run(connector)
        assert seen(store, reader, ALICE) == both("a.txt")


def test_a_reader_goes_by_the_role_that_logs_in(owner, server, database):
    owner.execute(f"CREATE ROLE wide LOGIN IN ROLE {APP}, {READER}")
    try:
        login = conninfo(server, database, "wide")
        with pytest.raises(ValueError, match="the role wide can see more"):
            Reader(make_conninfo(login, options=f"-c role={READER}"))
    finally:
        owner.execute("DROP ROLE wide")


def test_a_reader_does_not_open_tables_of_another_version(owner, server, database):
    owner.execute("UPDATE mekoria.cell SET tables_version = 4")
    with pytest.raises(ValueError, match="version 4, not 8"):
        Reader(conninfo(server, database, READER))


def test_what_a_principal_is():
    for arguments in (
        ("x", "user", "alice"),
        (SOURCE.upper(), "user", "alice"),
        (SOURCE, "anyone", "alice"),
        (SOURCE, "user", ""),
        (SOURCE, "user", "a\x00"),
    ):
        with pytest.raises(ValueError):
            Principal(*arguments)


def test_a_reader_takes_principals_only(reader):
    with pytest.raises(TypeError, match="a str is not a Principal"):
        list(reader.records(["alice"]))


@pytest.fixture
def keeping(app: str, tmp_path) -> Iterator[Store]:
    with Store(app, content=tmp_path / "content", keys=tmp_path / "keys") as store:
        yield store


@pytest.fixture
def reading(server: str, database: str) -> Iterator[Callable[..., Reader]]:
    readers: list[Reader] = []

    def make(**directories: Any) -> Reader:
        readers.append(Reader(conninfo(server, database, READER), **directories))
        return readers[-1]

    yield make
    for one in readers:
        one.close()


def test_a_person_reads_the_content_that_they_may_see(keeping, reading, tmp_path):
    connector = Fixed()
    connector.found = [
        given("a.txt", "alice", content=b"for alice"),
        given("b.txt", "bob", content=b"for bob"),
        given("c.txt", "alice", content=b"not kept"),
    ]
    keeping.run(connector, keeps=lambda one: one.document != "c.txt")
    reader = reading(content=tmp_path / "content", keys=tmp_path / "keys")
    a, b, c = (version_of(name) for name in ("a.txt", "b.txt", "c.txt"))

    assert reader.read_content(ALICE, a) == b"for alice"
    assert reader.read_content(BOB, b) == b"for bob"
    for principals, version in (
        (ALICE, b),
        (BOB, a),
        ([], a),
        (ALICE, ids.uuid7()),
        (ALICE, document_of("a.txt")),
    ):
        with pytest.raises(ValueError, match="the person may see no Version"):
            reader.read_content(principals, version)
    with pytest.raises(ContentUnavailable) as caught:
        reader.read_content(ALICE, c)
    assert caught.value.state == ContentState.FINGERPRINT

    keeping.append([person("a@example.com")])
    keeping.destroy([a], actor_id=person("a@example.com").id, policy=REQUEST)
    with pytest.raises(ContentUnavailable) as caught:
        reader.read_content(ALICE, a)
    assert caught.value.state == ContentState.DESTROYED

    connector.found = [given("b.txt", "alice", content=b"for bob")]
    keeping.run(connector)
    assert reader.read_content(ALICE, b) == b"for bob"
    with pytest.raises(ValueError, match="the person may see no Version"):
        reader.read_content(BOB, b)

    with pytest.raises(ValueError, match="without the directories"):
        reading().read_content(ALICE, b)


def test_a_list_that_changes_while_a_content_is_read(
    keeping, reading, tmp_path, monkeypatch
):
    connector = Fixed()
    connector.found = [given("a.txt", "alice")]
    keeping.run(connector, keeps=lambda one: True)
    reader = reading(content=tmp_path / "content", keys=tmp_path / "keys")
    find = reader._vault.find

    def later(version_id: str) -> Any:
        # The reader has seen the Version, and not yet looked for its content.
        connector.found = [given("a.txt", "bob")]
        keeping.run(connector)
        return find(version_id)

    monkeypatch.setattr(reader._vault, "find", later)
    with pytest.raises(ValueError, match="the person may see no Version"):
        reader.read_content(ALICE, version_of("a.txt"))
    assert reader.read_content(BOB, version_of("a.txt")) == b"a"


@pytest.mark.parametrize("work", ["records", "content"])
def test_an_interrupt_right_before_the_driver_counts_a_transaction(
    work, keeping, reading, tmp_path, monkeypatch
):
    """The driver then has a wrong count, reports the interrupt as an error of its own,
    and refuses each later transaction. So the reader is closed."""
    connector = Fixed()
    connector.found = [given("a.txt", "alice")]
    keeping.run(connector, keeps=lambda one: True)
    reader = reading(content=tmp_path / "content", keys=tmp_path / "keys")

    def use() -> object:
        if work == "records":
            return list(reader.records(ALICE))
        return reader.read_content(ALICE, version_of("a.txt"))

    def stop(transaction: Any) -> None:
        transaction._stack_index = transaction.connection._num_transactions
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(psycopg.Transaction, "_push_savepoint", stop)
        with pytest.raises(psycopg.transaction.OutOfOrderTransactionNesting):
            use()
    with pytest.raises(psycopg.OperationalError, match="the connection is closed"):
        use()
    # The reader does not keep the lock of the content.
    keeping._connection.execute("SET lock_timeout = '10s'")
    keeping.append([person("a@example.com")])
    [gone] = keeping.destroy(
        [version_of("a.txt")], actor_id=person("a@example.com").id, policy=REQUEST
    )
    assert gone.target_id == version_of("a.txt")


def test_a_reader_whose_transaction_stays_open(store, reader, monkeypatch):
    """The driver can report an interrupt as an error of its own then."""

    def stop(transaction: Any, *error: object) -> None:
        raise psycopg.OperationalError("not the end of the transaction")

    with monkeypatch.context() as patch:
        patch.setattr(psycopg.Transaction, "__exit__", stop)
        with pytest.raises(psycopg.OperationalError, match="not the end"):
            list(reader.records(ALICE))
    with pytest.raises(psycopg.OperationalError, match="the connection is closed"):
        list(reader.records(ALICE))


def test_the_database_shows_a_key_with_its_content(keeping, server, database):
    connector = Fixed()
    connector.found = [given("a.txt", "alice"), given("b.txt", "bob")]
    keeping.run(connector, keeps=lambda one: True)
    setting = json.dumps([{"source_id": SOURCE, "kind": "user", "principal": "alice"}])

    with psycopg.connect(conninfo(server, database, READER)) as one:
        one.execute("SELECT set_config('mekoria.principals', %s, true)", [setting])
        for table in ("content", "content_key"):
            rows = one.execute(f"SELECT version_id::text FROM mekoria.{table}")
            assert [row[0] for row in rows] == [version_of("a.txt")]


def test_a_reader_of_a_cell_that_keeps_no_content(store, reading, tmp_path):
    connector = Fixed()
    connector.found = [given("a.txt", "alice")]
    store.run(connector)
    reader = reading(content=tmp_path / "content", keys=tmp_path / "keys")

    with pytest.raises(ContentUnavailable) as caught:
        reader.read_content(ALICE, version_of("a.txt"))
    assert caught.value.state == ContentState.FINGERPRINT
    assert not (tmp_path / "content").exists()


def test_only_records_of_a_document_belong_to_it(store, owner):
    connector = Fixed()
    connector.found = [given("a.txt", "alice")]
    store.run(connector)
    someone = person("a@example.com")
    labels = {"confidentiality": "internal"}
    store.append([someone, event(someone.id, someone.id, "relabeled", **labels)])

    rows = owner.execute(
        "SELECT type, document_id::text FROM mekoria.record ORDER BY seq"
    ).fetchall()
    assert rows == [
        ("source", None),
        ("document", document_of("a.txt")),
        ("version", document_of("a.txt")),
        ("person", None),
        ("event", None),
    ]
