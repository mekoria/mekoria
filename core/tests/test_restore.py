"""The store of a cell is made again from its exports and a copy of its content."""

import fcntl
import json
import random
import shutil
import threading
from base64 import b64decode
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import psycopg
import pytest
from conftest import APP, CELL, READER, conninfo
from drafts import decision, document, event, person, version
from psycopg import errors
from test_content import (
    REQUEST,
    SHARE,
    SOMEONE,
    after,
    backup,
    check_content,
    contents_of,
    directories,
    keep,
    keeping,
    killed_at,
    master_keys,
    opened,
    relabeled,
    stop_destruction,
    store_other_bytes,
    stored_file,
)
from test_export import exports_in, read
from test_run import Fixed, found

from mekoria import ids
from mekoria.export import RecordFilter
from mekoria.models import AccessEntry, Policy, Tombstone, Version
from mekoria.validate import validate
from mekoria_core import Principal, Reader, Restored, Store, restore_store
from mekoria_core.content import ContentStore, _log_line, _logged
from mekoria_core.keys import KeyDirectory
from mekoria_core.sealing import Damaged
from mekoria_core.vault import Vault

__all__ = ["backup", "keeping", "opened", "stop_destruction"]
"""The fixtures that pytest finds here."""

FILE = document(SHARE, "decided.txt")


@pytest.fixture
def restore(server, new_database) -> Callable[..., tuple[Restored, str]]:
    """Restore a cell into a new database, and return how the app connects to it."""

    def make(exports: Path, place: Path | None = None, **options) -> tuple:
        name = new_database()
        if place is not None:
            options |= directories(place)
        result = restore_store(conninfo(server, name), exports, app_role=APP, **options)
        return result, conninfo(server, name, APP)

    return make


def copy_of(place: Path, to: Path) -> Path:
    """Copy the directories of the content, as a person does for a backup."""
    for name in ("content", "keys"):
        shutil.copytree(place / name, to / name)
    return to


def rows(app: str, table: str, order: str) -> list[tuple]:
    with psycopg.connect(app) as connection:
        found = connection.execute(f"SELECT * FROM mekoria.{table} ORDER BY {order}")
        return found.fetchall()


def is_valid(exports: Path) -> bool:
    report = validate(exports_in(exports))
    assert report.result == "valid", report.failed or report.not_made
    return True


# The records


def test_a_cell_goes_on_from_its_exports(store, app, restore, tmp_path):
    exports = tmp_path / "exports"
    connector = Fixed()
    connector.found = [found("a.txt"), found("b.txt")]
    connector.cursor = {"page": 1}
    store.run(connector)
    store.append([SHARE, SOMEONE, FILE, one := version(FILE)])
    about = event(SOMEONE, one)
    store.append([about, decision(SOMEONE, one)])
    store.append([relabeled(about.id, set={"withdrawn": True})])
    store.export(exports)
    store.append([relabeled(one.id, set={"hold": ["LH-1"]})])
    store.export(exports)
    size = store.size()

    result, new = restore(exports)

    assert result == Restored(CELL, size)
    for table, order in (("record", "seq"), ("export", "created_ns")):
        assert rows(new, table, order) == rows(app, table, order)
    with Store(new) as other:
        assert other.cell_id == CELL
        assert list(other.records()) == list(store.records())
        assert other.export(exports) is None
        # The connector has no cursor, and reads the source from the start.
        connector.found.append(found("c.txt"))
        assert other.run(connector).written == 2
        assert connector.got == [None, None]
        other.append([relabeled(one.id, unset=["hold"])])
        assert other.export(exports) is not None
    assert len(exports_in(exports)) == 3
    assert is_valid(exports)


def test_more_records_than_one_page(store, restore, tmp_path):
    connector = Fixed()
    connector.found = [found("first.txt")]
    store.run(connector)
    store.export(tmp_path / "exports", check=False)
    connector.found = [found(f"{number}.txt") for number in range(2_000)]
    store.run(connector)
    store.export(tmp_path / "exports", check=False)

    result, new = restore(tmp_path / "exports")

    assert result.records == store.size() == 4_003
    with Store(new) as other:
        assert other.run(connector).written == 0


def test_exports_that_a_connector_wrote(restore, tmp_path):
    """They have the content in the clear, and there is no directory with it."""
    connector = Fixed()
    connector.found = [found("a.txt")]
    connector.run(tmp_path / "exports", cell_id=CELL)

    with pytest.raises(ValueError, match="the cell kept content: give the directories"):
        restore(tmp_path / "exports")


def test_a_cell_with_content_and_no_directory_of_it(
    keeping, restore, tmp_path, monkeypatch
):
    """The records after the content do not hide it, on whatever page they are."""
    monkeypatch.setattr("mekoria_core.restore._PAGE", 1)
    keep(keeping, b"one")
    keeping.append([FILE])
    keeping.export(tmp_path / "exports", content=False)

    with pytest.raises(ValueError, match="the cell kept content: give the directories"):
        restore(tmp_path / "exports")


def test_a_reader_sees_nothing_until_the_next_run(
    server, store, new_database, tmp_path
):
    cell = store.cell_id
    connector = Fixed()
    entry = AccessEntry(principal_kind="user", principal="alice")
    connector.found = [found("a.txt", access=(entry,))]
    store.run(connector)
    store.export(tmp_path / "exports")
    name = new_database()
    restore_store(
        conninfo(server, name),
        tmp_path / "exports",
        app_role=APP,
        reader_role=READER,
        access_max_age=timedelta(hours=1),
    )
    alice = [Principal(ids.source_id(cell, "fixed", "a"), "user", "alice")]

    with Reader(conninfo(server, name, READER)) as reader:
        assert list(reader.records(alice)) == []
        with Store(conninfo(server, name, APP)) as other:
            assert other.run(connector).written == 0
        assert [one.type for one in reader.records(alice)] == ["document", "version"]
    [cells] = rows(conninfo(server, name, APP), "cell", "id")
    assert 3_600 * 10**9 in cells


def test_what_a_restore_refuses(server, store, restore, new_database, tmp_path):
    connector = Fixed()
    connector.found = [found("a.txt")]
    store.run(connector)
    everything = RecordFilter(description="all", keeps=lambda record, labels: True)
    store.export(tmp_path / "filtered", filter=everything)
    store.export(tmp_path / "exports")
    connector.found = [found("b.txt")]
    store.run(connector)
    second = store.export(tmp_path / "exports")
    shutil.copytree(tmp_path / "exports", tmp_path / "changed")
    lines = tmp_path / "changed" / second.path.name / "data/records/document.jsonl"
    lines.write_bytes(lines.read_bytes().replace(b'"b.txt"', b'"x.txt"'))
    shutil.copytree(second.path, tmp_path / "part" / second.path.name)
    (tmp_path / "empty").mkdir()

    for name, error, message in (
        ("missing", FileNotFoundError, "is not a directory"),
        ("empty", ValueError, "has no export"),
        ("filtered", ValueError, "the exports have a filter"),
        ("changed", ValueError, "the exports are invalid: "),
        ("part", ValueError, "no full export was given"),
    ):
        with pytest.raises(error, match=message):
            restore(tmp_path / name)
    assert not (tmp_path / "missing").exists()

    empty = conninfo(server, new_database())
    exports = tmp_path / "exports"
    with pytest.raises(ValueError, match="access_max_age"):
        restore_store(empty, exports, app_role=APP, access_max_age=timedelta(0))
    with pytest.raises(ValueError, match="give both content and keys"):
        restore_store(empty, exports, app_role=APP, content=tmp_path)
    # Nothing was made, so this is not refused.
    restore_store(empty, exports, app_role=APP)
    with pytest.raises(errors.DuplicateSchema):
        restore_store(empty, exports, app_role=APP)


# The content


def test_a_cell_with_content(keeping, app, restore, tmp_path):
    one, two, three = keep(keeping, b"one", b"two", b"three")
    [other] = keep(keeping, b"other", name="b.txt")
    keeping.append([FILE, draft := version(FILE, data=b"later")])
    keeping.embed(draft.id, b"later", actor_id=SOMEONE.id)
    keeping.destroy([two.id], actor_id=SOMEONE.id, policy=REQUEST)
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    size = keeping.size()
    copy = copy_of(tmp_path, tmp_path / "copy")
    before = files_of(copy)

    result, new = restore(exports, copy)

    assert result == Restored(CELL, size)
    assert files_of(copy) == before
    for table, order in (
        ("record", "seq"),
        ("export", "created_ns"),
        ("content", "pointer_seq"),
        ("content_key", "version_id"),
        ("content_store", "is_only"),
    ):
        assert rows(new, table, order) == rows(app, table, order)
    with Store(new, **directories(copy)) as store:
        readable = {
            one.id: b"one",
            three.id: b"three",
            other.id: b"other",
            draft.id: b"later",
        }
        assert check_content(store, copy) == readable
        [four] = keep(store, b"four")
        store.destroy([one.id], actor_id=SOMEONE.id, policy=REQUEST)
        del readable[one.id]
        assert check_content(store, copy) == readable | {four.id: b"four"}
        store.export(exports)
        store.export(tmp_path / "with content")
    assert is_valid(exports)
    assert contents_of(read(tmp_path / "with content")) == readable | {four.id: b"four"}


def test_what_was_written_after_the_last_export(keeping, app, restore, tmp_path):
    """The log has these records, also those that have nothing to do with a content."""
    [first, second] = keep(keeping, b"first", b"second")
    keeping.append([FILE, draft := version(FILE, data=b"later")])
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    exported = keeping.size()
    keep(keeping, b"third")
    keep(keeping, b"new", name="new.txt")
    keeping.embed(draft.id, b"later", actor_id=SOMEONE.id)
    keeping.append([decision(SOMEONE, draft), relabeled(FILE.id, set={"hold": ["L"]})])
    [done] = keeping.destroy([second.id], actor_id=SOMEONE.id, policy=REQUEST)
    contents = check_content(keeping, tmp_path)
    size = keeping.size()
    copy = copy_of(tmp_path, tmp_path / "copy")

    result, new = restore(exports, copy)

    assert result == Restored(CELL, size, size - exported)
    for table, order in (("record", "seq"), ("content", "pointer_seq")):
        assert rows(new, table, order) == rows(app, table, order)
    with Store(new, **directories(copy)) as store:
        assert check_content(store, copy) == contents
        assert first.id in contents and second.id not in contents
        assert list(store.records())[-1] == done
        with pytest.raises(ValueError, match="has a hold, 'L'"):
            store.destroy([draft.id], actor_id=SOMEONE.id, policy=REQUEST)
        # The source gives it again, and the cell has it.
        connector = Fixed()
        connector.found = [found("new.txt", f"{exported + 1}.0", content=b"new")]
        assert store.run(connector, keeps=lambda one: True).written == 0
        store.export(exports)
        store.export(tmp_path / "with content")
    assert is_valid(exports)
    assert contents_of(read(tmp_path / "with content")) == contents


RETENTION = Policy(kind="retention", reference="7-years")
RETAINED = {"policy": "7-years", "delete_after": "2021-01-01T00:00:00Z"}


@pytest.mark.parametrize(
    ("before", "since", "policy"),
    [
        ({"set": {"hold": ["LH-1"]}}, {"unset": ["hold"]}, REQUEST),
        (None, {"set": {"retention": RETAINED}}, RETENTION),
    ],
)
def test_a_destruction_that_a_label_allowed(
    before, since, policy, keeping, restore, tmp_path
):
    """The label is newer than the last export too. Without it, no export that has the
    Tombstone is valid."""
    [one] = keep(keeping, b"one")
    if before:
        keeping.append([relabeled(one.id, **before)])
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    keeping.append([relabeled(one.id, **since)])
    keeping.destroy([one.id], actor_id=SOMEONE.id, policy=policy)
    copy = copy_of(tmp_path, tmp_path / "copy")

    _, new = restore(exports, copy)

    with Store(new, **directories(copy)) as store:
        assert check_content(store, copy) == {}
        assert store.export(exports) is not None
    assert is_valid(exports)


def test_a_cell_that_began_to_keep_content_later(
    store, app, restore, tmp_path, monkeypatch
):
    """Its log has the records from before too. The first try to begin was undone, and
    left a log that no key opens."""
    monkeypatch.setattr("mekoria_core.vault._LOG_PAGE", 2)
    store.append([SHARE, SOMEONE, FILE])
    exports = tmp_path / "exports"
    store.export(exports)
    store.append([version(FILE)])
    with monkeypatch.context() as patch, pytest.raises(ConnectionError):
        patch.setattr(Vault, "begin", after(Vault.begin, ConnectionError))
        Store(app, **directories(tmp_path))
    Store(app, **directories(tmp_path)).close()
    copy = copy_of(tmp_path, tmp_path / "copy")

    result, new = restore(exports, copy)

    assert result == Restored(CELL, 4, 1)
    with Store(new, **directories(copy)) as other:
        assert list(other.records()) == list(store.records())
        [one] = keep(other, b"one")
        assert check_content(other, copy) == {one.id: b"one"}


def test_a_cell_that_is_restored_twice(keeping, restore, tmp_path):
    keep(keeping, b"one")
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    keep(keeping, b"new", name="new.txt")
    first = copy_of(tmp_path, tmp_path / "first")

    _, new = restore(exports, first)
    with Store(new, **directories(first)) as store:
        keep(store, b"newer", name="new.txt")
        contents = check_content(store, first)
        records = list(store.records())
    second = copy_of(first, tmp_path / "second")
    result, new = restore(exports, second)

    assert len(contents) == 3
    assert (result.records, result.unreadable) == (len(records), ())
    with Store(new, **directories(second)) as store:
        assert list(store.records()) == records
        assert check_content(store, second) == contents
        store.export(exports)
    assert is_valid(exports)


def test_the_exports_that_have_a_content(keeping, restore, tmp_path):
    [one] = keep(keeping, b"one")
    exports = tmp_path / "exports"
    first = keeping.export(exports).path.name
    copy = copy_of(tmp_path, tmp_path / "copy")

    _, new = restore(exports, copy)

    with Store(new, **directories(copy)) as store:
        assert store.exports_with([one.id]) == [first]


def test_a_copy_that_is_older_than_the_last_export(keeping, restore, tmp_path):
    """It will do as long as it has every content. The next write completes the log."""
    keep(keeping, b"one")
    copy = copy_of(tmp_path, tmp_path / "copy")
    keeping.append([FILE, one := version(FILE)])
    keeping.append([decision(SOMEONE, one)])
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)

    result, new = restore(exports, copy)

    assert result == Restored(CELL, keeping.size())
    with Store(new, **directories(copy)) as store:
        store.append([person(SHARE, "new@example.com")])
        assert set(check_content(store, copy).values()) == {b"one"}
        assert list(store.records())[:-1] == list(keeping.records())


def test_a_copy_that_lacks_a_content_of_the_last_export(keeping, restore, tmp_path):
    """Without that export, it will do."""
    keep(keeping, b"one")
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    records = list(keeping.records())
    copy = copy_of(tmp_path, tmp_path / "copy")
    keep(keeping, b"two")
    keeping.export(exports, content=False)
    with pytest.raises(RuntimeError, match="or leave out the exports that are newer"):
        restore(exports, copy)

    shutil.rmtree(exports_in(exports)[-1])

    _, new = restore(exports, copy)
    with Store(new, **directories(copy)) as store:
        assert list(store.records()) == records
        assert set(check_content(store, copy).values()) == {b"one"}


def test_contents_that_are_damaged(keeping, restore, tmp_path, monkeypatch):
    """They do not keep the others from being used."""
    monkeypatch.setattr("mekoria_core.vault._PAGE", 2)
    versions = keep(keeping, b"file", b"gone", b"key", b"line", b"right", b"changed")
    file, gone, key, line, right, changed = versions
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    [lost] = keep(keeping, b"lost", name="lost.txt")
    copy = copy_of(tmp_path, tmp_path / "copy")
    store_other_bytes(keeping, changed, copy)
    path = stored_file(keeping, file, copy)
    data = path.read_bytes()
    path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    stored_file(keeping, gone, copy).unlink()
    shutil.rmtree(stored_file(keeping, lost, copy).parents[2])
    lines = copy / "content" / "wrapped-keys.jsonl"
    keys = {one["version_id"]: one for one in jsonl(lines) if "version_id" in one}
    text = lines.read_text().replace(keys[key.id]["wrapped"], keys[right.id]["wrapped"])
    lines.write_text(text.replace(json.dumps(keys[line.id]), "damaged"))

    result, new = restore(exports, copy)

    unreadable = (file.id, gone.id, key.id, line.id, changed.id, lost.id)
    assert result.unreadable == unreadable
    with Store(new, **directories(copy)) as store:
        assert store.read_content(right.id) == b"right"
        [other] = keep(store, b"other")
        # The other keys cannot all be encrypted again.
        for id in (other.id, key.id, line.id):
            with pytest.raises(Damaged):
                store.destroy([id], actor_id=SOMEONE.id, policy=REQUEST)
        store.destroy([key.id, line.id], actor_id=SOMEONE.id, policy=REQUEST)
        store.destroy([other.id], actor_id=SOMEONE.id, policy=REQUEST)
        assert store.read_content(right.id) == b"right"
        with pytest.raises(RuntimeError, match="has 0 versions, and the database has"):
            keep(store, b"newer", name="lost.txt")


def test_all_that_is_unreadable_is_destroyed_at_once(keeping, restore, tmp_path):
    """Then an export has the content of the others."""
    one, two, three, right = keep(keeping, b"one", b"two", b"three", b"right")
    keeping.export(tmp_path / "exports", content=False)
    copy = copy_of(tmp_path, tmp_path / "copy")
    stored_file(keeping, three, copy).unlink()
    path = copy / "content" / "wrapped-keys.jsonl"
    lines = path.read_text().splitlines(keepends=True)
    is_damaged = [one.id in line or two.id in line for line in lines]
    assert sum(is_damaged) == 2
    path.write_text(
        "".join(
            "damaged\n" if damaged else line
            for damaged, line in zip(is_damaged, lines, strict=True)
        )
    )

    result, new = restore(tmp_path / "exports", copy)

    assert result.unreadable == (one.id, two.id, three.id)
    with Store(new, **directories(copy)) as store:
        with pytest.raises(Damaged):
            store.export(tmp_path / "with content")
        store.destroy(result.unreadable, actor_id=SOMEONE.id, policy=REQUEST)
        store.export(tmp_path / "with content")
    assert contents_of(read(tmp_path / "with content")) == {right.id: b"right"}


def jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def test_a_directory_of_content_that_does_not_fit(keeping, restore, tmp_path):
    [one] = keep(keeping, b"one")
    old = copy_of(tmp_path, tmp_path / "old")
    keep(keeping, b"two", b"three")
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    [new_one] = keep(keeping, b"new", name="new.txt")

    def changed(name: str) -> Path:
        return copy_of(tmp_path, tmp_path / name)

    keys = changed("no master key")
    shutil.rmtree(keys / "keys" / CELL)
    copies = changed("no copies of the keys")
    (copies / "content" / "wrapped-keys.jsonl").unlink()
    log = changed("no log")
    (log / "content" / "records.jsonl").unlink()
    other = changed("another cell")
    cell = other / "content" / "cell.json"
    cell.write_text(cell.read_text().replace(CELL, ids.uuid7()))
    more = changed("a file that nothing explains")
    path = more / "content" / "records.jsonl"
    path.write_bytes(b"".join(path.read_bytes().splitlines(keepends=True)[:-2]))
    inventory = changed("an inventory that is damaged")
    path = stored_file(keeping, new_one, inventory).parents[2] / "inventory.json"
    path.write_bytes(path.read_bytes() + b" ")
    no_inventory, no_digest = changed("no inventory"), changed("no digest")
    for place, name in (
        (no_inventory, "inventory.json"),
        (no_digest, "inventory.json.sha512"),
    ):
        (stored_file(keeping, one, place).parents[2] / name).unlink()
    missing = tmp_path / "missing"
    # Such as a directory that someone named by mistake.
    (tmp_path / "photos" / "content").mkdir(parents=True)

    for place, error, message in (
        (None, ValueError, "the cell kept content: give the directories"),
        (old, RuntimeError, "older than the last export, and does not have 2 contents"),
        (keys, RuntimeError, "the master key .* is not there"),
        (copies, RuntimeError, "has no copy of the keys"),
        (log, RuntimeError, "records.jsonl is not there"),
        (other, ValueError, "has the content of cell"),
        (more, RuntimeError, f"{new_one.document_id} that its log does not explain"),
        (inventory, RuntimeError, "does not have its digest"),
        (no_inventory, RuntimeError, r"/inventory\.json is missing"),
        (no_digest, RuntimeError, r"/inventory\.json\.sha512 is missing"),
        (missing, ValueError, "does not have the content of a cell"),
        (tmp_path / "photos", ValueError, "does not have the content of a cell"),
    ):
        before = {} if place in (None, missing) else files_of(place)
        with pytest.raises(error, match=message):
            restore(exports, place)
        assert place in (None, missing) or files_of(place) == before
    assert not missing.exists()
    assert list((tmp_path / "photos").rglob("*")) == [tmp_path / "photos" / "content"]
    assert one.id in check_content(keeping, tmp_path)


def test_a_log_that_is_damaged(keeping, restore, tmp_path):
    keep(keeping, b"one")
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    path = tmp_path / "content" / "records.jsonl"
    exported = len(path.read_bytes().splitlines())
    first = keeping.size()
    keeping.append([FILE])
    keeping.append([version(FILE)])
    keep(keeping, b"two")
    lines = path.read_bytes().splitlines(keepends=True)
    # Two lines for each transaction: the records, and that it ended.
    assert len(lines) == exported + 6
    records = list(keeping.records())
    # Its checksum is right, so someone wrote it.
    changed = _logged(lines[exported + 2])
    assert changed is not None and changed.sealed is not None
    seal = _log_line(replace(changed, sealed=b"\x00" + changed.sealed))
    [leaf] = {json.loads(line)["leaf"] for line in lines[-2:]}
    wrong = f"{int(leaf[0], 16) ^ 1:x}{leaf[1:]}".encode()

    for number, line, message in (
        (exported, b"", f"does not have the records from position {first} on"),
        (exported + 2, b"", f"does not have the records from position {first + 1} on"),
        (exported + 2, b"\x00\n", "a line is damaged or missing"),
        (exported + 4, b"", f"does not have the records from position {first + 2} on"),
        (exported + 5, b"\x00\n", "a line is damaged or missing"),
        (exported + 4, lines[-2].replace(leaf.encode(), wrong), "a line is damaged"),
        (exported + 5, lines[-1].replace(leaf.encode(), wrong), "a line is damaged"),
        (exported + 2, seal, f"damaged where it has the records from .* {first + 1} "),
        # These are not needed: the exports have the records.
        (0, b"\x00\n", None),
        (exported - 2, b"\x00\n", None),
        (exported - 1, b"\x00\n", None),
        (exported + 1, b"\x00\n", None),
        (exported + 5, b"", None),
    ):
        copy = copy_of(tmp_path, tmp_path / ids.uuid7())
        damaged = [*lines[:number], line, *lines[number + 1 :]]
        (copy / "content" / "records.jsonl").write_bytes(b"".join(damaged))
        if message is None:
            _, new = restore(exports, copy)
            with Store(new) as store:
                assert list(store.records()) == records
        else:
            with pytest.raises(RuntimeError, match=message):
                restore(exports, copy)


@pytest.mark.parametrize("last", [1, 2])
def test_the_end_of_the_log_is_damaged(last, keeping, restore, tmp_path):
    """The next writer has the records in the database, and writes them again."""
    keep(keeping, b"one")
    keeping.export(tmp_path / "exports", content=False)
    keeping.append([FILE])
    path = tmp_path / "content" / "records.jsonl"
    lines = path.read_bytes().splitlines(keepends=True)
    lines[-last:] = [b"\x00\n"] * last
    path.write_bytes(b"".join(lines))

    keeping.append([version(FILE)])

    _, new = restore(tmp_path / "exports", copy_of(tmp_path, tmp_path / "copy"))
    with Store(new) as store:
        assert list(store.records()) == list(keeping.records())


@pytest.mark.parametrize("last", [1, 2])
def test_an_older_database_and_a_log_whose_end_is_damaged(
    last, keeping, app, backup, tmp_path
):
    """The lines before the damaged ones still show that it is older."""
    keep(keeping, b"one")
    keeping.close()
    old = backup()
    with Store(app, **directories(tmp_path)) as store:
        store.append([FILE])
        store.append([version(FILE)])
    path = tmp_path / "content" / "records.jsonl"
    lines = path.read_bytes().splitlines(keepends=True)
    lines[-last:] = [b"\x00\n"] * last
    path.write_bytes(b"".join(lines))
    files = files_of(tmp_path)

    with Store(old, **directories(tmp_path)) as store:
        with pytest.raises(RuntimeError, match="is from an older backup. Restore"):
            store.append([FILE])

    assert files_of(tmp_path) == files


@pytest.mark.parametrize(
    "data", [b"", b"[]", b"{}", b'{"documents": 1}', b'{"documents": ["a", "b"]}']
)
def test_the_file_that_names_changed_documents_is_damaged(
    data, keeping, restore, tmp_path
):
    """Nothing else says which files a killed writer left."""
    keep(keeping, b"one")
    keeping.export(tmp_path / "exports", content=False)
    (tmp_path / "content" / "changing").write_bytes(data)
    size = keeping.size()

    with pytest.raises(RuntimeError, match=r"content/changing is damaged"):
        restore(tmp_path / "exports", copy_of(tmp_path, tmp_path / "copy"))
    with pytest.raises(RuntimeError, match=r"content/changing is damaged"):
        keeping.append([FILE])

    assert keeping.size() == size


def test_the_file_that_names_the_cell_is_damaged(keeping, app, restore, tmp_path):
    keep(keeping, b"one")
    keeping.export(tmp_path / "exports", content=False)
    copy = copy_of(tmp_path, tmp_path / "copy")
    path = copy / "content" / "cell.json"
    whole = json.loads(path.read_bytes())
    for value in (b"", b"[]", json.dumps({"cell_id": CELL}).encode()):
        path.write_bytes(value)
        with pytest.raises(RuntimeError, match=r"cell\.json is damaged"):
            restore(tmp_path / "exports", copy)
    path.write_text(json.dumps(whole | {"directory_id": 1}))
    with pytest.raises(RuntimeError, match=r"cell\.json is damaged"):
        Store(app, **directories(copy))


def stop(*arguments) -> None:
    raise ConnectionError


@pytest.mark.parametrize("why", ["killed", "full"])
def test_a_transaction_whose_end_is_not_in_the_log(
    why, keeping, app, backup, restore, tmp_path, monkeypatch
):
    """The next writer says there that it ended. Otherwise a database from before it
    would take it for one that was undone, and remove its records."""
    keep(keeping, b"one")
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    keeping.close()
    old = backup()
    with Store(app, **directories(tmp_path)) as store:
        with monkeypatch.context() as patch:
            if why == "killed":
                patch.setattr(ContentStore, "settle", stop)
                with pytest.raises(ConnectionError):
                    keep(store, b"two")
            else:
                append = ContentStore._append

                def full(self, path, lines, *, is_flushed=True) -> None:
                    if not is_flushed:
                        raise OSError("No space left on device")
                    append(self, path, lines)

                patch.setattr(ContentStore, "_append", full)
                keep(store, b"two")
                # A transaction with no record cannot say it either.
                store.append([])
        log = tmp_path / "content" / "records.jsonl"
        changing = tmp_path / "content" / "changing"
        # An older database that is put back now can still tell which files are new.
        assert "sealed" in jsonl(log)[-1] and changing.exists()
        store.append([])
        assert "sealed" not in jsonl(log)[-1] and not changing.exists()
        records = list(store.records())
    files = files_of(tmp_path)

    with Store(old, **directories(tmp_path)) as store:
        with pytest.raises(RuntimeError, match="is from an older backup. Restore"):
            store.append([FILE])
    assert files_of(tmp_path) == files
    _, new = restore(exports, tmp_path)
    with Store(new, **directories(tmp_path)) as store:
        assert list(store.records()) == records
        assert set(check_content(store, tmp_path).values()) == {b"one", b"two"}


@pytest.mark.parametrize("kills", [1, 2])
def test_an_older_database_after_a_writer_was_killed(
    kills, keeping, app, backup, restore, tmp_path, monkeypatch
):
    """The log does not say that the last transaction ended, or the last two. The
    database lacks both, so it is not the one that the writer used."""
    keep(keeping, b"one")
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    keeping.close()
    old = backup()
    with Store(app, **directories(tmp_path)) as store:
        if kills == 1:
            keep(store, b"two")
        for content in (b"two", b"three")[-kills:]:
            with monkeypatch.context() as patch, pytest.raises(ConnectionError):
                patch.setattr(ContentStore, "settle", stop)
                keep(store, content)
        records = list(store.records())
    log = tmp_path / "content" / "records.jsonl"
    assert ["sealed" in line for line in jsonl(log)[-kills:]] == [True] * kills
    files = files_of(tmp_path)

    with Store(old, **directories(tmp_path)) as store:
        with pytest.raises(RuntimeError, match="is from an older backup. Restore"):
            store.append([FILE])
    assert files_of(tmp_path) == files
    _, new = restore(exports, tmp_path)
    with Store(new, **directories(tmp_path)) as store:
        assert list(store.records()) == records
        # The first write of a restored cell says that the last one ended too.
        store.append([])
        assert "sealed" not in jsonl(log)[-1]
        contents = check_content(store, tmp_path)
        assert set(contents.values()) == {b"one", b"two", b"three"}


def test_a_transaction_that_was_undone_leaves_the_log(
    keeping, restore, tmp_path, monkeypatch
):
    """Also if the next one adds no record. Its files are gone then, so a restore must
    not bring back its records."""
    keep(keeping, b"one")
    keeping.export(tmp_path / "exports", content=False)
    with monkeypatch.context() as patch, pytest.raises(ConnectionError):
        patch.setattr(ContentStore, "log", after(ContentStore.log, ConnectionError))
        keep(keeping, b"undone")

    keeping.append([])

    copy = copy_of(tmp_path, tmp_path / "copy")
    result, _ = restore(tmp_path / "exports", copy)
    assert result == Restored(CELL, keeping.size())


def test_a_copy_with_a_transaction_that_was_undone_later(
    keeping, restore, tmp_path, monkeypatch
):
    """The log of the copy ends with it. The cell has other records at its positions."""
    keep(keeping, b"one")
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    with monkeypatch.context() as patch, pytest.raises(ConnectionError):
        patch.setattr(ContentStore, "log", after(ContentStore.log, ConnectionError))
        keep(keeping, b"undone")
    copy = copy_of(tmp_path, tmp_path / "copy")
    keeping.append([FILE])
    keeping.append([person(SHARE, "new@example.com")])
    keeping.export(exports, content=False)
    records = list(keeping.records())

    _, new = restore(exports, copy_of(copy, tmp_path / "restored"))
    with Store(new, **directories(tmp_path / "restored")) as store:
        assert list(store.records()) == records
        store.append([])
        contents = check_content(store, tmp_path / "restored")
        assert set(contents.values()) == {b"one"}

    # The same copy beside the database of the cell.
    for name in ("content", "keys"):
        shutil.rmtree(tmp_path / name)
    copy_of(copy, tmp_path)
    keep(keeping, b"two")
    assert set(check_content(keeping, tmp_path).values()) == {b"one", b"two"}


def test_a_fork_changes_nothing(keeping, app, backup, tmp_path, monkeypatch):
    """The cell went on in two databases. The one that does not fit the directory is
    refused before it removes the last transaction of the other."""
    keep(keeping, b"one")
    keeping.close()
    old = backup()
    with Store(old, **directories(copy_of(tmp_path, tmp_path / "fork"))) as store:
        store.append([person(SHARE, "fork@example.com")])
    with Store(app, **directories(tmp_path)) as store:
        store.append([FILE])
        with monkeypatch.context() as patch, pytest.raises(ConnectionError):
            patch.setattr(ContentStore, "settle", stop)
            store.append([version(FILE)])
    files = files_of(tmp_path)

    with Store(old, **directories(tmp_path)) as store:
        with pytest.raises(RuntimeError, match="they are of two stores"):
            store.append([FILE])

    assert files_of(tmp_path) == files


def test_two_stores_that_went_on_with_a_cell(keeping, app, restore, tmp_path):
    keep(keeping, b"one")
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    copy = copy_of(tmp_path, tmp_path / "copy")
    _, new = restore(exports, copy)
    with Store(new, **directories(copy)) as store:
        store.append([FILE])
    keeping.append([person(SHARE, "new@example.com")])
    files = files_of(copy)

    with Store(app, **directories(copy)) as mixed:
        with pytest.raises(RuntimeError, match="they are of two stores"):
            mixed.append([FILE])
    for _ in range(2):
        keeping.export(exports, content=False)
        with pytest.raises(
            RuntimeError, match="another record at position .* than the"
        ):
            restore(exports, copy)
        # The second time, the log ends before the exports do.
        keeping.append([FILE])
    assert files_of(copy) == files


def test_a_fork_whose_writer_was_killed(keeping, restore, tmp_path, monkeypatch):
    """Its log does not say that the first transaction of its own ended. The next one
    shows it, so this one was not undone."""
    keep(keeping, b"one")
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    copy = copy_of(tmp_path, tmp_path / "copy")
    _, new = restore(exports, copy)
    with Store(new, **directories(copy)) as store:
        store.append([])
        with monkeypatch.context() as patch, pytest.raises(ConnectionError):
            patch.setattr(ContentStore, "settle", stop)
            store.append([FILE])
        store.append([version(FILE)])
    keeping.append([person(SHARE, "new@example.com")])
    keeping.export(exports, content=False)

    with pytest.raises(RuntimeError, match="another record at position .* than the"):
        restore(exports, copy)


def test_an_older_database_that_is_put_back(keeping, app, backup, restore, tmp_path):
    """It knows the last export, and not the last content. It is refused before it can
    do harm, and the cell is restored."""
    keep(keeping, b"old", name="old.txt")
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    keeping.close()
    old = backup()
    connector = Fixed()
    connector.found = [found("new.txt", content=b"new")]
    with Store(app, **directories(tmp_path)) as store:
        store.run(connector, keeps=lambda one: True)
        contents = check_content(store, tmp_path)
    files = files_of(tmp_path)

    with Store(old, **directories(tmp_path)) as store:
        for work in (
            lambda: store.run(connector, keeps=lambda one: True),
            lambda: store.export(exports),
        ):
            with pytest.raises(RuntimeError, match="is from an older backup. Restore"):
                work()
    assert files_of(tmp_path) == files

    _, new = restore(exports, tmp_path)
    with Store(new, **directories(tmp_path)) as store:
        assert check_content(store, tmp_path) == contents
        assert set(contents.values()) == {b"old", b"new"}


@pytest.mark.parametrize("method", ["_current_keys", "begin_destruction", "damaged"])
def test_a_restore_that_is_interrupted(
    method, server, keeping, stop_destruction, new_database, monkeypatch, tmp_path
):
    """The same call does it again."""
    one, two = keep(keeping, b"one", b"two")
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    # The log has the Tombstone, and the copy of the keys has the key.
    stop_destruction(keeping, one.id)
    copy = copy_of(tmp_path, tmp_path / "copy")
    before = files_of(copy / "content")
    name = new_database()

    def again() -> Restored:
        where = conninfo(server, name)
        return restore_store(where, exports, app_role=APP, **directories(copy))

    real = getattr(Vault, method)

    def interrupted(*arguments):
        real(*arguments)
        raise KeyboardInterrupt

    monkeypatch.setattr(Vault, method, interrupted)
    with pytest.raises(KeyboardInterrupt):
        again()
    monkeypatch.undo()

    assert files_of(copy / "content") == before
    assert again().unreadable == ()
    with Store(conninfo(server, name, APP), **directories(copy)) as store:
        store.append([FILE])
        assert check_content(store, copy) == {two.id: b"two"}
        assert len(master_keys(copy)) == 1


def test_a_destruction_that_was_stopped_twice(keeping, restore, tmp_path, monkeypatch):
    """First when the old master key is gone, and the database does not have the
    Tombstone. Then in the next write. A copy that was made then has the Tombstone."""
    one, two = keep(keeping, b"one", b"two")
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    destroy = after(KeyDirectory.destroy_others, ConnectionError)
    for owner, name, method in (
        (KeyDirectory, "destroy_others", destroy),
        (ContentStore, "log", stop),
    ):
        with monkeypatch.context() as patch, pytest.raises(ConnectionError):
            patch.setattr(owner, name, method)
            keeping.destroy([one.id], actor_id=SOMEONE.id, policy=REQUEST)
        assert len(master_keys(tmp_path)) == 1
    copy = copy_of(tmp_path, tmp_path / "copy")

    result, new = restore(exports, copy)

    assert result.unreadable == ()
    with Store(new, **directories(copy)) as store:
        store.append([FILE])
        assert check_content(store, copy) == {two.id: b"two"}
        store.destroy([two.id], actor_id=SOMEONE.id, policy=REQUEST)
        assert check_content(store, copy) == {}


@pytest.mark.parametrize("is_pending", [False, True])
def test_a_damaged_key_and_a_destruction(
    is_pending, keeping, restore, stop_destruction, tmp_path
):
    """The restore has to finish the destruction, or do it again, and encrypts every
    other key once more. The damaged one is no reason to stop."""
    one, two, three = keep(keeping, b"one", b"two", b"three")
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    if is_pending:
        stop_destruction(keeping, one.id)
        copy = copy_of(tmp_path, tmp_path / "copy")
    else:
        copy = copy_of(tmp_path, tmp_path / "copy")
        keeping.destroy([one.id], actor_id=SOMEONE.id, policy=REQUEST)
        keeping.export(exports, content=False)
    path = copy / "content" / "wrapped-keys.jsonl"
    [key] = [
        line["wrapped"] for line in jsonl(path) if line.get("version_id") == two.id
    ]
    wrong = f"{int(key[0], 16) ^ 1:x}{key[1:]}"
    path.write_text(path.read_text().replace(key, wrong))

    result, new = restore(exports, copy)

    assert result.unreadable == (two.id,)
    with Store(new, **directories(copy)) as store:
        store.append([FILE])
        assert store.read_content(three.id) == b"three"
        store.destroy([two.id], actor_id=SOMEONE.id, policy=REQUEST)
        assert check_content(store, copy) == {three.id: b"three"}


def test_a_damaged_key_of_a_version_with_an_event(keeping, restore, tmp_path):
    """Only a Tombstone says that a content with no key was destroyed."""
    [one] = keep(keeping, b"one")
    keeping.append([relabeled(one.id, set={"confidentiality": "restricted"})])
    keeping.export(tmp_path / "exports", content=False)
    copy = copy_of(tmp_path, tmp_path / "copy")
    path = copy / "content" / "wrapped-keys.jsonl"
    first, *_ = path.read_text().splitlines(keepends=True)
    path.write_text(f"{first}damaged\n")

    result, _ = restore(tmp_path / "exports", copy)

    assert result.unreadable == (one.id,)


@pytest.mark.parametrize("lost", ["object", "version"])
def test_a_lost_object_that_a_killed_writer_changed(
    lost, keeping, restore, tmp_path, monkeypatch
):
    """The next writer has nothing to remove there, and goes on."""
    [one] = keep(keeping, b"one")
    before = copy_of(tmp_path, tmp_path / "before")
    keep(keeping, b"two")
    [other] = keep(keeping, b"other", name="other.txt")
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    with monkeypatch.context() as patch, pytest.raises(ConnectionError):
        patch.setattr(ContentStore, "log", stop)
        keep(keeping, b"three")
    copy = copy_of(tmp_path, tmp_path / "copy")
    target = stored_file(keeping, one, copy).parents[2]
    shutil.rmtree(target)
    if lost == "version":
        shutil.copytree(stored_file(keeping, one, before).parents[2], target)
    left = files_of(target)

    result, new = restore(exports, copy)

    assert other.id not in result.unreadable
    with Store(new, **directories(copy)) as store:
        for _ in range(2):
            store.append([])
        assert store.read_content(other.id) == b"other"
    assert files_of(target) == left


@pytest.mark.parametrize("is_missing", [True, False])
def test_an_inventory_that_a_killed_writer_changed(
    is_missing, keeping, restore, tmp_path, monkeypatch
):
    """A writer that removes an object can have removed its inventory first. But the
    cell has a content of this Document, so no writer did, and a file was lost."""
    [one] = keep(keeping, b"one")
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    with monkeypatch.context() as patch, pytest.raises(ConnectionError):
        patch.setattr(ContentStore, "log", stop)
        keep(keeping, b"two")
    path = stored_file(keeping, one, tmp_path).parents[2] / "inventory.json"
    message = r"inventory\.json is damaged"
    if is_missing:
        path.unlink()
        message = f"content lacks the inventory of Document {one.document_id}"
    else:
        path.write_bytes(b"{")

    with pytest.raises(RuntimeError, match=message):
        restore(exports, copy_of(tmp_path, tmp_path / "copy"))

    if is_missing:
        # The cell itself goes on with the other Documents.
        for _ in range(2):
            keeping.append([])
        assert keeping.read_content(one.id) == b"one"


def test_an_older_master_key_that_was_kept(keeping, restore, tmp_path):
    """The copy of the content is older than the destruction, and so is the key. The
    content stays destroyed all the same."""
    one, two = keep(keeping, b"one", b"two")
    old = copy_of(tmp_path, tmp_path / "old")
    [master_key] = master_keys(old)
    keeping.destroy([one.id], actor_id=SOMEONE.id, policy=REQUEST)
    keeping.export(tmp_path / "exports", content=False)

    _, new = restore(tmp_path / "exports", old)

    with Store(new, **directories(old)) as store:
        store.append([FILE])
        assert check_content(store, old) == {two.id: b"two"}
    assert one.id not in (old / "content" / "wrapped-keys.jsonl").read_text()
    [now] = master_keys(old)
    assert now != master_key


def test_the_copies_of_keys_and_records_are_encrypted(keeping, tmp_path):
    keep(keeping, b"one", name="secret name.txt")
    for name, field in (("wrapped-keys.jsonl", "wrapped"), ("records.jsonl", "sealed")):
        path = tmp_path / "content" / name
        assert b"secret" not in path.read_bytes()
        texts = [line[field] for line in jsonl(path) if field in line]
        assert texts
        for text in texts:
            data = bytes.fromhex(text) if field == "wrapped" else b64decode(text)
            assert b"secret" not in data and b"native_id" not in data


@pytest.mark.parametrize("name", ["wrapped-keys.jsonl", "records.jsonl"])
def test_a_line_that_a_writer_did_not_finish(name, keeping, restore, tmp_path):
    keep(keeping, b"one")
    keeping.export(tmp_path / "exports", content=False)
    path = tmp_path / "content" / name
    whole = path.read_bytes()
    for left in (b'{"version_id": "', b"\x00" * 70_000):
        path.write_bytes(path.read_bytes() + left)
        keep(keeping, left[:9])
        assert path.read_bytes().startswith(whole)
        # Every line can be read again.
        assert all(json.loads(line) for line in path.read_bytes().splitlines())
    path.write_bytes(path.read_bytes() + b"{")
    contents = check_content(keeping, tmp_path)
    copy = copy_of(tmp_path, tmp_path / "copy")

    _, new = restore(tmp_path / "exports", copy)

    with Store(new, **directories(copy)) as store:
        assert check_content(store, copy) == contents


@pytest.mark.parametrize("page", [1, 1000])
@pytest.mark.parametrize("is_logged", [False, True])
def test_a_content_that_is_kept_at_the_second_try(
    is_logged, page, keeping, restore, tmp_path, monkeypatch
):
    """The first try left a file and a key, and the database undid it. A copy that was
    made then has the content if the log has it. The key of the second try can be on the
    same page, or on another one."""
    monkeypatch.setattr("mekoria_core.restore._PAGE", page)
    keep(keeping, b"one")
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    connector = Fixed()
    connector.found = [found("new.txt", content=b"new")]

    def run(store: Store) -> int:
        return store.run(connector, keeps=lambda one: True).written

    def nothing(*arguments) -> None:
        pass

    with monkeypatch.context() as patch, pytest.raises(ConnectionError):
        log = ContentStore.log if is_logged else nothing
        patch.setattr(ContentStore, "log", after(log, ConnectionError))
        run(keeping)
    first = copy_of(tmp_path, tmp_path / "first")
    # A transaction with no record, which says nothing about the one before.
    keeping.append([])
    assert run(keeping) == 2
    second = copy_of(tmp_path, tmp_path / "second")

    for copy, written in ((first, 0 if is_logged else 2), (second, 0)):
        result, new = restore(exports, copy)
        assert result.unreadable == ()
        with Store(new, **directories(copy)) as store:
            assert run(store) == written
            keep(store, b"after")
            contents = check_content(store, copy)
            assert set(contents.values()) == {b"one", b"new", b"after"}


@pytest.mark.parametrize("name", ["wrapped-keys.jsonl", "records.jsonl"])
def test_someone_removed_one_of_the_copies(
    name, keeping, restore, tmp_path, monkeypatch
):
    """The next writer makes it again, with everything."""
    monkeypatch.setattr("mekoria_core.vault._LOG_PAGE", 3)
    keep(keeping, b"one", b"two", b"three")
    keeping.export(tmp_path / "exports", content=False)
    (tmp_path / "content" / name).unlink()
    keeping.append([])
    contents = check_content(keeping, tmp_path)
    copy = copy_of(tmp_path, tmp_path / "copy")

    _, new = restore(tmp_path / "exports", copy)

    assert len(contents) == 3
    with Store(new, **directories(copy)) as store:
        assert check_content(store, copy) == contents


@pytest.mark.parametrize("has_end", [True, False])
def test_someone_put_back_older_copies(has_end, keeping, restore, tmp_path):
    """The next writer adds what they lack. The keys are saved again too: the older copy
    does not have all of them."""
    keep(keeping, b"one")
    keeping.export(tmp_path / "exports", content=False)
    names = ("wrapped-keys.jsonl", "records.jsonl")
    keys, log = copies = [tmp_path / "content" / name for name in names]
    older = [path.read_bytes() for path in copies]
    keep(keeping, b"two")
    for path, data in zip(copies, older, strict=True):
        path.write_bytes(data)
    if not has_end:
        log.write_bytes(b"".join(older[1].splitlines(keepends=True)[:-1]))
    keeping.append([])
    assert jsonl(log)[-1]["stop"] == keeping.size() and "sealed" not in jsonl(log)[-1]
    assert len(jsonl(keys)) == 3
    contents = check_content(keeping, tmp_path)
    copy = copy_of(tmp_path, tmp_path / "copy")

    result, new = restore(tmp_path / "exports", copy)

    assert result.unreadable == ()
    assert set(contents.values()) == {b"one", b"two"}
    with Store(new, **directories(copy)) as store:
        assert check_content(store, copy) == contents


def test_an_older_copy_of_the_keys_from_before_a_destruction(
    keeping, restore, tmp_path
):
    """Its first line names a master key that is gone. The next writer saves all the
    keys again, also if it keeps no content."""
    one, two = keep(keeping, b"one", b"two")
    keeping.export(tmp_path / "exports", content=False)
    path = tmp_path / "content" / "wrapped-keys.jsonl"
    older = path.read_bytes()
    keeping.destroy([one.id], actor_id=SOMEONE.id, policy=REQUEST)
    path.write_bytes(older)
    with pytest.raises(RuntimeError, match="the master key .* is not there"):
        restore(tmp_path / "exports", copy_of(tmp_path, tmp_path / "older"))

    keeping.append([])

    copy = copy_of(tmp_path, tmp_path / "copy")
    result, new = restore(tmp_path / "exports", copy)
    assert result.unreadable == ()
    with Store(new, **directories(copy)) as store:
        store.append([FILE])
        assert check_content(store, copy) == {two.id: b"two"}


def test_an_older_database_from_before_a_destruction(
    keeping, app, backup, restore, tmp_path, monkeypatch
):
    """The program was killed when the old master key was gone and the database did not
    have the Tombstone yet. Someone puts back the database and the master key from
    before. The content is there again, also in the next copy of the directory."""
    one, two = keep(keeping, b"one", b"two")
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    keeping.close()
    old, kept = backup(), copy_of(tmp_path, tmp_path / "kept")
    with Store(app, **directories(tmp_path)) as store:
        with monkeypatch.context() as patch, pytest.raises(ConnectionError):
            destroy = after(KeyDirectory.destroy_others, ConnectionError)
            patch.setattr(KeyDirectory, "destroy_others", destroy)
            store.destroy([one.id], actor_id=SOMEONE.id, policy=REQUEST)
    shutil.copytree(kept / "keys", tmp_path / "keys", dirs_exist_ok=True)

    with Store(old, **directories(tmp_path)) as store:
        store.append([FILE])
        contents = check_content(store, tmp_path)
        records = list(store.records())

    assert contents == {one.id: b"one", two.id: b"two"}
    copy = copy_of(tmp_path, tmp_path / "copy")
    result, new = restore(exports, copy)
    assert result.unreadable == ()
    with Store(new, **directories(copy)) as store:
        assert list(store.records()) == records
        assert check_content(store, copy) == contents


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda first: "damaged", "has no copy of the keys"),
        (lambda first: [], "has no copy of the keys"),
        (lambda first: {}, "has no copy of the keys"),
        (lambda first: first | {"master_key_id": 1}, "has no copy of the keys"),
        (
            lambda first: first | {"master_key_id": f"{first['master_key_id'][1:]}x"},
            "has no copy of the keys",
        ),
        (lambda first: first | {"records_key": None}, "has no copy of the keys"),
        (
            lambda first: first | {"records_key": f"{first['records_key'][2:]}00"},
            "the key of the log of the records is damaged",
        ),
    ],
    ids=["text", "list", "empty", "number", "no UUID", "no key", "another key"],
)
def test_the_first_line_of_the_copy_of_the_keys_is_damaged(
    change, message, keeping, restore, tmp_path
):
    """The next writer saves all the keys again, also if it keeps no content."""
    keep(keeping, b"one")
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    path = tmp_path / "content" / "wrapped-keys.jsonl"
    whole = path.read_bytes()
    first, *keys = whole.splitlines(keepends=True)
    line = json.dumps(change(json.loads(first))).encode() + b"\n"
    path.write_bytes(line + b"".join(keys))
    with pytest.raises(RuntimeError, match=message):
        restore(exports, copy_of(tmp_path, tmp_path / "copy"))

    keeping.append([])

    assert path.read_bytes() == whole


def test_an_undone_transaction_of_more_than_one_page(keeping, tmp_path, monkeypatch):
    """The log has it in one line, so the next writer can remove it."""
    monkeypatch.setattr("mekoria_core.vault._LOG_PAGE", 1)
    keep(keeping, b"one")
    log = tmp_path / "content" / "records.jsonl"
    before = len(jsonl(log))
    real = Vault.log

    def undo(self, size: int) -> None:
        real(self, size)
        # `repair` calls this too, before the transaction has a record.
        if len(jsonl(log)) > before:
            raise ConnectionError

    with monkeypatch.context() as patch, pytest.raises(ConnectionError):
        patch.setattr(Vault, "log", undo)
        keep(keeping, b"two", b"three")
    [undone] = jsonl(log)[before:]
    assert undone["stop"] - undone["start"] > 1

    keep(keeping, b"four")

    assert set(check_content(keeping, tmp_path).values()) == {b"one", b"four"}


def test_the_content_is_in_an_earlier_export_only(keeping, restore, tmp_path):
    exports = tmp_path / "exports"
    keep(keeping, b"one")
    keeping.export(exports, content=False)
    keeping.append([FILE])
    keeping.export(exports, content=False)

    with pytest.raises(ValueError, match="the cell kept content: give the directories"):
        restore(exports)


def test_a_newer_file_of_a_document_that_the_log_has(keeping, restore, tmp_path):
    """Such as in a copy that someone made file by file while a program wrote."""
    exports = tmp_path / "exports"
    keep(keeping, b"one")
    keeping.export(exports, content=False)
    log = tmp_path / "content" / "records.jsonl"
    before = log.read_bytes()
    keep(keeping, b"two")
    copy = copy_of(tmp_path, tmp_path / "copy")
    (copy / "content" / "records.jsonl").write_bytes(before)

    with pytest.raises(RuntimeError, match="that its log does not explain"):
        restore(exports, copy)


def test_a_restore_waits_for_a_writer(keeping, restore, tmp_path, monkeypatch):
    keep(keeping, b"one")
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    waits, has_read = threading.Event(), threading.Event()
    lock, saved = ContentStore._lock, ContentStore.saved_keys

    def locking(self, file, how) -> None:
        if Path(file.name).name == ".lock" and how == fcntl.LOCK_EX:
            waits.set()
        lock(self, file, how)

    def reading(self):
        has_read.set()
        return saved(self)

    with ThreadPoolExecutor() as pool:
        with ContentStore(tmp_path / "content").locked():
            monkeypatch.setattr(ContentStore, "_lock", locking)
            monkeypatch.setattr(ContentStore, "saved_keys", reading)
            restoring = pool.submit(restore, exports, tmp_path)
            assert waits.wait(60)
            assert not has_read.wait(0.5)
        result, _ = restoring.result(60)
    assert has_read.is_set() and result.unreadable == ()


def test_a_restore_while_a_store_exports(keeping, restore, tmp_path, monkeypatch):
    """The store has the first lock, and takes the second one next. So the restore must
    not have that while it waits for the first."""
    keep(keeping, b"one")
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    files = ContentStore(tmp_path / "content")
    waits = threading.Event()
    real = ContentStore.in_use

    def in_use(self, *, alone: bool = False):
        if alone:
            waits.set()
        return real(self, alone=alone)

    monkeypatch.setattr(ContentStore, "in_use", in_use)
    with ThreadPoolExecutor() as pool:
        with files.in_use():
            restoring = pool.submit(restore, exports, tmp_path)
            assert waits.wait(60)
            with open(files.directory / ".lock", "ab") as file:
                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        result, _ = restoring.result(60)
    assert result.unreadable == ()


# A copy that was made after a program was killed


@pytest.mark.parametrize("first", range(4))
def test_a_copy_of_a_writer_that_was_killed(first, keeping, app, restore, tmp_path):
    """Before each operation on a file, while it adds to an object and makes another."""
    keep(keeping, b"one")
    keeping.export(tmp_path / "exports", content=False)
    states = set()
    kills = 0
    for number in range(first, 1000, 4):

        def work(number: int = number) -> None:
            with Store(app, **directories(tmp_path)) as store:
                connector = Fixed()
                connector.found = [
                    found("a.txt", f"new {number}", content=b"new"),
                    found(f"{number}.txt", content=b"new"),
                ]
                store.run(connector, keeps=lambda one: True)

        was_killed = killed_at(tmp_path, number, work)
        copy = copy_of(tmp_path, tmp_path / f"copy {number}")
        result, new = restore(tmp_path / "exports", copy)
        assert result.unreadable == ()
        records = list(keeping.records())
        with Store(new, **directories(copy)) as store:
            # All that the database has, and what the log had before the commit.
            assert list(store.records())[: len(records)] == records
            states.add(store.size() - len(records))
            keep(store, b"after")
            check_content(store, copy)
            store.export(copy / "exports")
        assert is_valid(copy / "exports")
        shutil.rmtree(copy)
        if not was_killed:
            break
        kills += 1
    # Two Versions and a Document, or none of them.
    assert states <= {0, 3}
    assert kills > 5


@pytest.mark.parametrize("first", range(2))
def test_a_copy_of_a_destruction_that_was_killed(
    first, keeping, app, restore, tmp_path
):
    """Before each operation on a file. The content is destroyed or it is not."""
    [stays] = keep(keeping, b"stays")
    keeping.export(tmp_path / "exports", content=False)
    outcomes = set()
    for number in range(first, 1000, 2):
        [one] = keep(keeping, b"%d" % number)

        def work(id: str = one.id) -> None:
            with Store(app, **directories(tmp_path)) as store:
                store.destroy([id], actor_id=SOMEONE.id, policy=REQUEST)

        was_killed = killed_at(tmp_path, number, work)
        copy = copy_of(tmp_path, tmp_path / f"copy {number}")
        result, new = restore(tmp_path / "exports", copy)
        assert result.unreadable == ()
        with Store(new, **directories(copy)) as store:
            targets = {
                one.target_id for one in store.records() if isinstance(one, Tombstone)
            }
            store.append([FILE])
            # No older copy of the keys can be read, whatever was done before.
            assert len(master_keys(copy)) == 1
            keep(store, b"after")
            contents = check_content(store, copy)
            assert contents[stays.id] == b"stays"
            assert (one.id in contents) != (one.id in targets)
            outcomes.add((one.id in targets, keeping._vault.find(one.id).is_destroyed))
            store.destroy([stays.id], actor_id=SOMEONE.id, policy=REQUEST)
            store.export(copy / "exports")
        assert is_valid(copy / "exports")
        shutil.rmtree(copy)
        if not was_killed:
            break
    # The database can know of a destruction that the directory does not have yet. The
    # old master key is still there then, so nothing was destroyed.
    assert outcomes == {(False, False), (False, True), (True, True)}


@pytest.mark.parametrize(
    "first", ["inventory.json", "inventory.json.sha512", "v1/content/content"]
)
def test_a_copy_of_a_repair_that_was_killed(
    first, keeping, app, restore, tmp_path, monkeypatch
):
    """A writer was killed after it had made an object, and the next one after it had
    removed the first file of the object. The order of the files is not known."""
    keep(keeping, b"one")
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    contents = check_content(keeping, tmp_path)
    with monkeypatch.context() as patch, pytest.raises(ConnectionError):
        patch.setattr(Vault, "add", after(Vault.add, ConnectionError))
        keep(keeping, b"new", name="new.txt")

    def half(path: Path) -> None:
        (path / first).unlink()
        raise ConnectionError

    with monkeypatch.context() as patch, pytest.raises(ConnectionError):
        patch.setattr(shutil, "rmtree", half)
        keeping.append([FILE])
    copy = copy_of(tmp_path, tmp_path / "copy")

    _, new = restore(exports, copy)

    keeping.close()
    for where, place in ((new, copy), (app, tmp_path)):
        with Store(where, **directories(place)) as store:
            keep(store, b"new", name="new.txt")
            assert check_content(store, place).items() > contents.items()


# Any history


@pytest.mark.parametrize("seed", range(12))
def test_a_random_history(seed, keeping, app, restore, tmp_path):
    """The restored cell has every record at its place, whatever the exports have."""
    chance = random.Random(seed)
    exports = tmp_path / "exports"
    keeping.export(exports, content=False)
    last_export = chance.randrange(40)
    readable, held, retained = set(), set(), set()
    late: dict[str, bytes] = {}
    """The contents that the cell has the digest of only, by the id of the Version."""

    def run(store: Store, step: int, kept: bool) -> None:
        connector = Fixed()
        connector.found = [
            found(
                f"{chance.randrange(5)}.txt", f"{step}.{number}", content=b"%d" % step
            )
            for number in range(chance.randint(1, 3))
        ]
        start = store.size()
        store.run(connector, keeps=lambda one: kept)
        new = [one.id for one in store.records(start) if isinstance(one, Version)]
        if kept:
            readable.update(new)
        else:
            late.update(dict.fromkeys(new, b"%d" % step))

    for step in range(40):
        action = chance.random()
        free = sorted(readable - held)
        if action < 0.3:
            run(keeping, step, chance.random() < 0.7)
        elif action < 0.4 and free:
            chosen = chance.sample(free, chance.randint(1, min(3, len(free))))
            keeping.destroy(chosen, actor_id=SOMEONE.id, policy=REQUEST)
            readable -= set(chosen)
        elif action < 0.5 and retained & set(free):
            id = min(retained & set(free))
            keeping.destroy([id], actor_id=SOMEONE.id, policy=RETENTION)
            readable.remove(id)
        elif action < 0.6 and late:
            id, data = late.popitem()
            keeping.embed(id, data, actor_id=SOMEONE.id)
            readable.add(id)
        elif action < 0.75 and readable:
            id = chance.choice(sorted(readable))
            if chance.random() < 0.4:
                keeping.append([relabeled(id, set={"retention": RETAINED})])
                retained.add(id)
            else:
                change = {"unset": ["hold"]} if id in held else {"set": {"hold": ["L"]}}
                keeping.append([relabeled(id, **change)])
                held ^= {id}
        elif action < 0.85 and step <= last_export:
            keeping.export(exports, content=False)
        elif action < 0.95:

            def work(step: int = step) -> None:
                with Store(app, **directories(tmp_path)) as store:
                    run(store, step, True)

            start = keeping.size()
            killed_at(tmp_path, chance.randrange(80), work)
            # This removes what is left of it, if its transaction was not complete.
            keeping.append([])
            for one in keeping.records(start):
                if isinstance(one, Version):
                    readable.add(one.id)
    with Store(app, **directories(tmp_path)) as store:
        # A store that begins to keep contents removes the files in `work`.
        readable |= {one.id for one in keep(store, b"last")}
    copy = copy_of(tmp_path, tmp_path / "copy")
    contents = check_content(keeping, tmp_path)
    assert contents.keys() == readable

    result, new = restore(exports, copy)

    size, exported = keeping.size(), read(exports).next_seq
    assert result == Restored(CELL, size, size - exported)
    with Store(new, **directories(copy)) as store:
        assert list(store.records()) == list(keeping.records())
        assert check_content(store, copy) == contents
        store.export(exports)
    assert is_valid(exports)


def files_of(place: Path) -> dict[Path, bytes]:
    """The files of the two directories, without the empty ones that lock them."""
    return {
        path: path.read_bytes()
        for path in place.rglob("*")
        if path.is_file() and path.name != ".lock"
    }
