"""The store writes its records as exports that follow the spec."""

import json
import random
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event as Signal

import pytest
from conftest import CELL, conninfo
from drafts import document, event, person, scene, source, version
from psycopg import errors
from test_run import Fixed, found

from mekoria import ids
from mekoria.errors import ExportError
from mekoria.export import Series, series_in
from mekoria.sdk.fs import FsConnector
from mekoria.validate import validate
from mekoria.values import timestamp
from mekoria_core import Store, create_store

FILE = document(source(CELL))


def exports_in(directory: Path) -> list[Path]:
    return sorted(path for path in directory.iterdir() if path.name[0] != ".")


def read(directory: Path) -> Series:
    """Return the series in a directory, after its validation."""
    paths = exports_in(directory)
    report = validate(paths)
    assert report.result == "valid", report.failed
    return Series(paths)


def in_order(series: Series) -> list:
    return sorted(series.records(), key=lambda record: record.seq)


def test_a_full_export_and_incremental_ones(store, tmp_path):
    directory = tmp_path / "new" / "exports"
    first = store.append(scene())
    full = store.export(directory)
    second = store.append([version(FILE, "2")])
    added = store.export(directory)

    assert (full.manifest.scope.range, added.manifest.scope.range) == (
        "full",
        "incremental",
    )
    assert full.manifest.scope.content == "omitted"
    assert full.path == directory / full.manifest.export_id
    assert list(added.records()) == second
    assert in_order(read(directory)) == first + second == list(store.records())


def test_nothing_is_new(store, owner, tmp_path):
    assert store.export(tmp_path) is None
    store.append(scene())
    assert store.export(tmp_path) is not None
    assert store.export(tmp_path) is None

    assert len(exports_in(tmp_path)) == 1
    assert owner.execute("SELECT count(*) FROM mekoria.export").fetchone() == (1,)


def test_what_a_connector_found(store, tmp_path):
    folder = tmp_path / "folder"
    folder.mkdir()
    (folder / "見積書 ¥1,200.txt").write_bytes(b"1")
    connector = FsConnector(folder, account="share")
    store.run(connector)
    store.export(tmp_path / "exports")
    (folder / "b.txt").write_bytes(b"2")
    store.run(connector)
    store.export(tmp_path / "exports")

    assert in_order(read(tmp_path / "exports")) == list(store.records())


def test_two_series(store, tmp_path):
    """Each directory has its own series, and each gets all the records."""
    one, two = tmp_path / "one", tmp_path / "two"
    store.append(scene())
    store.export(one)
    store.append([version(FILE, "2")])
    store.export(two)
    store.append([version(FILE, "3")])
    store.export(one)
    store.export(two)

    assert in_order(read(one)) == in_order(read(two)) == list(store.records())


def test_the_last_export_is_removed(store, tmp_path):
    """The next one builds on the one before, and has the records of both."""
    store.append(scene())
    store.export(tmp_path)
    store.append([version(FILE, "2")])
    shutil.rmtree(store.export(tmp_path).path)
    store.append([version(FILE, "3")])

    assert store.export(tmp_path).manifest.tree.base == 4
    assert in_order(read(tmp_path)) == list(store.records())


# Times


def test_the_records_and_the_exports_have_the_time_of_the_clock(
    store, tmp_path, monkeypatch
):
    """The positions say which records an export covers, and not the times (sections
    3.5 and 6.3)."""
    now = time.time_ns()
    clock = []
    for step in (0, 0, -(10**15), 1, 10**9, -5):
        monkeypatch.setattr(time, "time_ns", lambda now=now + step: now)
        clock.append(timestamp(now + step))
        store.append([source(CELL), person(source(CELL), ids.uuid7())])
        store.export(tmp_path)

    series = read(tmp_path)
    assert [export.manifest.created_at for export in series.exports] == clock
    for export, created_at in zip(series.exports, clock, strict=True):
        assert {record.recorded_at for record in export.records()} == {created_at}
    assert in_order(series) == list(store.records())
    report = validate(exports_in(tmp_path))
    assert report.result == "valid", report.failed
    assert "time-order" in {note.name for note in report.notes}


def test_an_export_that_fails_after_it_began(store, tmp_path, monkeypatch):
    now = time.time_ns()
    monkeypatch.setattr(time, "time_ns", lambda: now)
    store.append(scene())

    def full(*args, **options):
        raise OSError("the disk is full")

    with monkeypatch.context() as broken:
        broken.setattr("mekoria_core.store.write_export", full)
        with pytest.raises(OSError, match="the disk is full"):
            store.export(tmp_path)
    assert exports_in(tmp_path) == []

    [late] = store.append([version(FILE, "2")])
    assert late.recorded_at == timestamp(now)
    # The list of exports has the one that failed, with the same time.
    store.export(tmp_path)
    assert in_order(read(tmp_path)) == list(store.records())


def test_other_stores_write_at_the_same_time(store, app, tmp_path):
    store.append(scene())
    done = Signal()

    def write(writer: int) -> None:
        with Store(app) as other:
            number = 0
            while not done.is_set():
                other.append([version(FILE, f"{writer}-{number}")])
                number += 1

    def export(name: str) -> None:
        with Store(app) as other:
            for _ in range(6):
                other.export(tmp_path / name)

    with ThreadPoolExecutor(6) as pool:
        writers = [pool.submit(write, writer) for writer in range(4)]
        exports = [pool.submit(export, name) for name in ("one", "two")]
        try:
            for one in exports:
                one.result()
        finally:
            done.set()
        for one in writers:
            one.result()

    for name in ("one", "two"):
        store.export(tmp_path / name)
        series = read(tmp_path / name)
        assert len(series.exports) > 3
        assert in_order(series) == list(store.records())


def test_a_store_writes_while_another_one_writes_the_files(
    store, app, tmp_path, monkeypatch
):
    """The lock is held only while the export fixes its records, not while the files
    are written."""
    store.append(scene())
    intact = Store._intact

    def slow(self, start, stop):
        with Store(f"{app} options='-c lock_timeout=2000'") as other:
            other.append([version(FILE, "2")])
        yield from intact(self, start, stop)

    with monkeypatch.context() as patched:
        patched.setattr(Store, "_intact", slow)
        assert store.export(tmp_path).manifest.tree.size == 4
    store.export(tmp_path)
    assert in_order(read(tmp_path)) == list(store.records())


def test_two_exports_into_one_directory(store, app, tmp_path):
    store.append(scene())
    with series_in(tmp_path):
        with Store(app) as other, pytest.raises(BlockingIOError):
            other.export(tmp_path)
    store.export(tmp_path)
    read(tmp_path)


def test_the_store_is_closed_while_it_exports(store, app, tmp_path, monkeypatch):
    """One method runs in another one then, and only one of them says it."""
    store.append(scene())
    intact = Store._intact

    def close_first(self, start: int, stop: int):
        self.close()
        return intact(self, start, stop)

    with monkeypatch.context() as patch:
        patch.setattr(Store, "_intact", close_first)
        with pytest.raises(errors.OperationalError) as caught:
            store.export(tmp_path)
    note = "The store was closed, before this or meanwhile."
    assert caught.value.__notes__ == [note]
    assert exports_in(tmp_path) == []
    with Store(app) as other:
        other.export(tmp_path)
    read(tmp_path)


# What it refuses


def test_the_exports_of_another_cell(store, server, new_database, tmp_path):
    name = new_database()
    cell = create_store(conninfo(server, name), app_role="app")
    with Store(conninfo(server, name, "app")) as other:
        other.append([source(cell)])
        other.export(tmp_path)
    store.append(scene())
    with pytest.raises(ValueError, match=f"of cell {cell}, not {CELL}"):
        store.export(tmp_path)


def test_exports_that_this_store_did_not_write(store, tmp_path):
    """Those of a connector, which have the same cell and the same records."""
    connector = Fixed()
    connector.found = [found("a.txt")]
    connector.run(tmp_path, cell_id=CELL)
    store.run(connector)
    with pytest.raises(ValueError, match="this store did not write this export"):
        store.export(tmp_path)


def test_a_store_that_went_back(store, server, new_database, tmp_path):
    """A database that was restored can give the positions of an export again."""
    drafts = scene()
    store.append(drafts)
    store.export(tmp_path)
    with Store(conninfo(server, new_database("TEMPLATE prepared"), "app")) as restored:
        restored.append(drafts)
        with pytest.raises(ValueError, match="this store did not write this export"):
            restored.export(tmp_path)
        assert restored.export(tmp_path / "other") is not None


@pytest.mark.parametrize("field", ["created_at", "root"])
def test_an_export_that_was_changed(field, store, tmp_path):
    store.append(scene())
    path = store.export(tmp_path).path / "data" / "manifest.json"
    manifest = json.loads(path.read_text())
    if field == "root":
        manifest["tree"]["root"] = "sha512:" + "0" * 128
    else:
        manifest["created_at"] = "2030-01-01T00:00:00Z"
    path.write_text(json.dumps(manifest))
    store.append([version(FILE, "2")])

    with pytest.raises(ValueError, match="it is not as this store wrote it"):
        store.export(tmp_path, check=False)
    assert len(exports_in(tmp_path)) == 1


def test_a_store_whose_last_records_were_removed(store, owner, tmp_path):
    store.append(scene())
    store.export(tmp_path)
    owner.execute("DELETE FROM mekoria.record WHERE seq = 3")
    with pytest.raises(ValueError, match="or the store has changed"):
        store.export(tmp_path)
    store.append([version(FILE, "2")])
    with pytest.raises(ValueError, match="or the store has changed"):
        store.export(tmp_path)
    assert len(exports_in(tmp_path)) == 1


@pytest.mark.parametrize(
    "body",
    [
        # A record, one that does not follow the spec, and no JSON.
        """replace(body, '"/"', '"/other"')""",
        "replace(body, '020-', '020')",
        "'{'",
    ],
)
def test_a_record_that_was_changed_in_the_database(body, store, owner, tmp_path):
    store.append([*scene(), version(FILE, "2")])
    before = owner.execute("SELECT body FROM mekoria.record WHERE seq = 3").fetchone()
    changed = owner.execute(
        f"UPDATE mekoria.record SET body = {body} WHERE seq = 3 RETURNING body"
    ).fetchone()
    assert changed != before
    with pytest.raises(RuntimeError, match="position 3 is not the one"):
        store.export(tmp_path, check=False)
    assert exports_in(tmp_path) == []


def test_an_export_that_the_database_leaves_out(store, owner, tmp_path):
    store.append(scene())
    owner.execute("CREATE RULE skip AS ON INSERT TO mekoria.export DO INSTEAD NOTHING")
    with pytest.raises(RuntimeError, match="did not add the export"):
        store.export(tmp_path)
    assert exports_in(tmp_path) == []


def test_the_exports_are_validated(store, tmp_path):
    """Those before too, if check is not False."""
    store.append(scene())
    first = store.export(tmp_path)
    (first.path / "data" / "extra.txt").write_text("x")
    store.append([version(FILE, "2")])

    with pytest.raises(ExportError):
        store.export(tmp_path)
    assert len(exports_in(tmp_path)) == 1
    assert store.export(tmp_path, check=False) is not None


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE mekoria.export SET size = 0",
        "DELETE FROM mekoria.export",
        "TRUNCATE mekoria.export",
    ],
)
def test_the_app_cannot_change_the_list_of_exports(statement, store, tmp_path):
    store.append(scene())
    store.export(tmp_path)
    with pytest.raises(errors.InsufficientPrivilege):
        store._connection.execute(statement)


def test_two_exports_at_the_same_time(store, tmp_path, monkeypatch):
    """A clock can give the same time twice."""
    now = time.time_ns()
    monkeypatch.setattr(time, "time_ns", lambda: now)
    store.append(scene())
    first = store.export(tmp_path / "one")
    second = store.export(tmp_path / "two")
    store.append([version(FILE, "2")])
    third = store.export(tmp_path / "one")

    exports = [first, second, third]
    assert {one.manifest.created_at for one in exports if one} == {timestamp(now)}
    for name in ("one", "two"):
        assert validate(exports_in(tmp_path / name)).result == "valid"
    assert in_order(read(tmp_path / "one")) == list(store.records())


# All together


@pytest.mark.parametrize("seed", range(10))
def test_a_series_of_random_exports(seed, store, tmp_path, monkeypatch):
    rng = random.Random(seed)
    now = time.time_ns()
    monkeypatch.setattr(time, "time_ns", lambda: now)
    share, someone, file, first = scene()
    store.append([share, someone, file, first])
    targets = [file, first]
    for number in range(40):
        now += rng.choice([0, 0, 1, 10**9, -(10**10)])
        if rng.random() < 0.3:
            store.export(tmp_path / str(rng.randrange(2)))
        elif rng.random() < 0.5:
            targets.append(version(file, str(number + 2), rng.randbytes(2)))
            store.append([targets[-1]])
        else:
            store.append([event(someone, rng.choice(targets))])
    for name in ("0", "1"):
        store.export(tmp_path / name)
        assert in_order(read(tmp_path / name)) == list(store.records())
