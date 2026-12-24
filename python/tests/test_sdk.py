"""The connector base class and the example connector for a folder."""

import dataclasses
import errno
import io
import json
import os
import signal
import sys
import time
import unicodedata
from pathlib import Path
from types import SimpleNamespace

import pytest
from honest_cell import DAY, HonestCell

import mekoria.export.directory
import mekoria.sdk.connector
import mekoria.sdk.found
import mekoria.sdk.fs
from mekoria import __version__, ids
from mekoria.errors import ExportError, LimitReached
from mekoria.export import Export, Limits, Series
from mekoria.models import (
    AccessEntry,
    Document,
    Event,
    Fingerprint,
    Identifier,
    Labels,
    Person,
    Record,
    Source,
    Version,
)
from mekoria.sdk import (
    Connector,
    Draft,
    FoundEvent,
    FoundPerson,
    FoundVersion,
    RunResult,
    Skipped,
    make_drafts,
)
from mekoria.sdk.fs import FsConnector, encode_name
from mekoria.validate import validate
from mekoria.values import instant, sha512, timestamp

CELL = "0193d5a0-0000-7000-8000-000000000001"
EARLY = "2026-11-06T17:02:31+09:00"


class Fixed(Connector):
    """Gives what a test tells it to, and keeps the cursors it was called with."""

    kind = "box"
    name = "test-box"
    version = "1.2"

    def __init__(self, account: str = "sales") -> None:
        super().__init__(account)
        self.found: list = []
        self.cursor: object = None
        self.cursors: list = []

    def sync(self, cursor):
        self.cursors.append(cursor)
        return iter(self.found), self.cursor


def found(document: str = "d1", version: str = "1", **fields) -> FoundVersion:
    fields = {"location": "/営業", "occurred_at": EARLY, "content": b"one"} | fields
    return FoundVersion(document=document, version=version, **fields)


def run(connector: Connector, directory: Path, **options) -> Export | None:
    """Run a connector that leaves nothing out, and return the export."""
    result = connector.run(directory, **options)
    assert isinstance(result, RunResult) and result.skipped == ()
    return result.export


def exports_in(directory: Path) -> list[Path]:
    return sorted(
        path
        for path in directory.iterdir()
        if path.is_dir() and not path.name.startswith(".")
    )


def hidden(directory: Path) -> set[str]:
    """Return the names in a directory that start with a dot, without the lock
    file, which stays."""
    return {path.name for path in directory.glob(".*")} - {".lock"}


def saved_cursor(directory: Path) -> Path:
    [saved] = (directory / ".cursors").iterdir()
    return saved


def read(directory: Path) -> Series:
    series = Series(exports_in(directory))
    assert validate([export.path for export in series.exports]).result == "valid"
    return series


def place_of(held: Export | Series, version: Version) -> str:
    """Return the path of a content file in its OCFL object."""
    path = held.content_path(version)
    return path.relative_to(path.parents[2]).as_posix()


def by_type(records) -> dict[str, list[Record]]:
    sorted_records: dict[str, list[Record]] = {}
    for record in records:
        sorted_records.setdefault(record.type, []).append(record)
    return sorted_records


def test_the_first_run_writes_a_full_export(tmp_path):
    connector = Fixed()
    access = (AccessEntry(principal_kind="group", principal="sales"),)
    connector.found = [
        found(
            filename="見積書.txt",
            labels=Labels(confidentiality="internal"),
            access=access,
        ),
        found("d2", "7", content=b"two"),
    ]
    before = time.time_ns()
    export = run(connector, tmp_path / "new" / "exports", cell_id=CELL)
    after = time.time_ns()

    assert export.path.parent == tmp_path / "new" / "exports"
    assert export.path.name == export.manifest.export_id
    assert export.manifest.cell_id == CELL
    assert export.manifest.scope.range == "full"
    assert validate([export.path]).result == "valid"
    records = by_type(export.records())
    assert {name: len(some) for name, some in records.items()} == {
        "source": 1,
        "document": 2,
        "version": 2,
    }
    [source] = records["source"]
    assert source.id == ids.source_id(CELL, "box", "sales")
    assert (source.kind, source.account) == ("box", "sales")
    assert source.connector.to_dict() == {"name": "test-box", "version": "1.2"}
    documents = {document.native_id: document for document in records["document"]}
    assert documents["d1"].id == ids.document_id(source.id, "d1")
    assert documents["d1"].source_id == source.id
    assert documents["d1"].occurred_at == EARLY
    versions = {version.native_id: version for version in records["version"]}
    first = versions["1"]
    assert first.id == ids.version_id(documents["d1"].id, "1")
    assert first.document_id == documents["d1"].id
    assert (first.location, first.filename) == ("/営業", "見積書.txt")
    assert first.occurred_at == EARLY
    assert first.labels.to_dict() == {"confidentiality": "internal"}
    assert first.access == access
    assert first.content.to_dict() == {"kind": "embedded", "digest": sha512(b"one")}
    assert place_of(export, first) == "v1/content/見積書.txt"
    assert export.read_content(first) == b"one"
    assert versions["7"].filename is None
    assert versions["7"].access is None
    assert place_of(export, versions["7"]) == "v1/content/content"
    assert versions["7"].labels.to_dict() == {}
    assert export.read_content(versions["7"]) == b"two"
    # Every record has the time of the run, and so has the export.
    for record in export.records():
        assert record.recorded_at == export.manifest.created_at
        assert before <= instant(record.recorded_at) <= after
    assert source.occurred_at == source.recorded_at


def test_a_new_cell_gets_an_id(tmp_path):
    export = run(Fixed(), tmp_path)
    assert export.manifest.cell_id[14] == "7"
    assert run(Fixed(), tmp_path) is None
    with pytest.raises(ValueError, match="are not of cell"):
        Fixed().run(tmp_path, cell_id=CELL)
    assert run(Fixed(), tmp_path, cell_id=export.manifest.cell_id) is None
    assert len(exports_in(tmp_path)) == 1
    assert hidden(tmp_path) == {".cursors"}


def test_a_later_run_writes_what_is_new(tmp_path):
    connector = Fixed()
    connector.found = [found(), found("d2", content=Path(__file__))]
    first = run(connector, tmp_path, cell_id=CELL)
    assert run(connector, tmp_path) is None

    connector.found = [
        found(content=b"changed", location="/elsewhere"),
        found("d1", "2", content=b"second"),
        found("d1", "2", content=b"second again"),
        found("d3", "1", content=b"third"),
        found("d1", "3", content=b"fourth"),
    ]
    before = time.time_ns()
    second = run(connector, tmp_path)
    after = time.time_ns()
    assert second.manifest.scope.range == "incremental"
    assert second.manifest.scope.previous_export_id == first.manifest.export_id
    assert instant(second.manifest.created_at) > instant(first.manifest.created_at)
    # The time of the run, not the time of the export before.
    assert before <= instant(second.manifest.created_at) <= after
    records = by_type(second.records())
    assert {name: len(some) for name, some in records.items()} == {
        "document": 1,
        "version": 3,
    }
    series = read(tmp_path)
    document = ids.document_id(ids.source_id(CELL, "box", "sales"), "d1")
    contents = {
        place_of(series, version): series.read_content(version)
        for version in series.records(Version)
        if version.document_id == document
    }
    # The version that the cell had is as it was, and the numbers go on.
    assert contents == {
        "v1/content/content": b"one",
        "v2/content/content": b"second",
        "v3/content/content": b"fourth",
    }
    assert run(connector, tmp_path) is None
    assert len(exports_in(tmp_path)) == 2


@pytest.mark.parametrize("in_one_export", [True, False])
def test_the_numbers_go_on_after_a_version_that_was_embedded_later(
    tmp_path, in_one_export
):
    """No connector writes such an Event, and the exports can have one."""
    root = tmp_path / "exports"
    root.mkdir()
    cell = HonestCell(root)
    source = cell.source("share")
    person = cell.person(source, "a@example.com")
    document = cell.document(source, "d1")
    version = cell.version(document, "1", b"one", kind="fingerprint")
    last = None if in_one_export else cell.export()
    cell.clock += DAY
    cell.embed(person, version, b"one")
    cell.export(last)

    connector = Fixed("share")
    connector.kind = source["kind"]
    connector.found = [found(), found("d1", "2", content=b"two")]
    export = run(connector, root)
    assert validate(exports_in(root)).result == "valid"
    [new] = export.records(Version)
    assert new.native_id == "2"
    assert place_of(export, new) == "v2/content/content"
    series = read(root)
    assert {series.read_content(v) for v in series.records(Version)} == {
        b"one",
        b"two",
    }


def test_the_events_are_read_only_if_they_are_needed(tmp_path):
    """A cell can have many. A line that is not a record shows who reads them."""
    cell = HonestCell(tmp_path)
    source = cell.source("share")
    document = cell.document(source, "d1")
    version = cell.version(document, "1", b"one")
    cell.event(cell.person(source, "a@example.com"), version)
    path = cell.export().path
    (path / "data/records/event.jsonl").write_bytes(b"{}\n")

    connector = Fixed("share")
    connector.kind = source["kind"]
    connector.found = [found()]
    assert run(connector, tmp_path) is None
    for needs_them in (found("d1", "2"), found(events=(sent(),))):
        connector.found = [found(), needs_them]
        with pytest.raises(ExportError, match=r"event\.jsonl:1"):
            run(connector, tmp_path, check=False)


def test_the_events_are_read_once_for_a_run(tmp_path, monkeypatch):
    connector = Fixed()
    connector.found = [found(name, events=(sent(),)) for name in ("d1", "d2", "d3")]
    run(connector, tmp_path)
    kinds, whole = [], Series.records

    def records(series: Series, kind: type[Record] = Record):
        kinds.append(kind)
        return whole(series, kind)

    monkeypatch.setattr(Series, "records", records)
    assert run(connector, tmp_path) is None
    assert kinds == [Source, Document, Version, Person, Event]


def test_the_place_and_the_salt_of_each_record(tmp_path):
    for number, account in enumerate(("sales", "sales", "hr"), 1):
        connector = Fixed(account)
        connector.found = [found(version=str(number)), found("d2", str(number))]
        run(connector, tmp_path)
    series = read(tmp_path)
    records = list(series.records())
    assert series.next_seq == len(records) == 5 + 2 + 5
    assert sorted(record.seq for record in records) == list(range(len(records)))
    # A salt that a later run draws again would not hide the record.
    assert len({record.salt for record in records}) == len(records)
    assert all(len(record.salt) == 64 for record in records)


def test_each_salt_is_drawn_from_the_secure_generator(tmp_path, monkeypatch):
    """A salt made from the record could be guessed with it."""
    drawn = []

    def token_hex(count: int) -> str:
        assert count == 32
        drawn.append(f"{len(drawn):064x}")
        return drawn[-1]

    monkeypatch.setattr("secrets.token_hex", token_hex)
    connector = Fixed()
    connector.found = [found(), found("d2")]
    records = sorted(run(connector, tmp_path).records(), key=lambda one: one.seq)
    assert [record.salt for record in records] == drawn and len(drawn) == 5


def test_sync_changes_the_account(tmp_path):
    """The run goes on with the account that it started with, so it does not write
    everything again as that of another account."""

    class Renaming(Fixed):
        def sync(self, cursor):
            self.account = "the name that the server gives"
            return super().sync(cursor)

    connector = Renaming()
    connector.found = [found()]
    with pytest.raises(ValueError, match="version 5 UUID"):
        connector.run(tmp_path)
    assert exports_in(tmp_path) == []

    same, again = Fixed(), Renaming()
    same.found = again.found = [found()]
    run(same, tmp_path)
    assert run(again, tmp_path) is None


def test_the_names_in_the_module_of_the_connector():
    """Version 0.1.0a2 has these there too, so a connector can import them."""
    for name in ("Content", "FoundVersion", "Skipped"):
        assert getattr(mekoria.sdk.connector, name) is getattr(mekoria.sdk, name)


def test_two_accounts_share_a_cell(tmp_path):
    first = run(Fixed("sales"), tmp_path, cell_id=CELL)
    other = Fixed("legal")
    other.found = [found()]
    second = run(other, tmp_path)
    assert second.manifest.cell_id == CELL
    assert {record.type for record in second.records()} == {
        "source",
        "document",
        "version",
    }
    sources = {source.account: source.id for source in read(tmp_path).records(Source)}
    assert sources.keys() == {"sales", "legal"}
    [document] = second.records(Document)
    assert document.source_id == sources["legal"]
    assert first.manifest.export_id == second.manifest.scope.previous_export_id


def test_the_same_source_gives_the_same_ids(tmp_path):
    ids_of = []
    for name in ("a", "b"):
        connector = Fixed()
        connector.found = [found(), found("d1", "2"), found("d2")]
        export = run(connector, tmp_path / name, cell_id=CELL)
        ids_of.append(sorted(record.id for record in export.records()))
    assert ids_of[0] == ids_of[1] and len(ids_of[0]) == 6


@pytest.mark.parametrize(
    "name",
    [
        "con",
        "a:b.txt",
        "a/b",
        "trailing.",
        "100%.txt",
        "a\nb",
        "a" + "名" * 85,
        unicodedata.normalize("NFD", "ガイド.txt"),
        "",
    ],
)
def test_a_name_that_cannot_be_a_path(name, tmp_path):
    connector = Fixed()
    connector.found = [found(filename=name)] if name else [found()]
    export = run(connector, tmp_path, cell_id=CELL)
    [version] = export.records(Version)
    assert version.filename == (name or None)
    assert place_of(export, version) == "v1/content/content"
    assert validate([export.path]).result == "valid"


@pytest.mark.parametrize("name", ["名" * 85, "ガイド.txt"])
def test_a_name_that_is_a_path(name, tmp_path):
    connector = Fixed()
    connector.found = [found(filename=name)]
    export = run(connector, tmp_path, cell_id=CELL)
    [version] = export.records(Version)
    assert place_of(export, version) == f"v1/content/{name}"


def test_what_is_found_cannot_be_changed():
    with pytest.raises(dataclasses.FrozenInstanceError):
        found().version = "2"


def test_an_access_entry_cannot_name_a_person(tmp_path):
    connector = Fixed()
    person = ids.person_id(ids.source_id(CELL, "box", "sales"), "email", "a@b.jp")
    entry = AccessEntry(principal_kind="user", principal="a@b.jp", person_id=person)
    connector.found = [found(access=(entry,))]
    for check in (True, False):
        with pytest.raises(ValueError, match="an access entry has a person_id"):
            connector.run(tmp_path, cell_id=CELL, check=check)
    assert exports_in(tmp_path) == [] and hidden(tmp_path) == set()


def test_check_goes_to_the_writer(tmp_path, monkeypatch):
    given = []

    def write_export(*arguments, **options):
        given.append(options["check"])
        return mekoria.export.write_export(*arguments, **options)

    monkeypatch.setattr(mekoria.sdk.connector, "write_export", write_export)
    run(Fixed("a"), tmp_path)
    run(Fixed("b"), tmp_path, check=False)
    assert given == [True, False]


# The people and the events


def someone(address: str, name: str | None = None) -> FoundPerson:
    identifier = Identifier(scheme="email", value=address)
    return FoundPerson(name=name or address, identifiers=(identifier,))


OWNER = someone("tanaka@example.co.jp", "田中 花子")
SATO = someone("sato@example.com")


def sent(*recipients: FoundPerson, key: str = "sent", **fields) -> FoundEvent:
    fields = {"action": "sent_external", "actor": OWNER, "occurred_at": EARLY} | fields
    return FoundEvent(key=key, recipients=recipients, **fields)


def id_of(person: FoundPerson) -> str:
    source = ids.source_id(CELL, "box", "sales")
    return ids.person_id(source, "email", person.identifiers[0].value)


def test_the_events_of_a_version(tmp_path):
    # The version is from EARLY, and was sent after that.
    then, later = "2026-11-06T18:00:00+09:00", "2026-11-07T09:00:00+09:00"
    # Another name for the same address, and the same address in other letters.
    named, other = someone("sato@example.com", "佐藤"), someone("Sato@example.com")
    first = sent(SATO, named, other, occurred_at=then)
    second = sent(other, SATO, key="2", occurred_at=later)
    connector = Fixed()
    connector.found = [
        found(events=(first, second)),
        found("d2", events=(sent(), sent(OWNER, action="approved"))),
    ]
    export = run(connector, tmp_path, cell_id=CELL)

    read(tmp_path)
    records = sorted(export.records(), key=lambda one: one.seq)
    order = "source document version person person person event event"
    order += " document version event event"
    assert [one.type for one in records] == order.split()

    source, _, one, *people, _, _, _, two, _, _ = records
    for person, given in zip(people, (OWNER, SATO, other), strict=True):
        assert person.id == id_of(given)
        assert person.display_name == given.name
        assert person.identifiers == given.identifiers
        assert (person.source_id, person.occurred_at) == (source.id, then)

    events = by_type(records)["event"]
    # The keys of the two versions are the same, and the Events are not.
    assert [event.id for event in events] == [
        ids.event_id(source.id, "sent_external", f"{one.id}:sent"),
        ids.event_id(source.id, "sent_external", f"{one.id}:2"),
        ids.event_id(source.id, "sent_external", f"{two.id}:sent"),
        ids.event_id(source.id, "approved", f"{two.id}:sent"),
    ]
    assert [event.target_id for event in events] == [one.id] * 2 + [two.id] * 2
    assert [event.occurred_at for event in events] == [then, later, EARLY, EARLY]
    assert {(event.actor_id, event.source_id) for event in events} == {
        (id_of(OWNER), source.id)
    }
    # Each recipient is listed once, in the order found. An Event without any has no
    # list.
    assert [event.recipients for event in events] == [
        (id_of(SATO), id_of(other)),
        (id_of(other), id_of(SATO)),
        None,
        (id_of(OWNER),),
    ]


def test_a_new_event_about_a_version_that_the_cell_has(tmp_path):
    connector = Fixed()
    connector.found = [found(events=(sent(SATO),))]
    run(connector, tmp_path, cell_id=CELL)
    assert run(connector, tmp_path) is None

    # The content is not read again, and what the cell has is not written again.
    gone = tmp_path / "no such file"
    more = someone("suzuki@example.com")
    again = sent(more, action="shared_link", actor=SATO)
    connector.found = [found(content=gone, events=(sent(more), again))]
    export = run(connector, tmp_path)

    [person, event] = sorted(export.records(), key=lambda one: one.seq)
    assert (person.id, event.recipients) == (id_of(more), (id_of(more),))
    assert (event.action, event.actor_id) == ("shared_link", id_of(SATO))
    assert len(list(read(tmp_path).records())) == 8
    assert run(connector, tmp_path) is None


def test_the_events_of_a_version_that_cannot_be_read(tmp_path):
    connector = Fixed()
    connector.found = [found(content=tmp_path / "none", events=(sent(SATO),))]
    result = connector.run(tmp_path / "exports", cell_id=CELL)
    assert [one.type for one in result.export.records()] == ["source"]
    assert [one.found for one in result.skipped] == connector.found

    connector.found = [found(events=(sent(SATO),))]
    export = run(connector, tmp_path / "exports")
    kinds = {name: len(some) for name, some in by_type(export.records()).items()}
    assert kinds == {"document": 1, "version": 1, "person": 2, "event": 1}


@pytest.mark.parametrize(
    ("event", "message"),
    [
        (sent(action="relabeled"), "it has changes only if it is relabeled"),
        (sent(action="embedded"), "UUID of 'event:embedded:"),
        (sent(actor=FoundPerson("佐藤", ())), "a person has no identifier"),
        (sent(FoundPerson("", SATO.identifiers)), "display_name"),
        (sent(occurred_at="2026-11-06"), "occurred_at"),
    ],
)
def test_an_event_that_a_connector_cannot_give(event, message, tmp_path):
    connector = Fixed()
    connector.found = [found(events=(event,))]
    with pytest.raises(ValueError, match=message):
        connector.run(tmp_path)
    assert exports_in(tmp_path) == []


def test_the_last_draft_of_each_version():
    """A program can end a transaction after it: the next content is not read yet."""
    kept = []

    def keep(one: FoundVersion, document: str, version: str) -> Fingerprint | OSError:
        kept.append(one.version)
        is_there = isinstance(one.content, bytes)
        return Fingerprint(digest=sha512(b"")) if is_there else OSError("gone")

    source = ids.source_id(CELL, "box", "sales")
    known = ids.version_id(ids.document_id(source, "d1"), "known")
    drafts = make_drafts(
        Fixed(),
        source,
        [
            found(),
            found(version="2", events=(sent(), sent(SATO, key="2"))),
            found(version="3", content=Path("no such file"), events=(sent(),)),
            found(version="known"),
            found(version="known", events=(sent(),)),
        ],
        holds=lambda id: id == known,
        keep=keep,
    )
    given = []
    for one in drafts:
        is_draft = isinstance(one, Draft)
        name = one.model.__name__ if is_draft else type(one).__name__
        given.append((name, is_draft and one.ends_version, len(kept)))

    assert given == [
        ("Source", False, 0),
        ("Document", False, 1),
        ("Version", True, 1),
        ("Version", False, 2),
        ("Person", False, 2),
        ("Event", False, 2),
        ("Person", False, 2),
        ("Event", True, 2),
        ("Skipped", False, 3),
        ("Event", True, 3),
    ]


# The content


def test_content_is_read_once_and_only_for_a_new_version(tmp_path):
    opened = []

    def content() -> io.BytesIO:
        opened.append(1)
        return io.BytesIO(b"from a function")

    connector = Fixed()
    connector.found = [found(content=content), found("d2", content=Path(__file__))]
    export = run(connector, tmp_path / "exports")
    contents = {
        v.content.digest: export.read_content(v)
        for v in export.records()
        if isinstance(v, Version)
    }
    assert sorted(contents.values()) == sorted(
        [b"from a function", Path(__file__).read_bytes()]
    )
    assert opened == [1]
    # A version that the cell has is not read: its file can be gone.
    connector.found = [found(content=content), found("d2", content=tmp_path / "no")]
    assert run(connector, tmp_path / "exports") is None
    assert opened == [1]
    assert hidden(tmp_path / "exports") == {".cursors"}


def test_a_version_that_cannot_be_read_is_left_out(tmp_path):
    connector = Fixed()
    connector.cursor = "first"
    run(connector, tmp_path)
    connector.cursor = "second"
    missing = found("d2", "1", content=tmp_path / "no such file")
    connector.found = [missing, found("d3")]
    result = connector.run(tmp_path)
    assert [one.found for one in result.skipped] == [missing]
    assert isinstance(result.skipped[0], Skipped)
    assert "no such file" in result.skipped[0].reason
    error = result.skipped[0].error
    assert type(error) is FileNotFoundError and str(error) == result.skipped[0].reason
    # The export has the rest, and no Document without a Version.
    records = by_type(result.export.records())
    assert [document.native_id for document in records["document"]] == ["d3"]
    assert len(records["version"]) == 1
    read(tmp_path)
    # The cursor is not saved, so the next run gets the old one.
    connector.found = [missing]
    result = connector.run(tmp_path)
    assert result.export is None and len(result.skipped) == 1
    connector.found = []
    run(connector, tmp_path)
    run(connector, tmp_path)
    assert connector.cursors == [None, "first", "first", "first", "second"]
    assert hidden(tmp_path) == {".cursors"}


TICK = 100
"""The nanoseconds in the unit of the file times of Windows."""


class Changing:
    """A file that changes while it is read: its size, or its time only."""

    def __init__(self, path: Path, time_only: bool = False) -> None:
        self.path = path
        self.time_only = time_only
        self.file = open(path, "rb")

    def __enter__(self):
        return self

    def __exit__(self, *error) -> None:
        self.file.close()

    def fileno(self) -> int:
        return self.file.fileno()

    def read(self, size: int) -> bytes:
        data = self.file.read(size)
        if data == b"line":
            status = os.stat(self.path)
            if self.time_only:
                later = status.st_mtime_ns + TICK
                os.utime(self.path, ns=(status.st_atime_ns, later))
            else:
                with open(self.path, "ab") as more:
                    more.write(b"more")
                os.utime(self.path, ns=(status.st_atime_ns, status.st_mtime_ns))
        return data


@pytest.mark.parametrize("time_only", [True, False])
def test_a_file_that_changes_while_it_is_read_is_left_out(time_only, tmp_path):
    path = tmp_path / "log"
    path.write_bytes(b"line")
    connector = Fixed()
    connector.found = [found(content=lambda: Changing(path, time_only))]
    result = connector.run(tmp_path / "exports", cell_id=CELL)
    assert [one.reason for one in result.skipped] == [
        "the file changed while it was read"
    ]
    assert isinstance(result.skipped[0].error, OSError)
    assert [record.type for record in result.export.records()] == ["source"]
    connector.found = [found(content=path)]
    [version] = run(connector, tmp_path / "exports").records(Version)
    assert read(tmp_path / "exports").read_content(version).startswith(b"line")
    assert hidden(tmp_path / "exports") == {".cursors"}


def test_content_from_a_pipe(tmp_path):
    def content():
        reading, writing = os.pipe()
        with os.fdopen(writing, "wb") as file:
            file.write(b"from a pipe")
        return os.fdopen(reading, "rb")

    connector = Fixed()
    connector.found = [found(content=content)]
    export = run(connector, tmp_path, cell_id=CELL)
    [version] = export.records(Version)
    assert export.read_content(version) == b"from a pipe"
    # The size and the time of a pipe change while it is read, on some systems
    # only if the writer is slow, so a pipe is not asked for them.
    with content() as pipe:
        assert mekoria.sdk.found._state(pipe) is None
    with open(__file__, "rb") as file:
        status = os.stat(__file__)
        assert mekoria.sdk.found._state(file) == (
            status.st_mtime_ns,
            status.st_size,
        )


def test_an_error_of_the_copy_ends_the_run(tmp_path, monkeypatch):
    class Full:
        def __init__(self, *arguments, **options) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *error) -> None:
            pass

        def write(self, data: bytes) -> None:
            raise OSError(28, "No space left on device")

    def open_file(path, mode="r", *arguments, **options):
        return (Full if mode == "wb" else open)(path, mode, *arguments, **options)

    connector = Fixed()
    connector.found = [found(content=Path(__file__))]
    monkeypatch.setattr(mekoria.sdk.connector, "open", open_file, raising=False)
    with pytest.raises(OSError, match="No space left"):
        connector.run(tmp_path, cell_id=CELL)
    assert exports_in(tmp_path) == [] and hidden(tmp_path) == set()


def test_content_of_another_type(tmp_path):
    connector = Fixed()
    connector.found = [found(content="a string")]
    with pytest.raises(TypeError, match="content is a str"):
        connector.run(tmp_path)
    assert exports_in(tmp_path) == [] and hidden(tmp_path) == set()


# The limits


def test_no_record_over_the_limits_is_written(tmp_path):
    connector = Fixed()
    run(connector, tmp_path, cell_id=CELL)
    entry = AccessEntry(principal_kind="group", principal="sales")
    connector.found = [found(access=(entry,) * 40)]
    for check in (True, False):
        with pytest.raises(LimitReached):
            connector.run(tmp_path, check=check, limits=Limits(model_items=100))
    assert len(exports_in(tmp_path)) == 1
    export = run(connector, tmp_path, limits=Limits(model_items=1000))
    assert export.limits == Limits(model_items=1000)
    # A first export too.
    other = tmp_path.parent / "limits-of-a-first-export"
    first = run(Fixed(), other, limits=Limits(model_items=1000))
    assert first.limits == Limits(model_items=1000)
    # The series is read with the limits given.
    with pytest.raises(LimitReached):
        connector.run(tmp_path, limits=Limits(model_items=100))
    assert run(connector, tmp_path) is None
    assert hidden(tmp_path) == {".cursors"}


def test_a_first_export_is_checked_with_the_limits_given(tmp_path):
    """As a later one is. The lines of its manifest are longer than this limit."""
    connector = Fixed()
    connector.found = [found()]
    message = "bag-valid was not made: .* over 50 characters"
    with pytest.raises(ExportError, match=message):
        connector.run(tmp_path, cell_id=CELL, limits=Limits(line_length=50))
    assert exports_in(tmp_path) == []


# One run at a time


def test_a_second_run_at_the_same_time_is_refused(tmp_path, monkeypatch):
    class Nested(Fixed):
        def sync(self, cursor):
            # What this run works in. A run that is refused deletes nothing.
            (tmp_path / ".mekoria-live").mkdir()
            with pytest.raises(BlockingIOError, match="another run works on"):
                Fixed("other").run(tmp_path)
            (tmp_path / ".mekoria-live").rmdir()
            # Another directory is free.
            run(Fixed("other"), tmp_path.parent / "elsewhere")
            return super().sync(cursor)

    if sys.platform != "win32":
        import fcntl

        real = fcntl.flock

        def flock(descriptor, operation):
            # A lock that waits would wait for ever here.
            assert operation != fcntl.LOCK_EX
            real(descriptor, operation)

        monkeypatch.setattr(fcntl, "flock", flock)
    connector = Nested()
    connector.found = [found()]
    run(connector, tmp_path, cell_id=CELL)
    assert len(connector.cursors) == 1
    run(Fixed("other"), tmp_path)
    read(tmp_path)


@pytest.mark.skipif(sys.platform == "win32", reason="the lock of the other systems")
def test_the_lock_does_not_wait(tmp_path, monkeypatch):
    import fcntl

    asked = []
    monkeypatch.setattr(
        fcntl, "flock", lambda descriptor, operation: asked.append(operation)
    )
    run(Fixed(), tmp_path)
    assert asked == [fcntl.LOCK_EX | fcntl.LOCK_NB, fcntl.LOCK_UN]


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
def test_a_process_that_sync_started_does_not_keep_the_lock(tmp_path):
    children = []

    class Forking(Fixed):
        def sync(self, cursor):
            child = os.fork()
            if child == 0:
                # It has a copy of every descriptor of the run.
                try:
                    time.sleep(30)
                finally:
                    os._exit(0)
            children.append(child)
            return super().sync(cursor)

    try:
        run(Forking(), tmp_path, cell_id=CELL)
        assert run(Fixed(), tmp_path) is None
    finally:
        for child in children:
            os.kill(child, signal.SIGKILL)
            os.waitpid(child, 0)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
def test_a_process_that_leaves_through_the_run_does_not_free_the_lock(tmp_path):
    class Left(Exception):
        pass

    class Forking(Fixed):
        def sync(self, cursor):
            child = os.fork()
            if child == 0:
                raise Left
            os.waitpid(child, 0)
            with pytest.raises(BlockingIOError, match="another run works on"):
                Fixed("other").run(tmp_path)
            return super().sync(cursor)

    parent = os.getpid()
    try:
        run(Forking(), tmp_path, cell_id=CELL)
    finally:
        if os.getpid() != parent:
            # The other process must not go on into the tests.
            os._exit(0)
    read(tmp_path)


def test_an_error_of_the_lock_that_is_not_another_run(tmp_path, monkeypatch):
    for number in (errno.ENOLCK, errno.ENOTSUP, errno.EINVAL, errno.EDEADLK):

        def no_locks(file, number=number):
            raise OSError(number, "No locks available")

        monkeypatch.setattr(mekoria.export.directory, "_lock", no_locks)
        with pytest.raises(OSError, match="No locks available") as error:
            Fixed().run(tmp_path)
        assert not isinstance(error.value, BlockingIOError)
    for number in (errno.EWOULDBLOCK, errno.EACCES):

        def held(file, number=number):
            raise OSError(number, "held")

        monkeypatch.setattr(mekoria.export.directory, "_lock", held)
        with pytest.raises(BlockingIOError, match="another run works on"):
            Fixed().run(tmp_path)


def test_what_a_killed_run_leaves_does_not_stop_the_next(tmp_path):
    connector = Fixed()
    run(connector, tmp_path, cell_id=CELL)
    # The lock file stays after every run, and no process holds its lock.
    assert (tmp_path / ".lock").exists()
    for name in (".spool-left", ".mekoria-left"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "copy").write_bytes(b"copy")
    connector.found = [found()]
    assert run(connector, tmp_path) is not None
    assert hidden(tmp_path) == {".cursors"}
    read(tmp_path)


def test_the_lock_is_free_after_an_error(tmp_path):
    connector = Fixed()
    connector.found = ["d2"]
    with pytest.raises(TypeError, match="sync gave a str, not a FoundVersion"):
        connector.run(tmp_path)
    assert exports_in(tmp_path) == [] and hidden(tmp_path) == set()
    connector.found = []
    assert run(connector, tmp_path) is not None


# The cursor


def test_the_cursor_is_saved_after_the_export(tmp_path):
    connector = Fixed()
    connector.cursor = {"page": 1, "名": [None, 1.5]}
    connector.found = [found()]
    run(connector, tmp_path, cell_id=CELL)
    connector.cursor = "second"
    connector.found = [found(version="2")]
    # A directory whose name starts with a dot is not an export.
    (tmp_path / ".other").mkdir()
    second = run(connector, tmp_path)
    (tmp_path / ".other").rmdir()
    saved = saved_cursor(tmp_path)
    assert saved.name == f"{ids.source_id(CELL, 'box', 'sales')}.json"
    assert json.loads(saved.read_text()) == {
        "export_id": second.manifest.export_id,
        "cursor": "second",
    }
    run(connector, tmp_path)
    assert connector.cursors == [None, {"page": 1, "名": [None, 1.5]}, "second"]
    # Another account has its own.
    other = Fixed("legal")
    run(other, tmp_path)
    run(other, tmp_path)
    assert other.cursors == [None, None]
    assert len(list((tmp_path / ".cursors").iterdir())) == 2
    assert hidden(tmp_path) == {".cursors"}


def test_a_cursor_is_not_saved_if_the_export_fails(tmp_path):
    connector = Fixed()
    connector.cursor = 1
    run(connector, tmp_path, cell_id=CELL)
    connector.cursor = 2
    connector.found = [found(occurred_at="2026-02-30T00:00:00Z")]
    with pytest.raises(ValueError, match="a date that does not exist"):
        connector.run(tmp_path)
    connector.found = [found(), "d2"]
    with pytest.raises(TypeError, match="sync gave a str, not a FoundVersion"):
        connector.run(tmp_path)
    connector.found = []
    run(connector, tmp_path)
    assert connector.cursors == [None, 1, 1, 1]
    assert len(exports_in(tmp_path)) == 1
    assert hidden(tmp_path) == {".cursors"}


@pytest.mark.parametrize(
    "cursor",
    [
        {1, 2},
        b"bytes",
        float("nan"),
        object(),
        (1, 2),
        {"t": (1, 2)},
        {1: "a"},
        {"name": "report\udc80.txt"},
    ],
)
def test_a_cursor_is_a_json_value(cursor, tmp_path):
    connector = Fixed()
    connector.cursor = cursor
    connector.found = [found()]
    with pytest.raises(TypeError, match="the cursor is not a JSON value"):
        connector.run(tmp_path, cell_id=CELL)
    assert exports_in(tmp_path) == [] and hidden(tmp_path) == set()


def test_a_cursor_of_other_exports_is_not_used(tmp_path):
    connector = Fixed()
    connector.cursor = "first"
    connector.found = [found()]
    export = run(connector, tmp_path / "a", cell_id=CELL)
    saved = saved_cursor(tmp_path / "a")
    good = saved.read_bytes()
    assert json.loads(good) == {
        "export_id": export.manifest.export_id,
        "cursor": "first",
    }
    # The same cell in an empty directory, with the cursor of the first one.
    (tmp_path / "b" / ".cursors").mkdir(parents=True)
    (tmp_path / "b" / ".cursors" / saved.name).write_bytes(good)
    run(connector, tmp_path / "b", cell_id=CELL)
    assert connector.cursors == [None, None]
    assert [v.native_id for v in read(tmp_path / "b").records(Version)] == ["1"]
    # A file that is not a saved cursor, such as one that a power loss damaged.
    broken = ["", "[]", '{"export_id": 1}', "{", '{"export_id": [], "cursor": 1}']
    broken += [good[:-3].decode(), "\0" * len(good)]
    for text in broken:
        saved.write_text(text)
        run(connector, tmp_path / "a")
    run(connector, tmp_path / "a")
    assert connector.cursors[2:] == [None] * len(broken) + ["first"]


# The clock


def test_a_clock_that_steps_back(tmp_path, monkeypatch):
    """A run writes what the clock says, and seq gives the order (section 3.5)."""
    connector = Fixed()
    first = run(connector, tmp_path, cell_id=CELL)
    for number in (2, 1):
        monkeypatch.setattr(time, "time_ns", lambda now=number * 10**17: now)
        connector.found = [found(version=str(number), content=b"%d" % number)]
        export = run(connector, tmp_path)
        created = instant(export.manifest.created_at)
        assert created == number * 10**17
        assert created < instant(first.manifest.created_at)
        times = {instant(record.recorded_at) for record in export.records()}
        assert times == {created}
    series = read(tmp_path)
    assert {v.native_id: place_of(series, v) for v in series.records(Version)} == {
        "2": "v1/content/content",
        "1": "v2/content/content",
    }


# The connector for a folder


def write(path: Path, data: bytes, modified: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, ns=(modified, modified))


def test_a_folder(tmp_path):
    folder, exports = tmp_path / "folder", tmp_path / "exports"
    day = 1_793_952_151_000_000_000
    write(folder / "a.txt", b"a", day)
    write(folder / "営業" / "2026" / "見積書 100%.txt", b"quote", day + 123_456_700)
    (folder / "empty").mkdir()
    os.symlink(folder / "a.txt", folder / "link.txt")
    os.symlink(folder / "営業", folder / "linked")
    if hasattr(os, "mkfifo"):
        os.mkfifo(folder / "pipe")
    connector = FsConnector(folder, account="sales-share")
    # Before a run, which would wait for ever on a pipe that it opened.
    listed = [one.document for one in connector.sync(None)[0]]
    assert listed == ["a.txt", "営業/2026/見積書 100%25.txt"]
    first = run(connector, exports, cell_id=CELL)
    assert connector.unreadable == []

    [source] = first.records(Source)
    assert (source.kind, source.account) == ("fs", "sales-share")
    assert source.connector.to_dict() == {"name": "mekoria-fs", "version": __version__}
    documents = {document.id: document for document in first.records(Document)}
    found = {
        documents[version.document_id].native_id: version
        for version in first.records(Version)
    }
    assert found.keys() == {"a.txt", "営業/2026/見積書 100%25.txt"}
    plain, quote = found["a.txt"], found["営業/2026/見積書 100%25.txt"]
    assert (plain.native_id, plain.location, plain.filename) == (
        f"{day}:1",
        "/",
        "a.txt",
    )
    assert plain.occurred_at == timestamp(day) == "2026-11-06T08:02:31Z"
    assert place_of(first, plain) == "v1/content/a.txt"
    assert (quote.native_id, quote.location, quote.filename) == (
        f"{day + 123_456_700}:5",
        "/営業/2026",
        "見積書 100%25.txt",
    )
    assert quote.occurred_at == "2026-11-06T08:02:31.1234567Z"
    assert place_of(first, quote) == "v1/content/content"
    assert first.read_content(quote) == b"quote"

    assert run(connector, exports) is None
    write(folder / "a.txt", b"bb", day + TICK)
    write(folder / "new.txt", b"new", day)
    os.rename(folder / "営業", folder / "sales")
    second = run(connector, exports)
    series = read(exports)
    changed = {
        (document.native_id, version.native_id, place_of(second, version)[:2])
        for version in second.records(Version)
        for document in series.records(Document)
        if document.id == version.document_id
    }
    assert changed == {
        ("a.txt", f"{day + TICK}:2", "v2"),
        ("new.txt", f"{day}:3", "v1"),
        ("sales/2026/見積書 100%25.txt", f"{day + 123_456_700}:5", "v1"),
    }
    assert len(list(second.records(Document))) == 2
    assert run(connector, exports) is None
    # Without the saved cursor, the connector gives every file, and none is new.
    saved = saved_cursor(exports)
    saved.unlink()
    assert run(connector, exports) is None
    assert saved.exists() and len(exports_in(exports)) == 2


def test_the_cursor_of_a_folder(tmp_path):
    write(tmp_path / "a.txt", b"a", 10**18)
    write(tmp_path / "b" / "c.txt", b"c", 10**18 + 5 * TICK)
    connector = FsConnector(tmp_path, account="x")
    everything, cursor = connector.sync(None)
    assert cursor == {"a.txt": f"{10**18}:1", "b/c.txt": f"{10**18 + 5 * TICK}:1"}
    assert [one.document for one in everything] == ["a.txt", "b/c.txt"]
    with everything[1].content() as file:
        assert file.read() == b"c"
    assert connector.sync(cursor) == ([], cursor)
    write(tmp_path / "a.txt", b"a", 10**18 + TICK)
    changed, later = connector.sync(cursor)
    assert [one.version for one in changed] == [f"{10**18 + TICK}:1"]
    assert later == cursor | {"a.txt": f"{10**18 + TICK}:1"}
    for other in ("text", [1], 5):
        assert [one.document for one in connector.sync(other)[0]] == [
            "a.txt",
            "b/c.txt",
        ]


def group(name: str) -> tuple[AccessEntry, ...]:
    return (AccessEntry(principal_kind="group", principal=name),)


def test_the_access_lists_of_a_folder(tmp_path):
    """The function gets each folder once, as a person writes its path."""
    folder = tmp_path / "folder"
    # The last one is が with the mark apart, as some systems write it.
    for name in ("a.txt", "b.txt", "hr/pay.txt", "hr/new/c.txt", "50%引き/か\u3099/d"):
        write(folder / name, b"x", 10**18)
    sales, hr = group("sales"), group("hr")
    lists = {"/": sales, "/hr": hr, "/50%引き/が": ()}
    asked = []

    def access(path: str) -> tuple[AccessEntry, ...] | None:
        asked.append(path)
        return lists.get(path)

    connector = FsConnector(folder, account="x", access=access)
    export = run(connector, tmp_path / "exports")

    expected = {
        "a.txt": sales,
        "b.txt": sales,
        "hr/pay.txt": hr,
        # The list of /hr does not count for a folder in it.
        "hr/new/c.txt": None,
        "50%25引き/か\u3099/d": (),
    }
    folders = ["/", "/50%引き/が", "/hr", "/hr/new"]
    assert sorted(asked) == folders
    names = {one.id: one.native_id for one in export.records(Document)}
    versions = list(export.records(Version))
    assert {names[one.document_id]: one.access for one in versions} == expected
    assert validate([export.path]).result == "valid"

    # The next run asks again, also about files that did not change, and no more after
    # that: the lists are those of the time when the files were listed.
    asked.clear()
    lists["/"] = hr
    assert run(connector, tmp_path / "exports") is None
    assert sorted(asked) == folders
    lists["/"] = sales
    changed = {"a.txt": hr, "b.txt": hr}
    assert connector.lists_of(iter(expected)) == expected | changed
    assert sorted(asked) == folders


def test_a_file_that_is_gone_has_no_access_list(tmp_path):
    """Its old folder can get a list with more people, who never could open it."""
    hr, staff = group("hr"), group("staff")
    for name in ("a.txt", "old/b.txt", "project/plan.txt", "project/salaries.txt"):
        write(tmp_path / name, b"x", 10**18)
    (tmp_path / "hr").mkdir()
    lists = {"/": staff, "/old": staff, "/project": hr, "/hr": hr}
    # It raises KeyError for a folder that it does not know.
    connector = FsConnector(tmp_path, account="x", access=lists.__getitem__)
    found, cursor = connector.sync(None)
    before = [one.document for one in found]
    assert connector.lists_of(before) == {
        "a.txt": staff,
        "old/b.txt": staff,
        "project/plan.txt": hr,
        "project/salaries.txt": hr,
    }

    os.rename(tmp_path / "project" / "salaries.txt", tmp_path / "hr" / "salaries.txt")
    os.remove(tmp_path / "a.txt")
    os.remove(tmp_path / "old" / "b.txt")
    del lists["/old"]
    lists["/project"] = staff
    # With the cursor, sync gives the moved file only. The plan is still there.
    found, cursor = connector.sync(cursor)
    assert [one.document for one in found] == ["hr/salaries.txt"]
    assert connector.lists_of([*before, "hr/salaries.txt"]) == {
        "a.txt": None,
        "old/b.txt": None,
        "project/plan.txt": staff,
        "project/salaries.txt": None,
        "hr/salaries.txt": hr,
    }

    write(tmp_path / "a.txt", b"x", 10**18)
    connector.sync(cursor)
    assert connector.lists_of(["a.txt"]) == {"a.txt": staff}


def with_documents(connector: FsConnector, path: Path, *documents: str) -> FsConnector:
    """Let a connector find files with names that not every file system can have."""
    connector._files = lambda: [(tuple(one.split("/")), path) for one in documents]
    connector.sync(None)
    return connector


def test_the_folders_that_get_the_same_access_list(tmp_path):
    """They are those whose paths are equal in Normalization Form C, and no others."""
    write(tmp_path / "file", b"x", 10**18)
    # The second one has U+FA19, which this form makes the first character of the first.
    same = ["\u795e田/a", "\ufa19田/a"]
    others = ["HR/a", "hr/a", "ＨＲ/a", "hr /a", " hr/a", "hr/HR/a"]
    connector = FsConnector(
        tmp_path, account="x", access=lambda path: group(path) if path != "/" else None
    )
    with_documents(connector, tmp_path / "file", *same, *others)
    lists = connector.lists_of([*same, *others])
    assert [lists[one] for one in same] == [group("/\u795e田")] * 2
    for one in others:
        assert lists[one] == group("/" + one.removesuffix("/a"))


def test_a_folder_whose_name_is_not_unicode_has_no_access_list(tmp_path):
    write(tmp_path / "file", b"x", 10**18)
    connector = FsConnector(tmp_path, account="x", access=lambda path: group("all"))
    documents = ["report%80/a.txt", "report%80.txt", "report%EF%BF%BE/a.txt"]
    with_documents(connector, tmp_path / "file", *documents)
    assert connector.lists_of(documents) == {
        "report%80/a.txt": None,
        "report%80.txt": group("all"),
        "report%EF%BF%BE/a.txt": group("all"),
    }


PERSON = AccessEntry(principal_kind="user", principal="a", person_id=CELL)
WRONG_LISTS = {
    "a text": ("sales", TypeError, "is not None or a tuple of AccessEntry objects"),
    "a missing comma": (group("sales")[0], TypeError, "is not None or a tuple"),
    "a tuple of texts": (("sales",), TypeError, "is not None or a tuple"),
    "a generator": (iter(group("sales")), TypeError, "is not None or a tuple"),
    "a person": ((PERSON,), ValueError, "has a person_id"),
}


@pytest.mark.parametrize(
    ("value", "error", "message"), WRONG_LISTS.values(), ids=WRONG_LISTS
)
def test_a_wrong_access_list_names_its_folder(value, error, message, tmp_path):
    write(tmp_path / "hr" / "a.txt", b"x", 10**18)
    _, cursor = FsConnector(tmp_path, account="x").sync(None)
    connector = FsConnector(tmp_path, account="x", access=lambda path: value)
    # With the cursor, the file is not new.
    for one in (None, cursor):
        with pytest.raises(error, match=f"access for the folder '/hr' {message}"):
            connector.sync(one)


def test_the_files_of_a_folder_that_cannot_be_listed(tmp_path, monkeypatch):
    for name in ("a.txt", "away/b.txt"):
        write(tmp_path / name, b"x", 10**18)
    connector = FsConnector(tmp_path, account="x", access=lambda path: group("all"))
    documents = ["a.txt", "away/b.txt"]
    _, cursor = connector.sync(None)
    assert connector.lists_of(documents) == dict.fromkeys(documents, group("all"))

    def scandir(path: Path) -> object:
        if Path(path).name == "away":
            raise PermissionError("the folder is locked")
        return real(path)

    real = os.scandir
    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", scandir)
        connector.sync(cursor)
    assert [path.name for path, _ in connector.unreadable] == ["away"]
    assert connector.lists_of(documents) == {"a.txt": group("all"), "away/b.txt": None}

    connector.sync(cursor)
    assert connector.lists_of(documents) == dict.fromkeys(documents, group("all"))


def test_an_access_list_can_be_a_list(tmp_path):
    write(tmp_path / "a.txt", b"x", 10**18)
    connector = FsConnector(tmp_path, account="x", access=lambda path: [*group("all")])
    [one] = connector.sync(None)[0]
    assert one.access == connector.lists_of(["a.txt"])["a.txt"] == group("all")


def test_a_folder_without_access_lists(tmp_path):
    write(tmp_path / "a.txt", b"a", 10**18)
    connector = FsConnector(tmp_path, account="x")
    [one] = connector.sync(None)[0]
    assert one.access is None
    assert connector.lists_of(["a.txt"]) == {"a.txt": None}


def test_a_connector_that_gives_no_lists():
    assert Fixed().lists_of(["a.txt"]) == {}


def test_the_exports_cannot_be_in_the_folder(tmp_path):
    write(tmp_path / "folder" / "a.txt", b"a", 10**18)
    connector = FsConnector(tmp_path / "folder", account="x")
    os.symlink(tmp_path / "folder", tmp_path / "link")
    for inside in (
        tmp_path / "folder",
        tmp_path / "folder" / "b" / "exports",
        tmp_path / "link" / "exports",
        tmp_path / "other" / ".." / "folder" / "exports",
    ):
        with pytest.raises(ValueError, match="is in the folder"):
            connector.run(inside)
    assert sorted(path.name for path in (tmp_path / "folder").iterdir()) == ["a.txt"]
    assert not (tmp_path / "other").exists()
    with pytest.raises(ValueError, match="is in the directory"):
        connector.run(tmp_path)
    assert hidden(tmp_path) == set()
    assert run(connector, tmp_path / "folder-exports") is not None


def test_a_connector_can_refuse_the_directory(tmp_path):
    """Before `sync`, and before anything is written."""

    class Local(Fixed):
        def check_directory(self, directory):
            asked.append(directory)
            raise ValueError("this is where I read")

    asked: list[Path] = []
    connector = Local()
    with pytest.raises(ValueError, match="where I read"):
        connector.run(tmp_path / "exports")
    assert asked == [tmp_path / "exports"]
    assert connector.cursors == [] and not (tmp_path / "exports").exists()


def test_a_connector_can_refuse_an_export(tmp_path):
    """Before `sync`. Each export can be in another place, with a link to it."""

    class Local(Fixed):
        def check_directory(self, directory):
            if directory in refused:
                raise ValueError("this is where I read")

    refused: list[Path] = []
    connector = Local()
    exports = []
    for version in ("1", "2"):
        connector.found = [found(version=version)]
        exports.append(run(connector, tmp_path / "exports").path)
    for path in exports:
        refused[:] = [path]
        with pytest.raises(ValueError, match="where I read"):
            connector.run(tmp_path / "exports")
    assert len(connector.cursors) == 2
    assert exports_in(tmp_path / "exports") == exports


def test_an_export_that_is_a_link_into_the_folder(tmp_path):
    """It can have been moved to a place with more room."""
    folder, exports = tmp_path / "folder", tmp_path / "exports"
    write(folder / "a.txt", b"a", 10**18)
    connector = FsConnector(folder, account="x")
    path = run(connector, exports).path
    write(folder / "b.txt", b"b", 10**18)
    for moved in (folder / "archive", tmp_path / "archive"):
        Path(os.path.realpath(path)).rename(moved)
        if path.is_symlink():
            path.unlink()
        os.symlink(moved, path, target_is_directory=True)
        if moved.is_relative_to(folder):
            with pytest.raises(ValueError, match=f"{path.name} is in the folder"):
                connector.run(exports)
    export = run(FsConnector(folder, account="x"), exports)
    assert [v.filename for v in export.records(Version)] == ["b.txt"]


def test_a_folder_that_does_not_exist_takes_no_directory(tmp_path):
    """The run would make it, if the directory is in it."""
    connector = FsConnector(tmp_path / "folder", account="x")
    for directory in (tmp_path / "folder" / "exports", tmp_path / "exports"):
        with pytest.raises(FileNotFoundError):
            connector.check_directory(directory)
        with pytest.raises(FileNotFoundError):
            connector.run(directory)
    assert list(tmp_path.iterdir()) == []


def test_the_exports_are_in_the_folder_by_another_mount(tmp_path, monkeypatch):
    """The directories above them do not show it then, but reading the folder does. A
    test cannot mount anything, so this one hides what is above them."""
    exports = tmp_path / "folder" / "b" / "exports"
    write(tmp_path / "folder" / "a.txt", b"a", 10**18)
    monkeypatch.setattr(mekoria.sdk.fs, "_is_inside", lambda path, directory: False)
    exports.mkdir(parents=True)
    os.symlink(exports, tmp_path / "link", target_is_directory=True)
    for given in (exports, tmp_path / "link"):
        connector = FsConnector(tmp_path / "folder", account="x")
        message = f"exports is the directory .*{given.name}, which"
        with pytest.raises(ValueError, match=message):
            connector.run(given)
        assert exports_in(exports) == [] and hidden(exports) == set()
    # A directory that is gone again hides nothing.
    exports.joinpath(".lock").unlink(missing_ok=True)
    exports.rmdir()
    assert run(connector, tmp_path / "exports") is not None


@pytest.mark.parametrize("met", ["content", "keys"])
def test_one_of_several_directories_is_in_the_folder(met, tmp_path, monkeypatch):
    monkeypatch.setattr(mekoria.sdk.fs, "_is_inside", lambda path, directory: False)
    folder = tmp_path / "folder"
    connector = FsConnector(folder, account="x")
    folder.mkdir()
    for name in ("content", "keys"):
        directory = (folder if name == met else tmp_path) / name
        directory.mkdir()
        connector.check_directory(directory)
    with pytest.raises(ValueError, match=f"{met}, which this program writes to"):
        connector.sync(None)


def test_a_directory_of_another_disk_with_the_same_number(tmp_path, monkeypatch):
    """Each disk numbers its directories from the start."""
    folder, exports = tmp_path / "folder", tmp_path / "exports"
    write(folder / "b" / "c.txt", b"c", 10**18)
    exports.mkdir()
    look, number = os.stat, os.stat(exports).st_ino

    def stat(path, **options):
        status = look(path, **options)
        if path != folder / "b":
            return status
        mode, _, disk, *others = status
        return os.stat_result((mode, number, disk + 1, *others))

    monkeypatch.setattr(os, "stat", stat)
    export = run(FsConnector(folder, account="x"), exports)
    assert export is not None
    assert [v.filename for v in export.records(Version)] == ["c.txt"]


def test_two_spellings_of_the_folder(tmp_path):
    write(tmp_path / "Folder" / "a.txt", b"a", 10**18)
    if not (tmp_path / "folder").exists():
        pytest.skip("this file system tells Folder from folder")
    connector = FsConnector(tmp_path / "Folder", account="x")
    with pytest.raises(ValueError, match="is in the folder"):
        connector.run(tmp_path / "folder" / "exports")


def test_check_and_limits_go_on_from_a_folder(tmp_path, monkeypatch):
    given = []

    def write_export(*arguments, **options):
        given.append(options["check"])
        return mekoria.export.write_export(*arguments, **options)

    monkeypatch.setattr(mekoria.sdk.connector, "write_export", write_export)
    (tmp_path / "folder").mkdir()
    connector = FsConnector(tmp_path / "folder", account="x")
    limits = Limits(model_items=1000)
    result = connector.run(tmp_path / "exports", check=False, limits=limits)
    assert given == [False] and result.export.limits == limits


def test_a_file_that_is_gone_when_it_is_looked_at(tmp_path, monkeypatch):
    write(tmp_path / "folder" / "a.txt", b"a", 10**18)

    class Gone(FsConnector):
        def _files(self):
            yield from super()._files()
            yield ("b.txt",), tmp_path / "folder" / "b.txt"

    connector = Gone(tmp_path / "folder", account="x")
    found, cursor = connector.sync(None)
    assert [one.document for one in found] == ["a.txt"] and list(cursor) == ["a.txt"]
    assert [path.name for path, _ in connector.unreadable] == ["b.txt"]
    # An entry that cannot be looked at does not hide the others of its folder.
    connector = FsConnector(tmp_path / "folder", account="x")
    write(tmp_path / "folder" / "c.txt", b"c", 10**18)

    def is_link(entry):
        if entry.name == "a.txt":
            raise FileNotFoundError(entry.path)
        return False

    monkeypatch.setattr(mekoria.sdk.fs, "_is_link", is_link)
    assert [one.document for one in connector.sync(None)[0]] == ["c.txt"]
    assert [path.name for path, _ in connector.unreadable] == ["a.txt"]


@pytest.mark.parametrize(
    ("system", "version", "is_symlink", "is_junction", "expected"),
    [
        ("posix", (3, 11), True, False, True),
        ("posix", (3, 11), False, True, False),
        ("nt", (3, 11), False, True, True),
        ("nt", (3, 11), False, False, False),
        ("nt", (3, 12), False, True, True),
        ("nt", (3, 12), False, False, False),
    ],
)
def test_links_and_junctions(
    system, version, is_symlink, is_junction, expected, monkeypatch
):
    def stat(follow_symlinks):
        # A file that is gone has no status, and only Windows is asked.
        assert system == "nt"
        return SimpleNamespace(st_reparse_tag=0xA0000003 if is_junction else 0)

    monkeypatch.setattr(sys, "version_info", version)
    monkeypatch.setattr(os, "name", system)
    entry = SimpleNamespace(is_symlink=lambda: is_symlink, stat=stat)
    if version >= (3, 12):
        entry.is_junction = lambda: is_junction
    assert mekoria.sdk.fs._is_link(entry) == expected


def test_a_file_that_changes_after_it_is_listed_is_left_out(tmp_path):
    folder, exports = tmp_path / "folder", tmp_path / "exports"
    write(folder / "a.txt", b"a", 10**18)
    write(folder / "b.txt", b"b", 10**18)

    class Slow(FsConnector):
        def sync(self, cursor):
            result = super().sync(cursor)
            write(folder / "a.txt", b"later", 10**18 + TICK)
            return result

    result = Slow(folder, account="x").run(exports, cell_id=CELL)
    assert [one.found.document for one in result.skipped] == ["a.txt"]
    assert result.skipped[0].reason == "the file changed after it was listed"
    assert [v.filename for v in result.export.records(Version)] == ["b.txt"]
    # The next run records the state that it finds.
    export = run(FsConnector(folder, account="x"), exports)
    [version] = export.records(Version)
    assert version.native_id == f"{10**18 + TICK}:5"
    assert read(exports).read_content(version) == b"later"


@pytest.mark.skipif(
    os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0,
    reason="needs a file that its owner cannot read",
)
def test_what_a_folder_does_not_let_read_is_left_out(tmp_path):
    folder, exports = tmp_path / "folder", tmp_path / "exports"
    write(folder / "a.txt", b"a", 10**18)
    write(folder / "closed.txt", b"closed", 10**18)
    write(folder / "locked" / "b.txt", b"b", 10**18)
    write(folder / "names" / "only" / "c.txt", b"c", 10**18)
    os.chmod(folder / "closed.txt", 0)
    os.chmod(folder / "locked", 0)
    os.chmod(folder / "names", 0o400)
    connector = FsConnector(folder, account="x")
    try:
        result = connector.run(exports, cell_id=CELL)
        assert [one.found.document for one in result.skipped] == ["closed.txt"]
        assert sorted(path for path, _ in connector.unreadable) == [
            folder / "locked",
            folder / "names" / "only",
        ]
        assert [v.filename for v in result.export.records(Version)] == ["a.txt"]
    finally:
        os.chmod(folder / "closed.txt", 0o644)
        os.chmod(folder / "locked", 0o755)
        os.chmod(folder / "names", 0o755)
    export = run(connector, exports)
    assert connector.unreadable == []
    assert sorted(v.filename for v in export.records(Version)) == [
        "b.txt",
        "c.txt",
        "closed.txt",
    ]
    read(exports)


def test_a_folder_that_is_gone(tmp_path):
    with pytest.raises(FileNotFoundError):
        FsConnector(tmp_path / "none", account="x").run(tmp_path / "exports")
    # Also if the exports would be in it: nothing is made.
    with pytest.raises(FileNotFoundError):
        FsConnector(tmp_path / "none", account="x").run(tmp_path / "none" / "exports")
    assert list(tmp_path.iterdir()) == []
    # A folder that goes after the check.
    connector = FsConnector(tmp_path / "folder", account="x")
    (tmp_path / "folder").mkdir()
    run(connector, tmp_path / "exports")
    (tmp_path / "folder").rmdir()
    with pytest.raises(FileNotFoundError):
        connector.sync(None)


def test_another_link_of_windows_is_not_a_junction(monkeypatch):
    monkeypatch.setattr(sys, "version_info", (3, 11))
    monkeypatch.setattr(os, "name", "nt")
    # The tag of a file that is kept in the cloud.
    status = SimpleNamespace(st_reparse_tag=0x9000001A)
    entry = SimpleNamespace(is_symlink=lambda: False, stat=lambda **options: status)
    assert not mekoria.sdk.fs._is_link(entry)


@pytest.mark.parametrize(
    ("name", "encoded"),
    [
        ("見積書.txt", "見積書.txt"),
        ("100%.txt", "100%25.txt"),
        ("report%80.txt", "report%2580.txt"),
        ("report\udc80.txt", "report%80.txt"),
        ("\udcff\udcfe", "%FF%FE"),
        ("a\ufffeb\U0001ffff", "a%EF%BF%BEb%F0%9F%BF%BF"),
        ("\ufdd0", "%EF%B7%90"),
        ("a\nb\x7f", "a\nb\x7f"),
    ],
)
def test_names_of_the_file_system(name, encoded):
    if os.name == "nt" and r"\udc" in repr(name):
        pytest.skip("Windows has no names with bytes that are not UTF-16")
    assert encode_name(name) == encoded
    # A record takes the encoded name.
    assert Labels.model_validate({"x-name": encoded})


def test_a_name_that_is_not_utf_8(tmp_path):
    folder = tmp_path / "folder"
    folder.mkdir()
    try:
        (folder / "report\udc80.txt").write_bytes(b"data")
    except (OSError, UnicodeError):
        pytest.skip("this file system has UTF-8 names only")
    export = run(FsConnector(folder, account="x"), tmp_path / "exports")
    [version] = export.records(Version)
    # Windows has half of a UTF-16 pair there, and no byte.
    expected = "report%ED%B2%80.txt" if os.name == "nt" else "report%80.txt"
    assert version.filename == expected
    assert place_of(export, version) == "v1/content/content"
    assert export.read_content(version) == b"data"
    assert validate([export.path]).result == "valid"
