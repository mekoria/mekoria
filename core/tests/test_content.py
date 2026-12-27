"""The content of Versions: kept encrypted, exported in the clear, and destroyed."""

import contextlib
import errno
import fcntl
import hashlib
import itertools
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import threading
import time
import tracemalloc
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path

import psycopg
import pytest
from conftest import APP, CELL, READER, conninfo
from drafts import document, person, scene, source, version
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from test_export import exports_in, read
from test_run import SOURCE, Fixed, found, sent

from mekoria import ids
from mekoria.errors import ContentUnavailable
from mekoria.export import Series, writer
from mekoria.models import (
    AccessEntry,
    Decision,
    Embedded,
    Event,
    Fingerprint,
    Labels,
    Policy,
    Record,
    Referenced,
    Tombstone,
    Version,
    read_record,
)
from mekoria.sdk import Draft, make_drafts
from mekoria.sdk.fs import FsConnector
from mekoria.validate import validate
from mekoria.values import instant, sha512, timestamp
from mekoria_core import Reader, Store, create_store
from mekoria_core.content import ContentStore, _try_lock
from mekoria_core.keys import KeyDirectory
from mekoria_core.sealing import Damaged, Sealer
from mekoria_core.vault import Vault

SHARE = source(CELL)
SOMEONE = person(SHARE)
FILE = document(SHARE)
REQUEST = Policy(kind="deletion_request", reference="DR-1")
HIDDEN = {".lock", ".DS_Store"}
OTHER_CELL = "0193d5a0-0000-7000-8000-000000000002"


@pytest.fixture
def opened(app, tmp_path) -> Iterator[Callable[[], Store]]:
    """Open stores with the content of the cell, and close them at the end."""
    stores = []

    def make() -> Store:
        stores.append(Store(app, content=tmp_path / "content", keys=tmp_path / "keys"))
        return stores[-1]

    yield make
    for store in stores:
        store.close()


@pytest.fixture
def keeping(opened) -> Store:
    """A store that keeps content, with a person."""
    store = opened()
    store.append([SHARE, SOMEONE])
    return store


def keep(store: Store, *contents: bytes, name: str = "a.txt") -> list[Version]:
    """Write a Version of a Document with each content, which the cell copies."""
    connector = Fixed()
    start = store.size()
    connector.found = [
        found(name, f"{start}.{number}", content=data, filename=name)
        for number, data in enumerate(contents)
    ]
    store.run(connector, keeps=lambda one: True)
    return [one for one in store.records(start) if isinstance(one, Version)]


def master_keys(directory: Path) -> list[str]:
    """Return the ids of the master keys that the cell has in its directory."""
    return sorted(path.stem for path in (directory / "keys" / CELL).glob("*.key"))


def files_in(directory: Path) -> dict[str, bytes]:
    return {
        path.relative_to(directory).as_posix(): path.read_bytes()
        for path in sorted(directory.rglob("*"))
        if path.is_file() and path.name not in HIDDEN
    }


def check_content(store: Store, directory: Path) -> dict[str, bytes]:
    """Check every file of the content store against the records, as OCFL and the module
    `content` say, and return the content that can be read, by the id of the Version.

    The versions of an object are in the order of the pointer records, and each file
    is named `content`. The log has every record.
    """
    content = directory / "content"
    records = list(store.records())
    destroyed = {one.target_id for one in records if isinstance(one, Tombstone)}
    documents = {one.id: one.document_id for one in records if isinstance(one, Version)}
    expected: dict[str, list] = {}
    for record in records:
        pointer = record.content if isinstance(record, Version | Event) else None
        if isinstance(pointer, Embedded):
            target = record.id if isinstance(record, Version) else record.target_id
            place = (target, pointer, record.recorded_at)
            expected.setdefault(documents[target], []).append(place)

    files = files_in(content / "ocfl")
    directories = {path for path in (content / "ocfl").rglob("*") if path.is_dir()}
    assert all(any(path.iterdir()) for path in directories)
    for name in ("0=ocfl_1.1", "ocfl_layout.json"):
        del files[name]
    del files["extensions/0007-n-tuple-omit-prefix-storage-layout/config.json"]
    for document_id, versions in expected.items():
        root = f"{document_id[:4]}/{document_id[4:8]}/{document_id}"
        data = files.pop(f"{root}/inventory.json")
        inventory = json.loads(data)
        digest = hashlib.sha512(data).hexdigest()
        sidecar = f"{digest}  inventory.json\n".encode()
        assert files.pop(f"{root}/inventory.json.sha512") == sidecar
        assert files.pop(f"{root}/0=ocfl_object_1.1") == b"ocfl_object_1.1\n"
        manifest, blocks = {}, {}
        for number, (target, _, recorded_at) in enumerate(versions, 1):
            kept = store._kept_content().find(target)
            assert kept is not None
            assert (kept.document_id, kept.number) == (document_id, number)
            place = f"v{number}/content/content"
            stored = hashlib.sha512(files.pop(f"{root}/{place}")).hexdigest()
            assert stored not in manifest, "two files are encrypted in the same way"
            manifest[stored] = [place]
            blocks[f"v{number}"] = {
                "created": recorded_at,
                "message": target,
                "state": {stored: ["content"]},
            }
        assert inventory == {
            "id": f"urn:uuid:{document_id}",
            "type": "https://ocfl.io/1.1/spec/#inventory",
            "digestAlgorithm": "sha512",
            "head": f"v{len(versions)}",
            "manifest": manifest,
            "versions": blocks,
        }
    assert files == {}

    assert not (content / "changing").exists()
    left = [path for path in (content / "work").rglob("*") if path.is_file()]
    assert [path for path in left if path.name not in HIDDEN] == []

    vault = store._kept_content()
    copies = dict(vault.files.saved_key_lines())
    assert not expected or vault.files.saved_keys() == vault._current_keys()
    assert records_in_log(vault) == records
    readable = {}
    for versions in expected.values():
        for target, pointer, _ in versions:
            if target in destroyed:
                with pytest.raises(ContentUnavailable, match="intentionally destroyed"):
                    store.read_content(target)
                assert target not in copies
            else:
                readable[target] = store.read_content(target)
                assert sha512(readable[target]) == pointer.digest
                assert copies[target] == vault.find(target).wrapped
    return readable


def records_in_log(vault: Vault) -> list[Record]:
    key = vault.records_key()
    return [
        read_record(body)
        for one, _ in vault.files.logged(0)
        for body in key.unseal(one.sealed)
    ]


def contents_of(series: Series) -> dict[str, bytes]:
    """Return the content that a series has, by the id of the Version."""
    found = {}
    for one in series.records(Version):
        try:
            found[one.id] = series.read_content(one)
        except ContentUnavailable:
            pass
    return found


# Keeping


def test_a_folder(keeping, tmp_path):
    folder = tmp_path / "folder"
    folder.mkdir()
    (folder / "見積書_v3.xlsx").write_bytes(b"one")
    (folder / "b.txt").write_bytes(b"b")
    (folder / "CON.txt").write_bytes(b"a name that Windows has not")
    connector = FsConnector(folder, account="share")
    keeps = {"見積書_v3.xlsx", "CON.txt"}

    keeping.run(connector, keeps=lambda one: one.filename in keeps)
    (folder / "見積書_v3.xlsx").write_bytes(b"three")
    keeping.run(connector, keeps=lambda one: one.filename in keeps)

    pointers: dict[str, list] = {}
    for one in keeping.records():
        if isinstance(one, Version):
            pointers.setdefault(one.filename, []).append(one.content)
    assert pointers == {
        "b.txt": [Fingerprint(digest=sha512(b"b"))],
        "CON.txt": [Embedded(digest=sha512(b"a name that Windows has not"))],
        "見積書_v3.xlsx": [
            Embedded(digest=sha512(b"one")),
            Embedded(digest=sha512(b"three")),
        ],
    }
    found = check_content(keeping, tmp_path)
    assert set(found.values()) == {b"one", b"three", b"a name that Windows has not"}
    # The writer of the export names the files (section 7.3), and the store does not.
    keeping.export(tmp_path / "exports")
    series = read(tmp_path / "exports")
    names = set()
    for one in series.records(Version):
        if path := series.content_path(one):
            names.add((one.filename, path.name))
    assert names == {("CON.txt", "content"), ("見積書_v3.xlsx", "見積書_v3.xlsx")}


@pytest.mark.parametrize("inside", ["content", "keys"])
def test_a_folder_with_a_directory_of_the_store(inside, app, tmp_path):
    """A run would read the files of the store as new ones, and so the master key."""
    folder = tmp_path / "folder"
    folder.mkdir()
    (folder / "a.txt").write_bytes(b"a")
    places = {name: tmp_path / name for name in ("content", "keys")}
    places[inside] = folder / inside
    connector = FsConnector(folder, account="share")
    with Store(app, **places) as store:
        for keeps in (None, lambda one: True):
            with pytest.raises(ValueError, match="is in the folder"):
                store.run(connector, keeps=keeps)
        # Several cells can have their master keys in one directory.
        other_cell = places["keys"] / OTHER_CELL
        other_cell.mkdir()
        for part in (places["content"] / "ocfl", places["keys"] / CELL, other_cell):
            with pytest.raises(ValueError, match="is in the (folder|directory)"):
                store.run(FsConnector(part, account="part"))
        assert store.size() == 0
        (tmp_path / "other").mkdir()
        assert store.run(FsConnector(tmp_path / "other", account="other")).written == 1


@pytest.mark.parametrize(
    "linked", ["content/ocfl", f"keys/{CELL}", f"keys/{OTHER_CELL}"]
)
def test_a_folder_with_a_linked_directory_of_the_store(linked, opened, tmp_path):
    """A directory in `content` or `keys` can be a link to a place with more room, or
    to a safer one."""
    folder, link = tmp_path / "folder", tmp_path / linked
    folder.mkdir()
    store = opened()
    link.mkdir(exist_ok=True)
    link.rename(folder / "moved")
    link.symlink_to(folder / "moved", target_is_directory=True)

    for root in (folder, folder / "moved"):
        with pytest.raises(ValueError, match="is in the (folder|directory)"):
            store.run(FsConnector(root, account="share"))
    assert store.size() == 0


@pytest.mark.parametrize("part", ["content/ocfl", f"keys/{OTHER_CELL}"])
def test_a_folder_with_a_mounted_directory_of_the_store(
    part, opened, tmp_path, monkeypatch
):
    """A directory in `content` or `keys` can be a disk of its own, which the folder has
    by another path. A test cannot mount anything, so this one hides the paths."""
    store = opened()
    (tmp_path / part).mkdir(exist_ok=True)
    monkeypatch.setattr("mekoria.sdk.fs._is_inside", lambda path, directory: False)
    with pytest.raises(ValueError, match="which this program writes to"):
        store.run(FsConnector(tmp_path / part, account="share"))
    assert store.size() == 0


def test_a_folder_with_linked_keys_that_cannot_be_listed(opened, tmp_path):
    """Another user can have made `keys`, for several cells."""
    folder, keys = tmp_path / "folder", tmp_path / "keys"
    folder.mkdir()
    (tmp_path / "other").mkdir()
    store = opened()
    (keys / CELL).rename(folder / "moved")
    (keys / CELL).symlink_to(folder / "moved", target_is_directory=True)
    keys.chmod(0o300)
    try:
        with pytest.raises(ValueError, match="is in the folder"):
            store.run(FsConnector(folder, account="share"))
        assert store.run(FsConnector(tmp_path / "other", account="other")).written == 1
    finally:
        keys.chmod(0o700)


@pytest.mark.parametrize("refused", ["content", "keys"])
def test_a_connector_can_refuse_a_directory_of_the_store(refused, opened, tmp_path):
    """Before its source is read, and before anything is written."""

    class Local(Fixed):
        def check_directory(self, directory: Path) -> None:
            if directory == tmp_path / refused:
                raise ValueError("this is where I read")

    connector = Local()
    store = opened()
    with pytest.raises(ValueError, match="where I read"):
        store.run(connector)
    assert connector.got == [] and store.size() == 0


def test_no_content_is_kept_without_a_choice(keeping, tmp_path):
    connector = Fixed()
    connector.found = [found(content=b"a")]
    assert keeping.run(connector).written == 3
    assert check_content(keeping, tmp_path) == {}


def test_the_files_do_not_show_the_content(keeping, tmp_path):
    text = b"a text that is easy to find " * 5000
    keep(keeping, text, text)

    everything = files_in(tmp_path / "content") | files_in(tmp_path / "keys")
    assert not any(b"easy to find" in data for data in everything.values())
    assert sorted(check_content(keeping, tmp_path).values()) == [text, text]


def test_a_key_is_not_in_a_traceback_or_a_log(keeping):
    files = keeping._vault.files
    staged = files.stage(b"one")
    assert staged.digest in repr(staged)
    assert repr(staged.key) not in repr(staged)
    files.discard(staged)


def test_several_versions_in_one_batch(keeping, tmp_path, monkeypatch):
    monkeypatch.setattr("mekoria_core.store._BATCH", 5)
    data = [b"%d" % number for number in range(12)]
    first = keep(keeping, *data)
    keep(keeping, b"of another file", name="b.txt")
    second = keep(keeping, b"", b"0")

    numbers = [keeping._vault.find(one.id).number for one in first + second]
    assert numbers == list(range(1, 15))
    readable = check_content(keeping, tmp_path)
    assert [readable[one.id] for one in first + second] == [*data, b"", b"0"]


def test_a_version_is_written_with_its_events(keeping, tmp_path, monkeypatch):
    """A batch ends after the last record of a version. The content of the next one is
    not copied by then, so the batch does not remove it."""
    monkeypatch.setattr("mekoria_core.store._BATCH", 3)
    start = keeping.size()
    connector = Fixed()
    events = tuple(sent(f"{number}@example.com", key=str(number)) for number in "123")
    connector.found = [
        found(name, content=name.encode(), events=events[:count])
        for name, count in (("a", 3), ("b", 0), ("c", 1), ("d", 0), ("e", 2))
    ]

    assert keeping.run(connector, keeps=lambda one: True).written == 21

    batches: dict[str, list[str]] = {}
    for one in keeping.records(start):
        batches.setdefault(one.recorded_at, []).append(one.type)
    file, pair = ["document", "version"], ["person", "event"]
    assert list(batches.values()) == [
        ["source", *file, "person", *pair * 3],
        [*file, *file, "event"],
        [*file, *file, "event", "event"],
    ]
    data = {b"a", b"b", b"c", b"d", b"e"}
    assert set(check_content(keeping, tmp_path).values()) == data


def test_a_large_content_is_not_kept_in_memory(keeping, tmp_path):
    """It needs no more memory than a small one."""

    def memory(name: str, data: bytes) -> int:
        (tmp_path / name).write_bytes(data)
        connector = Fixed()
        connector.found = [found(name, content=tmp_path / name)]
        tracemalloc.start()
        keeping.run(connector, keeps=lambda one: True)
        keeping.export(tmp_path / "exports", check=False)
        used = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        return used

    data = random.Random(0).randbytes(1000) * 30_000
    small = memory("small", b"small")

    assert memory("large", data) < small + 5_000_000
    assert set(contents_of(read(tmp_path / "exports")).values()) == {b"small", data}


def test_a_content_that_cannot_be_read(keeping, tmp_path):
    connector = Fixed()
    connector.found = [found("a", content=tmp_path / "missing"), found("b")]

    result = keeping.run(connector, keeps=lambda one: True)

    assert [one.found.document for one in result.skipped] == ["a"]
    assert list(check_content(keeping, tmp_path).values()) == [b"a"]


def test_another_store_writes_the_same_version_first(
    keeping, opened, tmp_path, monkeypatch
):
    connector = Fixed()
    origin = ids.source_id(CELL, connector.kind, connector.account)
    drafts = make_drafts(
        connector,
        origin,
        [found("a")],
        holds=lambda id: False,
        keep=lambda one, document, version: Fingerprint(digest=sha512(b"a")),
    )

    def some() -> Iterator:
        with opened() as other:
            [*_, written] = other.append(one for one in drafts)
            other.embed(written.id, b"a", actor_id=SOMEONE.id)
        yield found("a")
        # The batch is written, and the copy that it did not need is gone.
        work = (tmp_path / "content" / "work").rglob("*")
        assert [path for path in work if path.is_file() and path.name != ".lock"] == []
        yield found("a", "2", content=b"two")

    monkeypatch.setattr("mekoria_core.store._BATCH", 1)
    connector.found = some()
    # It is not held when the content is read: the run asks before that.
    keeping._holds = lambda id: False

    assert keeping.run(connector, keeps=lambda one: True).written == 1
    assert sorted(check_content(keeping, tmp_path).values()) == [b"a", b"two"]


def test_several_stores_keep_versions_of_one_document(opened, keeping, tmp_path):
    def write(number: int) -> None:
        store = opened()
        for step in range(6):
            data = f"{number}.{step}".encode()
            [one] = store.append([version(FILE, data.decode(), data)])
            store.embed(one.id, data, actor_id=SOMEONE.id)

    keeping.append([FILE])
    with ThreadPoolExecutor(5) as pool:
        list(pool.map(write, range(5)))

    assert len(check_content(keeping, tmp_path)) == 30


def test_a_writer_that_loses_its_connection(
    keeping, opened, owner, tmp_path, monkeypatch
):
    """The database lets the next one write then, and this one is still moving files."""
    other = opened()
    lost, ended = threading.Event(), []
    add = ContentStore.add

    def slow(*arguments) -> None:
        monkeypatch.undo()
        pid = keeping._connection.info.backend_pid
        owner.execute("SELECT pg_terminate_backend(%s)", [pid])
        lost.set()
        time.sleep(0.5)
        add(*arguments)
        ended.append("first")

    def write() -> None:
        assert lost.wait(30)
        keep(other, b"second")
        ended.append("second")

    monkeypatch.setattr(ContentStore, "add", slow)
    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(write)
        with pytest.raises(psycopg.OperationalError):
            keep(keeping, b"first")
        waiting.result()

    assert ended == ["first", "second"]
    assert list(check_content(other, tmp_path).values()) == [b"second"]


def test_the_database_refuses_a_content_twice(keeping, app):
    one, _ = keep(keeping, b"one", b"two")
    with psycopg.connect(app, autocommit=True) as connection:
        for number, version_id, seq, name in (
            (1, SOMEONE.id, 0, "content_pkey"),
            (3, one.id, 0, "content_version_id_key"),
            (3, SOMEONE.id, one.seq, "content_pointer_seq_key"),
        ):
            with pytest.raises(psycopg.errors.UniqueViolation, match=name):
                connection.execute(
                    "INSERT INTO mekoria.content VALUES (%s, %s, %s, %s)",
                    [one.document_id, number, version_id, seq],
                )


def test_no_file_is_moved_if_the_database_refuses_a_key(keeping, owner, tmp_path):
    [one] = keep(keeping, b"one")
    files = files_in(tmp_path)
    owner.execute("ALTER TABLE mekoria.content_key ADD CHECK (false) NOT VALID")

    with pytest.raises(psycopg.errors.CheckViolation):
        keep(keeping, b"two")
    assert files_in(tmp_path) == files
    assert check_content(keeping, tmp_path) == {one.id: b"one"}


def test_a_run_that_fails_leaves_no_file(keeping, tmp_path):
    def some() -> Iterator:
        yield found("a")
        raise ConnectionError("the source is gone")

    connector = Fixed()
    connector.found = some()
    with pytest.raises(ConnectionError):
        keeping.run(connector, keeps=lambda one: True)
    assert check_content(keeping, tmp_path) == {}


def test_an_ocfl_validator_accepts_the_stored_objects(keeping, tmp_path):
    """It has no key, so this is what anyone can check."""
    rocfl = shutil.which("rocfl")
    if rocfl is None:
        # An assert would print the environment, secrets included, to the log.
        if os.environ.get("CI"):
            pytest.fail("rocfl is not installed", pytrace=False)
        pytest.skip("rocfl is not installed")

    def run(*arguments: str) -> subprocess.CompletedProcess:
        command = [rocfl, "-r", str(tmp_path / "content" / "ocfl"), *arguments]
        return subprocess.run(command, capture_output=True, text=True)

    one, two = keep(keeping, b"one", b"two")
    keep(keeping, b"three")
    keep(keeping, b"of another file", name="見積書.txt")
    keeping.destroy([one.id], actor_id=SOMEONE.id, policy=REQUEST)

    result = run("validate")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Total objects:   2\n" in result.stdout
    assert "Invalid objects: 0\n" in result.stdout
    # validate accepts an object in the wrong directory, and info does not.
    assert run("info", f"urn:uuid:{one.document_id}").returncode == 0

    file = stored_file(keeping, two, tmp_path)
    file.write_bytes(file.read_bytes() + b"\x00")
    assert run("validate").returncode != 0


# Copying later


def test_a_content_that_is_copied_later(keeping, tmp_path):
    keeping.append([FILE, version(FILE, "1", b"one"), version(FILE, "2", b"two")])
    one, two = (ids.version_id(FILE.id, name) for name in "12")
    keeping.export(tmp_path / "exports")

    later = keeping.embed(two, b"two", actor_id=SOMEONE.id)
    (tmp_path / "one").write_bytes(b"one")
    last = keeping.embed(one, tmp_path / "one", actor_id=SOMEONE.id)
    keeping.export(tmp_path / "exports")

    assert (later.id, later.action, later.target_id) == (
        ids.embedded_id(CELL, two),
        "embedded",
        two,
    )
    assert [event.content for event in (later, last)] == [
        Embedded(digest=sha512(b"two")),
        Embedded(digest=sha512(b"one")),
    ]
    assert keeping.embed(one, b"one", actor_id=SOMEONE.id) is None
    # It says what the cell did, and not what a person did with the file.
    assert list(keeping.events(one)) == []
    assert check_content(keeping, tmp_path) == {one: b"one", two: b"two"}
    assert contents_of(read(tmp_path / "exports")) == {one: b"one", two: b"two"}
    # The cell writes a Tombstone to give up the bytes (section 3.4).
    message = "it withdraws a record of type event with the action embedded"
    with pytest.raises(ValueError, match=message):
        keeping.append([relabeled(later.id, set={"withdrawn": True})])


def test_what_embed_refuses(keeping, tmp_path):
    [kept] = keep(keeping, b"kept")
    keeping.append([FILE, version(FILE, "1", b"one")])
    one = ids.version_id(FILE.id, "1")
    size = keeping.size()

    assert keeping.embed(kept.id, b"kept", actor_id=SOMEONE.id) is None
    for id, content, actor, error, message in (
        (one, b"two", SOMEONE.id, ValueError, "not the bytes of Version"),
        (FILE.id, b"one", SOMEONE.id, ValueError, "the cell has no Version"),
        (ids.uuid7(), b"one", SOMEONE.id, ValueError, "the cell has no Version"),
        (one, b"one", FILE.id, ValueError, "actor_id names a record of type document"),
        (one, b"one", ids.uuid7(), ValueError, "no record before it has this id"),
        (one, tmp_path / "no", SOMEONE.id, FileNotFoundError, "No such file"),
        (one, "a path", SOMEONE.id, TypeError, "content is a str"),
    ):
        with pytest.raises(error, match=message):
            keeping.embed(id, content, actor_id=actor)
    assert keeping.size() == size
    assert check_content(keeping, tmp_path) == {kept.id: b"kept"}
    keeping.destroy([kept.id], actor_id=SOMEONE.id, policy=REQUEST)
    with pytest.raises(ValueError, match="was destroyed"):
        keeping.embed(kept.id, b"kept", actor_id=SOMEONE.id)


# Reading


def test_why_a_content_cannot_be_read(keeping):
    reference = Referenced(uri="git:a", version_id="1", digest=sha512(b"b"))
    keeping.append(
        [FILE, version(FILE, "1", b"a"), version(FILE, "2", content=reference)]
    )
    for name, state in (("1", "fingerprint only"), ("2", "unverified external")):
        with pytest.raises(ContentUnavailable, match=state):
            keeping.read_content(ids.version_id(FILE.id, name))
    with pytest.raises(ValueError, match="the cell has no Version"):
        keeping.read_content(FILE.id)


def test_reading_needs_no_permission_to_write(keeping, app, tmp_path):
    [one] = keep(keeping, b"one")
    paths = [
        path
        for top in directories(tmp_path).values()
        for path in (top, *top.rglob("*"))
    ]
    modes = {path: path.stat().st_mode for path in paths}
    for path in paths:
        path.chmod(0o500 if path.is_dir() else 0o400)
    try:
        with Store(app, **directories(tmp_path)) as other:
            assert other.read_content(one.id) == b"one"
    finally:
        for path, mode in modes.items():
            path.chmod(mode)


def stored_file(store: Store, version: Version, directory: Path) -> Path:
    kept = store._kept_content().find(version.id)
    assert kept is not None
    id = kept.document_id
    root = directory / "content" / "ocfl" / id[:4] / id[4:8] / id
    return root / f"v{kept.number}" / "content" / "content"


@pytest.mark.parametrize("damage", ["changed", "cut", "another", "gone"])
def test_a_stored_file_that_is_damaged(damage, keeping, tmp_path):
    one, two = keep(keeping, b"one", b"two")
    file = stored_file(keeping, one, tmp_path)
    data = file.read_bytes()
    if damage == "changed":
        file.write_bytes(data[:20] + bytes([data[20] ^ 1]) + data[21:])
    elif damage == "cut":
        file.write_bytes(data[:16])
    elif damage == "another":
        shutil.copy(stored_file(keeping, two, tmp_path), file)
    else:
        file.unlink()

    state = "missing" if damage == "gone" else "corrupt"
    with pytest.raises(ContentUnavailable, match=f"is {state}$"):
        keeping.read_content(one.id)
    assert keeping.read_content(two.id) == b"two"
    error = FileNotFoundError if damage == "gone" else RuntimeError
    with pytest.raises(error, match=str(file)):
        keeping.export(tmp_path / "exports")
    assert [path.name for path in (tmp_path / "exports").iterdir()] == [".lock"]


def store_other_bytes(store: Store, version: Version, directory: Path) -> None:
    """Replace a stored file with one that has the right key."""
    vault = store._kept_content()
    kept = vault.find(version.id)
    assert kept is not None and kept.master_key_id and kept.wrapped
    key = vault.keys.open(kept.master_key_id).unwrap(version.id, kept.wrapped)
    with open(stored_file(store, version, directory), "wb") as file:
        sealer = Sealer(file, key)
        sealer.write(b"other bytes")
        sealer.finish()


def test_a_stored_file_with_other_bytes(keeping, tmp_path):
    """Only the digest in the record shows it."""
    [one] = keep(keeping, b"one")
    store_other_bytes(keeping, one, tmp_path)

    with pytest.raises(ContentUnavailable, match="is corrupt$"):
        keeping.read_content(one.id)
    with pytest.raises(ValueError, match=one.id):
        keeping.export(tmp_path / "exports")


def test_a_stored_key_that_is_damaged(keeping, owner, tmp_path):
    one, two = keep(keeping, b"one", b"two")
    owner.execute(
        """
        UPDATE mekoria.content_key
        SET wrapped = set_byte(wrapped, 20, get_byte(wrapped, 20) # 1)
        WHERE version_id = %s
        """,
        [one.id],
    )
    with pytest.raises(ContentUnavailable, match="is corrupt"):
        keeping.read_content(one.id)

    def destroy(version: Version) -> None:
        keeping.destroy([version.id], actor_id=SOMEONE.id, policy=REQUEST)

    # A destruction writes the keys of all the others again.
    current = master_keys(tmp_path)
    for use in (lambda: keeping.export(tmp_path / "exports"), lambda: destroy(two)):
        with pytest.raises(RuntimeError, match=f"key of Version {one.id} is damaged"):
            use()
    assert master_keys(tmp_path) == current
    assert keeping.read_content(two.id) == b"two"
    destroy(one)
    assert check_content(keeping, tmp_path) == {two.id: b"two"}
    assert len(master_keys(tmp_path)) == 1


def test_an_inventory_that_is_damaged(keeping, tmp_path):
    [one] = keep(keeping, b"one")
    size = keeping.size()
    inventory = stored_file(keeping, one, tmp_path).parents[2] / "inventory.json"
    inventory.write_bytes(inventory.read_bytes() + b"\n")

    with pytest.raises(RuntimeError, match="inventory.json does not have its digest"):
        keep(keeping, b"two")
    assert keeping.size() == size


# Exporting


def test_the_exports_of_a_series_are_alike(keeping, opened, app, tmp_path):
    with_content, without = tmp_path / "with", tmp_path / "without"
    for data in (b"one", b"two", b"three"):
        keep(keeping, data)
        first = keeping.export(with_content)
        keeping.export(without, content=False)
    assert first.manifest.scope.content == "included"
    series = read(with_content)
    assert sorted(contents_of(series).values()) == [b"one", b"three", b"two"]
    assert contents_of(read(without)) == {}

    keep(keeping, b"four")
    for directory, content, has in (
        (with_content, False, "have"),
        (without, True, "do not have"),
    ):
        with pytest.raises(ValueError, match=f" {has} the content"):
            keeping.export(directory, content=content)


def test_a_cell_that_begins_to_keep_content(store, opened, tmp_path):
    """The series that it has stays without."""
    store.append(scene())
    store.export(tmp_path / "exports")
    with pytest.raises(ValueError, match="without the directories of the content"):
        store.export(tmp_path / "other", content=True)
    with opened() as other:
        [one] = keep(other, b"one")
        export = other.export(tmp_path / "exports")
        assert export.manifest.scope.content == "omitted"
        other.export(tmp_path / "new")
    assert contents_of(read(tmp_path / "new")) == {one.id: b"one"}
    read(tmp_path / "exports")


# Opening


def test_a_store_without_the_directories_only_reads(keeping, app, tmp_path):
    [one] = keep(keeping, b"one")
    with Store(app) as other:
        assert list(other.records()) == list(keeping.records())
        for write in (
            lambda: other.append([FILE]),
            lambda: other.run(Fixed()),
            lambda: other.export(tmp_path / "exports"),
            lambda: other.export(tmp_path / "plain", content=False),
        ):
            with pytest.raises(ValueError, match="the cell keeps content: open"):
                write()
        for use in (
            lambda: other.read_content(one.id),
            lambda: other.embed(one.id, b"one", actor_id=SOMEONE.id),
            lambda: other.destroy([one.id], actor_id=SOMEONE.id, policy=REQUEST),
            lambda: other.run(Fixed(), keeps=lambda one: True),
        ):
            with pytest.raises(ValueError, match="opened without the directories"):
                use()


def test_directories_that_are_not_those_of_the_cell(keeping, app, tmp_path):
    keep(keeping, b"one")
    content, keys = tmp_path / "content", tmp_path / "keys"
    other = tmp_path / "other"
    other.mkdir()
    again = tmp_path / "again"
    shutil.copytree(content, again)
    value = json.loads((again / "cell.json").read_bytes())
    value["directory_id"] = ids.uuid7()
    (again / "cell.json").write_text(json.dumps(value))
    foreign = tmp_path / "foreign"
    shutil.copytree(content, foreign)
    (foreign / "cell.json").write_text(json.dumps({**value, "cell_id": ids.uuid7()}))

    for directories, error, message in (
        ({"content": content}, ValueError, "give both content and keys"),
        ({"keys": keys}, ValueError, "give both content and keys"),
        ({"content": other, "keys": keys}, ValueError, "not have the content of a"),
        ({"content": again, "keys": keys}, ValueError, "is not the directory that"),
        ({"content": foreign, "keys": keys}, ValueError, "has the content of cell"),
        ({"content": content, "keys": other}, RuntimeError, "the master key .* is not"),
        ({"content": content, "keys": content / "keys"}, ValueError, "not apart"),
        ({"content": keys / "content", "keys": keys}, ValueError, "not apart"),
        ({"content": keys, "keys": keys}, ValueError, "not apart"),
    ):
        with pytest.raises(error, match=message):
            Store(app, **directories)
    assert list(other.iterdir()) == []


def test_a_directory_with_other_files(app, tmp_path):
    (tmp_path / "content").mkdir()
    (tmp_path / "content" / "a.txt").write_bytes(b"a")
    with pytest.raises(ValueError, match="has another file: a.txt"):
        Store(app, content=tmp_path / "content", keys=tmp_path / "keys")
    assert files_in(tmp_path / "content") == {"a.txt": b"a"}


def test_a_directory_that_was_begun_and_looked_at(opened, tmp_path):
    """The Finder leaves a file in each directory that it shows."""
    content = tmp_path / "content"
    ContentStore(content).create(CELL)
    for directory in (content, content / "ocfl"):
        (directory / ".DS_Store").write_bytes(b"a")
    opened()
    assert len(master_keys(tmp_path)) == 1


def test_stores_that_open_first_at_the_same_time(app, owner, tmp_path):
    def make(number: int) -> None:
        Store(app, content=tmp_path / "content", keys=tmp_path / "keys").close()

    with ThreadPoolExecutor(5) as pool:
        list(pool.map(make, range(5)))
    assert len(master_keys(tmp_path)) == 1
    with pytest.raises(ValueError, match="does not have the content of a cell"):
        Store(app, content=tmp_path / "other", keys=tmp_path / "keys")


def test_another_store_begins_first_with_another_directory(
    app, opened, tmp_path, monkeypatch
):
    create = ContentStore.create

    def late(*arguments) -> str:
        """The cell had no content when this store looked, and has some now."""
        monkeypatch.undo()
        opened()
        return create(*arguments)

    monkeypatch.setattr(ContentStore, "create", late)
    with pytest.raises(ValueError, match="other is not the directory that cell"):
        Store(app, content=tmp_path / "other", keys=tmp_path / "keys")
    assert len(master_keys(tmp_path)) == 1


def test_another_store_begins_first_with_another_directory_of_keys(
    app, opened, tmp_path, monkeypatch
):
    create = ContentStore.create

    def late(*arguments) -> str:
        monkeypatch.undo()
        opened()
        return create(*arguments)

    monkeypatch.setattr(ContentStore, "create", late)
    with pytest.raises(RuntimeError, match="the master key .* is not there"):
        Store(app, content=tmp_path / "content", keys=tmp_path / "other")


def test_a_destruction_waits_for_a_store_that_opens(
    keeping, opened, tmp_path, monkeypatch
):
    """It reads which master key is the current one, and then the key."""
    [one] = keep(keeping, b"one")
    reached, done = threading.Event(), []
    open_key = KeyDirectory.open

    def slow(*arguments):
        monkeypatch.undo()
        reached.set()
        time.sleep(0.5)
        assert done == []
        return open_key(*arguments)

    def destroy() -> None:
        assert reached.wait(30)
        done.extend(keeping.destroy([one.id], actor_id=SOMEONE.id, policy=REQUEST))

    monkeypatch.setattr(KeyDirectory, "open", slow)
    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(destroy)
        other = opened()
        waiting.result()
    assert check_content(other, tmp_path) == {}


def test_a_master_key_that_is_another(keeping, opened, tmp_path):
    """Such as an old copy that was put back under the name of the current one."""
    one, two = keep(keeping, b"one", b"two")
    [current] = master_keys(tmp_path)
    file = tmp_path / "keys" / CELL / f"{current}.key"
    key, size = file.read_bytes(), keeping.size()
    file.write_bytes(b"\x07" * 32)
    for use in (
        opened,
        lambda: keep(keeping, b"three"),
        lambda: keeping.read_content(one.id),
        lambda: keeping.destroy([one.id], actor_id=SOMEONE.id, policy=REQUEST),
    ):
        with pytest.raises(RuntimeError, match="does not have the master key with"):
            use()
    assert keeping.size() == size
    file.write_bytes(key)
    assert check_content(keeping, tmp_path) == {one.id: b"one", two.id: b"two"}

    # Before the old one is destroyed, too.
    with keeping._vault.alone(), keeping._writing():
        keeping._vault.begin_destruction([one.id], "[]")
    [new] = set(master_keys(tmp_path)) - {current}
    other = tmp_path / "keys" / CELL / f"{new}.key"
    new_key = other.read_bytes()
    other.write_bytes(b"\x07" * 32)
    with pytest.raises(RuntimeError, match="does not have the master key with"):
        keeping.append([FILE])
    assert file.read_bytes() == key
    other.write_bytes(new_key)
    keeping.append([FILE])
    assert master_keys(tmp_path) == [new]
    assert keeping.read_content(two.id) == b"two"


# An older database


@pytest.fixture
def backup(server, database, new_database) -> Callable[[], str]:
    """Copy the database, which no store has open, and return how to connect."""

    def make() -> str:
        with psycopg.connect(conninfo(server), autocommit=True) as connection:
            connection.execute(
                """
                SELECT pg_terminate_backend(pid, 10000) FROM pg_stat_activity
                WHERE datname = %s
                """,
                [database],
            )
        return conninfo(server, new_database(f"TEMPLATE {database}"), APP)

    return make


@pytest.mark.parametrize("was_killed", [False, True])
def test_a_database_from_before_the_content(
    was_killed, store, app, backup, tmp_path, monkeypatch
):
    """Its first destruction would destroy the master key of all the content. And if a
    writer was killed, it would take the files of that one for files with no record."""
    store.append([SHARE, SOMEONE])
    store.close()
    old = backup()
    with Store(app, **directories(tmp_path)) as new:
        if was_killed:
            monkeypatch.setattr(ContentStore, "settle", lambda self: None)
        [one] = keep(new, b"one")
        monkeypatch.undo()
    files = files_in(tmp_path)
    assert ("content/changing" in files) == was_killed

    with pytest.raises(ValueError, match="content has content, and the database has"):
        Store(old, **directories(tmp_path))
    assert files_in(tmp_path) == files
    with Store(app, **directories(tmp_path)) as new:
        new.append([FILE])
        assert check_content(new, tmp_path) == {one.id: b"one"}


@pytest.mark.parametrize("is_written", [False, True])
def test_a_database_that_is_older_than_the_files(
    is_written, keeping, app, backup, tmp_path, monkeypatch
):
    """A writer was killed, and the database cannot tell which files are right."""
    [one] = keep(keeping, b"one")
    keeping.close()
    old = backup()
    with Store(app, **directories(tmp_path)) as new:
        [two] = keep(new, b"two")
        with monkeypatch.context() as patch:
            # As if it was killed right after its transaction, or right before its end.
            patch.setattr(ContentStore, "settle", lambda self: None)
            if is_written:
                [three] = keep(new, b"three", name="b.txt")
            else:
                patch.setattr(Vault, "add", after(Vault.add, ConnectionError))
                with pytest.raises(ConnectionError):
                    keep(new, b"three", name="b.txt")
    files = files_in(tmp_path / "content")

    with Store(old, **directories(tmp_path)) as restored:
        with pytest.raises(RuntimeError, match="the database is from an older backup"):
            restored.append([FILE])
        assert restored.read_content(one.id) == b"one"
    assert files_in(tmp_path / "content") == files
    expected = {one.id: b"one", two.id: b"two"}
    if is_written:
        expected[three.id] = b"three"
    with Store(app, **directories(tmp_path)) as new:
        new.append([FILE])
        assert check_content(new, tmp_path) == expected


@pytest.mark.parametrize("is_last", [False, True])
def test_a_database_from_before_the_directory_was_made(
    is_last, store, app, backup, tmp_path
):
    """There is no content yet, and the log has a record that the database lacks. The
    cell got it after it had the directory, or it was the last one before that."""
    store.append([SHARE])
    store.close()
    old = backup()
    if is_last:
        with Store(app) as new:
            new.append([SOMEONE])
    with Store(app, **directories(tmp_path)) as new:
        if not is_last:
            new.append([SOMEONE])
        records = list(new.records())
    files = files_in(tmp_path)

    with pytest.raises(RuntimeError, match="the database is from an older backup"):
        Store(old, **directories(tmp_path))
    assert files_in(tmp_path) == files
    with Store(app, **directories(tmp_path)) as new:
        assert records_in_log(new._vault) == records


def test_an_older_database_does_not_finish_a_destruction(
    keeping, app, backup, stop_destruction, tmp_path, monkeypatch
):
    """It is refused before the master key that only older keys need is gone."""
    one, two = keep(keeping, b"one", b"two")
    stop_destruction(keeping, one.id)
    keeping.close()
    old = backup()
    shutil.copytree(tmp_path / "keys", tmp_path / "old" / "keys")
    with Store(app, **directories(tmp_path)) as new:
        new.append([FILE])
        with monkeypatch.context() as patch:
            patch.setattr(ContentStore, "settle", lambda self: None)
            [three] = keep(new, b"three", name="b.txt")
    files = files_in(tmp_path)

    keys = tmp_path / "old" / "keys"
    with Store(old, content=tmp_path / "content", keys=keys) as restored:
        with pytest.raises(RuntimeError, match="the database is from an older backup"):
            restored.append([FILE])
    assert files_in(tmp_path) == files
    assert len(master_keys(tmp_path / "old")) == 2
    with Store(app, **directories(tmp_path)) as new:
        new.append([person(SHARE, "another")])
        expected = {two.id: b"two", three.id: b"three"}
        assert check_content(new, tmp_path) == expected


def after(method: Callable, error: type[BaseException]) -> Callable:
    """Return a method that raises an error when its work is done."""

    def failing(*arguments) -> None:
        method(*arguments)
        raise error

    return failing


def test_an_object_that_does_not_fit_the_database(keeping, owner, tmp_path):
    """As after a backup of only one of the two was restored."""
    [one] = keep(keeping, b"one")
    content = tmp_path / "content"
    shutil.copytree(content / "ocfl", tmp_path / "before")
    keep(keeping, b"two")
    shutil.rmtree(content / "ocfl")
    (tmp_path / "before").rename(content / "ocfl")
    size = keeping.size()

    message = "has 1 versions, and the database has 2 for it"
    with pytest.raises(RuntimeError, match=message):
        keep(keeping, b"three")
    assert keeping.size() == size
    assert keeping.read_content(one.id) == b"one"
    assert not (content / "changing").exists()


# Destroying


def test_a_content_that_is_destroyed(keeping, owner, tmp_path):
    one, two, three = keep(keeping, b"one", b"two", b"three")
    keeping.export(tmp_path / "exports")
    [(old_id,)] = owner.execute("SELECT master_key_id FROM mekoria.content_store")
    old_rows = dict(
        owner.execute("SELECT version_id::text, wrapped FROM mekoria.content_key")
    )
    stored = files_in(tmp_path / "content" / "ocfl")

    [tombstone] = keeping.destroy([two.id], actor_id=SOMEONE.id, policy=REQUEST)

    assert tombstone == list(keeping.records())[-1]
    assert (tombstone.target_id, tombstone.method) == (two.id, "key_deleted")
    assert (tombstone.actor_id, tombstone.policy) == (SOMEONE.id, REQUEST)
    assert tombstone.id[14] == "7"
    assert check_content(keeping, tmp_path) == {one.id: b"one", three.id: b"three"}
    # The encrypted bytes stay, and no key of a copy of the database opens them.
    assert files_in(tmp_path / "content" / "ocfl") == stored
    [new] = master_keys(tmp_path)
    assert new != str(old_id)
    master = KeyDirectory(tmp_path / "keys" / CELL).open(new)
    for id, wrapped in old_rows.items():
        with pytest.raises(Damaged):
            master.unwrap(id, wrapped)
    rows = dict(
        owner.execute("SELECT version_id::text, wrapped FROM mekoria.content_key")
    )
    assert set(rows) == {one.id, three.id}
    # The copy of the keys is for a restore.
    copy = tmp_path / "content" / "wrapped-keys.jsonl"
    first, *lines = [json.loads(line) for line in copy.read_bytes().splitlines()]
    assert first["master_key_id"] == new
    assert {
        line["version_id"]: bytes.fromhex(line["wrapped"]) for line in lines
    } == rows

    keeping.export(tmp_path / "exports")
    keeping.export(tmp_path / "new")
    series = read(tmp_path / "exports")
    assert contents_of(series) == {one.id: b"one", three.id: b"three"}
    assert contents_of(read(tmp_path / "new")) == contents_of(series)


def test_the_exports_with_a_content_that_was_embedded_later(keeping, tmp_path):
    keeping.append([FILE, draft := version(FILE, data=b"later")])
    keeping.export(tmp_path / "exports")
    keeping.embed(draft.id, b"later", actor_id=SOMEONE.id)
    second = keeping.export(tmp_path / "exports")
    assert keeping.exports_with([draft.id]) == [second.path.name]


def test_the_exports_that_still_have_a_content(keeping, tmp_path):
    def export(name: str, **options) -> str:
        return keeping.export(tmp_path / name, **options).path.name

    [one] = keep(keeping, b"one")
    first = export("a")
    export("records only", content=False)
    [two] = keep(keeping, b"two")
    second = export("a")
    both = export("b")
    keeping.destroy([one.id], actor_id=SOMEONE.id, policy=REQUEST)
    export("a")
    after = export("c")

    def having(*versions: Version) -> set[str]:
        """Read the exports themselves."""
        found = set()
        for name in "abc":
            series = read(tmp_path / name)
            for wanted in versions:
                path = series.content_path(
                    next(one for one in series.records(Version) if one == wanted)
                )
                if path is not None and path.exists():
                    found |= {one for one in path.parts if one in known}
        return found

    known = {first, second, both, after}
    assert keeping.exports_with([one.id]) == [first, both]
    assert keeping.exports_with([two.id]) == [second, both, after]
    assert keeping.exports_with([one.id, two.id]) == [first, second, both, after]
    assert having(one) == {first, both}
    assert having(two) == {second, both, after}
    assert keeping.exports_with([ids.uuid7()]) == keeping.exports_with([]) == []


def test_a_key_that_the_database_leaves_out(keeping, owner, tmp_path):
    """Otherwise a destruction would destroy a content that nobody named."""
    one, two, three = keep(keeping, b"one", b"two", b"three")
    owner.execute(
        f"""
        CREATE FUNCTION skip() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN
            IF new.version_id = ''{two.id}'' THEN RETURN NULL; END IF;
            RETURN new;
        END'
        """
    )
    owner.execute(
        """
        CREATE TRIGGER skip BEFORE INSERT ON mekoria.content_key
        FOR EACH ROW EXECUTE FUNCTION skip()
        """
    )
    with pytest.raises(RuntimeError, match="added 1 of 2 keys"):
        keeping.destroy([one.id], actor_id=SOMEONE.id, policy=REQUEST)

    readable = {one.id: b"one", two.id: b"two", three.id: b"three"}
    assert check_content(keeping, tmp_path) == readable


def relabeled(target: str, **changes: object) -> Draft:
    fields = {"action": "relabeled", "actor_id": SOMEONE.id, "target_id": target}
    return Draft(Event, ids.uuid7(), {**fields, "changes": changes})


def retained(store: Store, name: str, **label: str) -> str:
    """Keep a content with a retention label, and return the id of its Version."""
    connector = Fixed()
    labels = Labels(retention={"policy": "7-years", **label})
    connector.found = [found(name, labels=labels, content=name.encode())]
    store.run(connector, keeps=lambda one: True)
    return list(store.records())[-1].id


def test_a_retention_policy(keeping, tmp_path):
    over = retained(keeping, "over", delete_after="2025-01-01T00:00:00Z")
    without = retained(keeping, "without")
    later = retained(keeping, "later", delete_after="2999-01-01T00:00:00Z")
    # In five hours. As a text, it is four hours before the time of the Tombstone.
    zone = timezone(timedelta(hours=-9))
    until = (datetime.now(zone) + timedelta(hours=5)).isoformat(timespec="seconds")
    soon = retained(keeping, "soon", delete_after=until)
    [other] = keep(keeping, b"other")
    policy = Policy(kind="retention", reference="7-years")
    wrong = Policy(kind="retention", reference="10-years")
    size = keeping.size()

    for ids_, given, message in (
        ([over], wrong, f"the policy is '10-years', and the version {over} has '7-y"),
        ([over, later], policy, f"{later} ends at 2999-01-01T00:00:00Z"),
        ([later, over], policy, f"{later} ends at 2999-01-01T00:00:00Z"),
        ([soon], policy, f"{soon} ends at {until}"),
        ([over, other.id], policy, f"the version {other.id} has no retention label"),
    ):
        with pytest.raises(ValueError, match=message):
            keeping.destroy(ids_, actor_id=SOMEONE.id, policy=given)
    assert keeping.size() == size
    assert len(check_content(keeping, tmp_path)) == 5

    tombstones = keeping.destroy([over, without], actor_id=SOMEONE.id, policy=policy)
    assert [one.id for one in tombstones] == [
        ids.tombstone_id(CELL, "key_deleted", id) for id in (over, without)
    ]
    keeping.destroy([later, soon], actor_id=SOMEONE.id, policy=REQUEST)
    assert check_content(keeping, tmp_path) == {other.id: b"other"}
    keeping.export(tmp_path / "exports")
    read(tmp_path / "exports")


@pytest.mark.parametrize(
    "policy", [REQUEST, Policy(kind="retention", reference="7-years")]
)
def test_a_hold(keeping, tmp_path, policy):
    one, two = keep(keeping, b"one", b"two")
    file = one.document_id

    def change(target: str, **changes: object) -> None:
        keeping.append([relabeled(target, **changes)])

    def is_held(version: Version) -> bool:
        try:
            keeping.destroy([version.id], actor_id=SOMEONE.id, policy=policy)
        except ValueError as error:
            assert "has a hold, 'LH-" in str(error)
            return True
        return False

    for target in (one.id, two.id):
        change(target, set={"retention": {"policy": "7-years"}})
    change(one.id, set={"hold": ["LH-1", "LH-2"]})
    assert is_held(one)
    change(one.id, set={"hold": ["LH-2"]})
    change(file, set={"hold": ["LH-3"]})
    assert is_held(one) and is_held(two)
    change(one.id, unset=["hold"])
    assert is_held(one)
    change(file, unset=["hold"])
    assert check_content(keeping, tmp_path) == {one.id: b"one", two.id: b"two"}
    change(two.id, set={"hold": ["LH-4"]})
    assert not is_held(one) and is_held(two)
    assert check_content(keeping, tmp_path) == {two.id: b"two"}
    keeping.export(tmp_path / "exports")
    read(tmp_path / "exports")


def test_what_destroy_refuses(keeping, tmp_path):
    one, two = keep(keeping, b"one", b"two")
    keeping.append([FILE, version(FILE, "1", b"fingerprint")])
    keeping.destroy([two.id], actor_id=SOMEONE.id, policy=REQUEST)
    size, keys = keeping.size(), files_in(tmp_path / "keys")

    for ids_, actor, message in (
        ([one.id, two.id], SOMEONE.id, "was destroyed before"),
        ([one.id, ids.version_id(FILE.id, "1")], SOMEONE.id, "the cell does not have"),
        ([one.id, FILE.id], SOMEONE.id, "the cell has no Version"),
        ([one.id], FILE.id, "actor_id names a record of type document"),
        ([one.id], ids.uuid7(), "no record before it has this id"),
    ):
        with pytest.raises(ValueError, match=message):
            keeping.destroy(ids_, actor_id=actor, policy=REQUEST)
    assert keeping.destroy([], actor_id=SOMEONE.id, policy=REQUEST) == []
    assert (keeping.size(), files_in(tmp_path / "keys")) == (size, keys)
    assert check_content(keeping, tmp_path) == {one.id: b"one"}


def test_more_keys_than_one_page(keeping, tmp_path, monkeypatch):
    monkeypatch.setattr("mekoria_core.vault._PAGE", 3)
    versions = keep(keeping, *(b"%d" % number for number in range(11)))
    chosen = [one.id for one in versions[::4]]

    tombstones = keeping.destroy(chosen + chosen, actor_id=SOMEONE.id, policy=REQUEST)

    assert [one.target_id for one in tombstones] == chosen
    assert len(check_content(keeping, tmp_path)) == 8
    keeping.destroy(
        [one.id for one in versions if one.id not in chosen],
        actor_id=SOMEONE.id,
        policy=REQUEST,
    )
    assert check_content(keeping, tmp_path) == {}
    [last] = keep(keeping, b"after")
    assert check_content(keeping, tmp_path) == {last.id: b"after"}


def test_the_clock_goes_back_while_a_content_is_destroyed(
    keeping, tmp_path, monkeypatch
):
    """The Tombstone occurred when the retention was checked, and is not earlier than
    its end. It is recorded with the time of the clock."""
    now = time.time_ns()
    after = timestamp(now + 10**9)
    over = retained(keeping, "over", delete_after=after)
    # It is read once for the check, and later for the Tombstone.
    times = iter([now + 2 * 10**9])
    monkeypatch.setattr(time, "time_ns", lambda: next(times, now))

    policy = Policy(kind="retention", reference="7-years")
    [tombstone] = keeping.destroy([over], actor_id=SOMEONE.id, policy=policy)

    assert tombstone.occurred_at == timestamp(now + 2 * 10**9)
    assert tombstone.recorded_at == timestamp(now)
    keeping.export(tmp_path / "exports")
    report = validate(exports_in(tmp_path / "exports"))
    assert report.result == "valid", report.failed
    assert "time-order" in {note.name for note in report.notes}


def test_a_clock_that_was_wrong_once_ends_no_retention(keeping, tmp_path, monkeypatch):
    """The records have the time of the clock, so a later one is not later than the
    wrong one."""
    now, hour = time.time_ns(), 3600 * 10**9
    over = retained(keeping, "over", delete_after=timestamp(now - hour))
    later = retained(keeping, "later", delete_after=timestamp(now + hour))
    with monkeypatch.context() as patch:
        patch.setattr(time, "time_ns", lambda: now + 2 * hour)
        keeping.append([FILE])

    policy = Policy(kind="retention", reference="7-years")
    with pytest.raises(ValueError, match=f"the retention of the version {later} ends"):
        keeping.destroy([over, later], actor_id=SOMEONE.id, policy=policy)
    keeping.destroy([over], actor_id=SOMEONE.id, policy=policy)
    assert check_content(keeping, tmp_path) == {later: b"later"}


def test_the_clock_jumps_after_the_time_of_a_tombstone_was_read(keeping, monkeypatch):
    """The Tombstone would be earlier than the end of the retention."""
    now, hour = time.time_ns(), 3600 * 10**9
    later = retained(keeping, "later", delete_after=timestamp(now + hour))
    times = iter([now])
    monkeypatch.setattr(time, "time_ns", lambda: next(times, now + 2 * hour))

    policy = Policy(kind="retention", reference="7-years")
    with pytest.raises(ValueError, match=f"the retention of the version {later} ends"):
        keeping.destroy([later], actor_id=SOMEONE.id, policy=policy)
    assert keeping.read_content(later) == b"later"


def test_a_destruction_waits_for_an_export(keeping, opened, tmp_path):
    """The export has the content, and its Tombstone is later."""
    [one] = keep(keeping, b"one")
    other = opened()
    reached, done = threading.Event(), []
    open_content = keeping._open_content

    def slow(version: Version):
        reached.set()
        time.sleep(0.5)
        assert done == []
        return open_content(version)

    keeping._open_content = slow

    def destroy() -> None:
        reached.wait()
        done.extend(other.destroy([one.id], actor_id=SOMEONE.id, policy=REQUEST))

    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(destroy)
        export = keeping.export(tmp_path / "exports")
        waiting.result()

    # It comes after the export (section 6.3), and its time does not disagree.
    assert done[0].seq >= export.manifest.tree.size
    assert instant(done[0].occurred_at) > instant(export.manifest.created_at)
    assert export.read_content(next(iter(export.records(Version)))) == b"one"
    keeping.export(tmp_path / "exports")
    assert contents_of(read(tmp_path / "exports")) == {}


def test_a_destruction_waits_for_an_export_that_lost_its_connection(
    keeping, opened, owner, tmp_path, monkeypatch
):
    """The lock in the database is gone, and the one in the directory is not."""
    [one] = keep(keeping, b"one")
    other = opened()
    reached, done = threading.Event(), []
    validate = writer.validate

    def slow(*arguments, **options):
        """All of the content is written, so the export needs the database no more."""
        monkeypatch.undo()
        pid = keeping._connection.info.backend_pid
        owner.execute("SELECT pg_terminate_backend(%s, 10000)", [pid])
        reached.set()
        time.sleep(0.5)
        assert done == []
        return validate(*arguments, **options)

    def destroy() -> list[str]:
        assert reached.wait(30)
        done.extend(other.destroy([one.id], actor_id=SOMEONE.id, policy=REQUEST))
        return os.listdir(tmp_path / "exports")

    monkeypatch.setattr(writer, "validate", slow)
    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(destroy)
        # The export is there, so this says so. The next use of the store does not work.
        export = keeping.export(tmp_path / "exports")
        assert export.path.name in waiting.result()

    assert done[0].seq >= export.manifest.tree.size
    assert instant(done[0].occurred_at) > instant(export.manifest.created_at)
    with pytest.raises(psycopg.OperationalError):
        keeping.size()
    other.export(tmp_path / "exports")
    assert contents_of(read(tmp_path / "exports")) == {}


def test_a_destruction_waits_for_a_reader(keeping, opened):
    [one] = keep(keeping, b"one")
    other = opened()
    reached, done = threading.Event(), []
    open_content = keeping._vault.open

    def slow(kept):
        reached.set()
        time.sleep(0.5)
        assert done == []
        return open_content(kept)

    keeping._vault.open = slow

    def destroy() -> None:
        assert reached.wait(30)
        done.extend(other.destroy([one.id], actor_id=SOMEONE.id, policy=REQUEST))

    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(destroy)
        assert keeping.read_content(one.id) == b"one"
        waiting.result()
    with pytest.raises(ContentUnavailable, match="intentionally destroyed"):
        keeping.read_content(one.id)


@pytest.fixture
def stop_destruction(monkeypatch) -> Callable[[Store, str], None]:
    """Begin to destroy a content, and stop when its key is gone. The old master key
    is still there, and the Tombstone is not."""

    def full(*_) -> None:
        raise OSError("No space left on device")

    def stop(store: Store, id: str) -> None:
        with monkeypatch.context() as patch:
            patch.setattr(ContentStore, "save_keys", full)
            with pytest.raises(OSError, match="No space"):
                store.destroy([id], actor_id=SOMEONE.id, policy=REQUEST)

    return stop


def test_a_destruction_that_is_tried_again(keeping, stop_destruction, tmp_path):
    """The first try was not finished, and the second one is refused. The Tombstone is
    there all the same."""
    one, two = keep(keeping, b"one", b"two")

    stop_destruction(keeping, one.id)
    with pytest.raises(ValueError, match="was destroyed before"):
        keeping.destroy([one.id], actor_id=SOMEONE.id, policy=REQUEST)

    last = list(keeping.records())[-1]
    assert isinstance(last, Tombstone) and last.target_id == one.id
    assert len(master_keys(tmp_path)) == 1
    assert check_content(keeping, tmp_path) == {two.id: b"two"}


def test_an_export_finishes_a_destruction_that_was_begun(
    keeping, stop_destruction, tmp_path
):
    """The key is gone, so the export has the Tombstone, and not the content."""
    one, two = keep(keeping, b"one", b"two")
    stop_destruction(keeping, one.id)

    export = keeping.export(tmp_path / "exports")

    assert export is not None
    last = list(export.records())[-1]
    assert isinstance(last, Tombstone) and last.target_id == one.id
    assert contents_of(read(tmp_path / "exports")) == {two.id: b"two"}
    assert len(master_keys(tmp_path)) == 1


def test_the_times_of_a_tombstone_that_the_next_writer_writes(
    keeping, stop_destruction, tmp_path, monkeypatch
):
    """It occurred when the destruction began, and is recorded with the time of the
    clock when it is written, also if that is earlier."""
    [one] = keep(keeping, b"one")
    now = time.time_ns()
    monkeypatch.setattr(time, "time_ns", lambda: now)
    stop_destruction(keeping, one.id)
    monkeypatch.setattr(time, "time_ns", lambda: now - 10**12)

    keeping.append([FILE])

    [tombstone] = [found for found in keeping.records() if isinstance(found, Tombstone)]
    assert tombstone.occurred_at == timestamp(now)
    assert tombstone.recorded_at == timestamp(now - 10**12)
    assert check_content(keeping, tmp_path) == {}


@pytest.mark.parametrize("how", ["run", "embed"])
def test_a_writer_that_is_stopped_while_it_finishes_a_destruction(
    how, keeping, stop_destruction, tmp_path, monkeypatch
):
    """The Tombstone was in the transaction of its own records, and is gone with them.
    The next writer writes both."""
    one, two = keep(keeping, b"one", b"two", name="b.txt")
    keeping.append([FILE, version(FILE, "1", b"later")])

    def write() -> str:
        if how == "run":
            return keep(keeping, b"later", name="c.txt")[0].id
        id = ids.version_id(FILE.id, "1")
        assert keeping.embed(id, b"later", actor_id=SOMEONE.id) is not None
        return id

    stop_destruction(keeping, one.id)
    size = keeping.size()
    with monkeypatch.context() as patch:
        patch.setattr(Vault, "add", after(Vault.add, ConnectionError))
        with pytest.raises(ConnectionError):
            write()
    assert keeping.size() == size
    assert (tmp_path / "content" / "changing").exists()

    later = write()
    assert next(keeping.records(size)).target_id == one.id
    assert check_content(keeping, tmp_path) == {two.id: b"two", later: b"later"}


def test_a_destruction_that_is_interrupted(keeping, opened, tmp_path, monkeypatch):
    """Before its transaction ends, so its new master key is of no use."""
    [one] = keep(keeping, b"one")
    current = master_keys(tmp_path)
    with monkeypatch.context() as patch:
        change = after(Vault._change_master_key, KeyboardInterrupt)
        patch.setattr(Vault, "_change_master_key", change)
        with pytest.raises(KeyboardInterrupt):
            keeping.destroy([one.id], actor_id=SOMEONE.id, policy=REQUEST)
    assert master_keys(tmp_path) == current
    assert check_content(opened(), tmp_path) == {one.id: b"one"}


def test_the_wrong_keys_do_not_finish_a_destruction(keeping, app, tmp_path):
    """If the new master key is not there, the old one can be in another place."""
    [one] = keep(keeping, b"one")
    keys = tmp_path / "keys"
    vault = keeping._vault
    with vault.alone(), keeping._writing():
        vault.begin_destruction([one.id], "[]")
    assert len(master_keys(tmp_path)) == 2
    keys.rename(tmp_path / "away")
    keys.mkdir()

    with pytest.raises(RuntimeError, match="the master key .* is not there"):
        keeping.append([FILE])
    keys.rmdir()
    (tmp_path / "away").rename(keys)
    keeping.append([FILE])
    assert len(master_keys(tmp_path)) == 1


def test_two_cells_with_one_directory_of_keys(keeping, server, new_database, tmp_path):
    """Each changes its own master key only."""
    [one, gone] = keep(keeping, b"one", b"gone")
    other = conninfo(server, new_database())
    create_store(other, app_role=APP)
    other = conninfo(server, conninfo_to_dict(other)["dbname"], APP)
    share = tmp_path / "other"
    with Store(other, content=share, keys=tmp_path / "keys") as second:
        origin = source(second.cell_id)
        someone = person(origin)
        second.append([origin, someone])
        [two] = keep(second, b"two")
        second.destroy([two.id], actor_id=someone.id, policy=REQUEST)
    keeping.destroy([gone.id], actor_id=SOMEONE.id, policy=REQUEST)
    assert check_content(keeping, tmp_path) == {one.id: b"one"}


def test_a_commit_is_on_the_disk_before_the_old_key_is_gone(keeping, owner, opened):
    """A role or a database can have another setting."""
    setting = "SHOW synchronous_commit"
    for value, used in (("off", "on"), ("local", "local"), ("on", "on")):
        owner.execute(f"ALTER ROLE {APP} SET synchronous_commit = {value}")
        try:
            assert opened()._one(setting) == (used,)
        finally:
            owner.execute(f"ALTER ROLE {APP} RESET synchronous_commit")


# A process that is killed


class Kill:
    """Ends this process before one of the operations on files in a directory."""

    EVENTS = {"open", "os.mkdir", "os.rename", "os.remove", "os.rmdir", "shutil.rmtree"}

    def __init__(self, directory: Path, number: int) -> None:
        self.left, self.prefix = number, os.fspath(directory)
        sys.addaudithook(self)

    def __call__(self, name: str, arguments: tuple) -> None:
        if name in self.EVENTS and str(arguments[0]).startswith(self.prefix):
            if self.left == 0:
                os._exit(9)
            self.left -= 1


def killed_at(directory: Path, number: int, work: Callable[[], None]) -> bool:
    """Do some work in another process, which is killed before an operation on a file.
    Return False if the work was done before that."""
    child = os.fork()
    if child == 0:
        status = 1
        try:
            Kill(directory, number)
            work()
            status = 0
        finally:
            os._exit(status)
    _, status = os.waitpid(child, 0)
    code = os.waitstatus_to_exitcode(status)
    assert code in (0, 9), "the work failed"
    return code == 9


def directories(path: Path) -> dict[str, Path]:
    return {"content": path / "content", "keys": path / "keys"}


def test_a_process_that_is_killed_while_it_makes_the_directories(
    server, new_database, tmp_path
):
    """Before each operation on a file. The next store makes what is missing."""

    def begin(app: str, place: Path) -> None:
        Store(app, **directories(place)).close()

    for number in range(1000):
        app = conninfo(server, new_database("TEMPLATE prepared"), APP)
        place = tmp_path / str(number)
        place.mkdir()

        was_killed = killed_at(place, number, partial(begin, app, place))
        with Store(app, **directories(place)) as store:
            store.append([SHARE, SOMEONE])
            one, two = keep(store, b"one", b"two")
            store.destroy([one.id], actor_id=SOMEONE.id, policy=REQUEST)
            assert check_content(store, place) == {two.id: b"two"}
            assert len(master_keys(place)) == 1
        if not was_killed:
            break
    assert number > 20


def test_a_process_that_is_killed_while_it_keeps_content(
    keeping, opened, app, tmp_path
):
    """Before each operation on a file, from the opening to the closing of the store.

    Each time, the next store finds the records and the files as if the killed one had
    written all of its versions or none.
    """
    keep(keeping, b"old", name="old.txt")
    for number in range(1000):
        names = [f"{number}.{step}" for step in range(3)]
        size = keeping.size()

        def work(names: list[str] = names) -> None:
            with Store(app, **directories(tmp_path)) as store:
                connector = Fixed()
                # Two versions of a file that the store has, and one of a new one.
                connector.found = [
                    found("old.txt", names[0], content=names[0].encode()),
                    found("old.txt", names[1], content=names[1].encode()),
                    found(names[2], names[2], content=names[2].encode()),
                ]
                store.run(connector, keeps=lambda one: True)

        was_killed = killed_at(tmp_path, number, work)
        written = keeping.size() - size
        assert written in ((0, 4) if was_killed else (4,))
        with opened() as other:
            # Any write repairs what was left, also one without content.
            other.append([person(SHARE, ids.uuid7())])
            keep(other, b"after")
            readable = check_content(other, tmp_path)
        values = set(readable.values())
        assert {name.encode() in values for name in names} == {written == 4}
        if not was_killed:
            break
    assert number > 40
    keeping.export(tmp_path / "exports")
    assert contents_of(read(tmp_path / "exports")) == readable


def test_a_process_that_is_killed_while_it_destroys_content(
    keeping, opened, app, tmp_path
):
    """Before each operation on a file. The next store finishes what was begun."""
    states = set()
    [stays] = keep(keeping, b"stays")
    for number in range(1000):
        [one] = keep(keeping, b"%d" % number)
        keeping.export(tmp_path / "exports", check=False)

        def work(id: str = one.id) -> None:
            with Store(app, **directories(tmp_path)) as store:
                store.destroy([id], actor_id=SOMEONE.id, policy=REQUEST)

        was_killed = killed_at(tmp_path, number, work)
        is_destroyed = keeping._vault.find(one.id).is_destroyed
        current, _ = keeping._vault._current_keys()
        has_others = master_keys(tmp_path) != [current]
        is_written = isinstance(list(keeping.records())[-1], Tombstone)
        states.add((is_destroyed, has_others, is_written))
        with opened() as other:
            other.append([person(SHARE, ids.uuid7())])
            last = list(other.records())[-2]
            assert isinstance(last, Tombstone) == is_destroyed
            if is_destroyed:
                assert last.target_id == one.id
            # A store that stages content removes the files that were left in work/.
            [after] = keep(other, b"after")
            # A new master key that no row names stays until the next destruction.
            assert current in master_keys(tmp_path)
            assert not is_destroyed or master_keys(tmp_path) == [current]
            readable = check_content(other, tmp_path)
            assert readable[stays.id] == b"stays"
            assert readable[after.id] == b"after"
            assert (one.id in readable) == (not is_destroyed)
        if not was_killed:
            break
    assert states == {
        (False, False, False),
        # The new master key is there, and then the old one.
        (False, True, False),
        (True, True, False),
        # The old one is gone, and then the Tombstone is there.
        (True, False, False),
        (True, False, True),
    }
    keeping.export(tmp_path / "exports")
    keeping.export(tmp_path / "new")
    assert contents_of(read(tmp_path / "exports")) == readable
    assert contents_of(read(tmp_path / "new")) == readable


def test_a_process_that_is_killed_while_it_finishes_a_destruction(
    keeping, opened, app, stop_destruction, tmp_path
):
    """Before each operation on a file. It keeps a content in the same transaction."""
    [stays] = keep(keeping, b"stays")
    expected = {stays.id: b"stays"}
    destroyed = []
    for number in range(1000):
        [one] = keep(keeping, b"destroyed")
        stop_destruction(keeping, one.id)
        destroyed.append(one.id)
        size = keeping.size()

        def work(name: str = f"{number}.txt") -> None:
            with Store(app, **directories(tmp_path)) as store:
                keep(store, b"new", name=name)

        was_killed = killed_at(tmp_path, number, work)
        for record in keeping.records(size):
            if isinstance(record, Version):
                expected[record.id] = b"new"
        with opened() as other:
            other.append([person(SHARE, ids.uuid7())])
            records = list(other.records())
            found = [one.target_id for one in records if isinstance(one, Tombstone)]
            assert found == destroyed
            assert len(master_keys(tmp_path)) == 1
            # A store that stages content removes the files that were left in work/.
            [after] = keep(other, b"after", name="after.txt")
            expected[after.id] = b"after"
            if number % 10 == 0 or not was_killed:
                assert check_content(other, tmp_path) == expected
        if not was_killed:
            break
    assert number > 40


# The locks


def lock_modes(owner: psycopg.Connection) -> list[str]:
    """Return how the stores of the cell have the database's lock for the content."""
    rows = owner.execute(
        """
        SELECT mode FROM pg_locks JOIN pg_database ON pg_database.oid = database
        WHERE datname = current_database() AND locktype = 'advisory' AND granted
        """
    )
    return [mode for (mode,) in rows]


def test_both_locks_are_taken_in_one_order(keeping, owner, tmp_path, monkeypatch):
    """Otherwise a reader and a destruction can each have one, and wait forever."""
    in_use, found = ContentStore.in_use, []

    def look(files: ContentStore, *, alone: bool = False):
        found.append((alone, lock_modes(owner)))
        return in_use(files, alone=alone)

    monkeypatch.setattr(ContentStore, "in_use", look)
    [one] = keep(keeping, b"one")
    assert found == []
    keeping.read_content(one.id)
    keeping.export(tmp_path / "exports")
    assert found == [(False, ["ShareLock"])] * 2
    keeping.destroy([one.id], actor_id=SOMEONE.id, policy=REQUEST)
    assert found[2:] == [(True, ["ExclusiveLock"])]
    assert lock_modes(owner) == []


def is_free(file: Path, *, shared: bool = False) -> bool:
    kind = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
    with open(file, "rb") as opened:
        try:
            fcntl.flock(opened, kind | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True


def test_who_can_have_the_files_in_use(keeping, tmp_path):
    files, lock = keeping._vault.files, tmp_path / "content" / "cell.json"
    with files.in_use():
        assert is_free(lock, shared=True) and not is_free(lock)
    with files.in_use(alone=True):
        assert not is_free(lock, shared=True)
    assert is_free(lock)


def test_a_child_process_does_not_keep_a_lock(keeping, tmp_path):
    """It has the open files of its parent, so closing them in the parent is not
    enough."""
    files, content = keeping._vault.files, tmp_path / "content"
    for locked, name in ((files.in_use, "cell.json"), (files.locked, ".lock")):
        with locked():
            child = os.fork()
            if child == 0:
                time.sleep(60)
                os._exit(0)
        try:
            assert is_free(content / name)
        finally:
            os.kill(child, signal.SIGKILL)
            os.waitpid(child, 0)


def test_a_child_process_does_not_release_a_lock(keeping, tmp_path):
    """It leaves through the `with` statement of its parent, as after `sys.exit()` in
    the filter of an export."""
    parent = os.getpid()
    files, content = keeping._vault.files, tmp_path / "content"
    try:
        for locked, name in ((files.in_use, "cell.json"), (files.locked, ".lock")):
            with locked():
                child = os.fork()
                if child == 0:
                    sys.exit()
                os.waitpid(child, 0)
                assert not is_free(content / name)
            assert is_free(content / name)
    finally:
        if os.getpid() != parent:
            os._exit(0)


def test_a_child_process_that_leaves_through_a_store(keeping, app, tmp_path):
    """The connection, its locks and the files that are not stored yet are those of
    its parent."""
    parent = os.getpid()

    def locks() -> list[tuple]:
        with psycopg.connect(app) as other:
            return other.execute(
                """
                SELECT pid, classid, objid, mode FROM pg_locks
                WHERE locktype = 'advisory' ORDER BY 1, 2, 3, 4
                """
            ).fetchall()

    class Forks(Fixed):
        def sync(self, cursor):
            def versions():
                yield found("a.txt", content=b"one")
                before = locks()
                child = os.fork()
                if child == 0:
                    sys.exit()
                os.waitpid(child, 0)
                assert before
                assert locks() == before
                yield found("b.txt", content=b"two")

            return versions(), None

    try:
        with keeping:
            keeping.run(Forks(), keeps=lambda one: True)
            contents = check_content(keeping, tmp_path).values()
            assert sorted(contents) == [b"one", b"two"]
    finally:
        if os.getpid() != parent:
            os._exit(0)


class Using(threading.Thread):
    """Uses a store that is closed meanwhile, and keeps the error that this raises."""

    def __init__(self, work: Callable[[], object]) -> None:
        super().__init__(daemon=True)
        self.work, self.error = work, None
        self.start()

    def run(self) -> None:
        try:
            self.work()
        except psycopg.OperationalError as error:
            self.error = error


@pytest.mark.parametrize("by", ["another thread", "a signal"])
@pytest.mark.parametrize(
    ("work", "moment", "locks"),
    [
        ("keep", (ContentStore, "add"), [".lock"]),
        ("destroy", (KeyDirectory, "destroy_others"), [".lock", "cell.json"]),
    ],
)
def test_a_store_is_closed_while_it_works(
    work, moment, locks, by, keeping, opened, tmp_path, monkeypatch
):
    """The method can still move files, or remove each master key but one, so it has its
    locks until it ends. A handler of a signal runs in the middle of it, in the same
    thread, and it goes on after that."""
    one, two = keep(keeping, b"one", b"two")
    is_there, can_go_on = threading.Event(), threading.Event()
    real, free = getattr(*moment), []

    def look(*arguments):
        if by == "a signal":
            signal.raise_signal(signal.SIGTERM)
        is_there.set()
        assert can_go_on.wait(30)
        free.extend(name for name in locks if is_free(tmp_path / "content" / name))
        return real(*arguments)

    def use() -> None:
        if work == "keep":
            keep(keeping, b"three")
        else:
            keeping.destroy([one.id], actor_id=SOMEONE.id, policy=REQUEST)

    monkeypatch.setattr(*moment, look)
    before = signal.signal(signal.SIGTERM, lambda *_: keeping.close())
    try:
        if by == "a signal":
            can_go_on.set()
            with pytest.raises(psycopg.OperationalError, match="The store was closed"):
                use()
        else:
            thread = Using(use)
            assert is_there.wait(30)
            keeping.close()
            can_go_on.set()
            thread.join(30)
            assert "The store was closed" in thread.error.__notes__[0]
    finally:
        signal.signal(signal.SIGTERM, before)
        monkeypatch.undo()
    assert free == []
    assert all(is_free(tmp_path / "content" / name) for name in locks)
    assert list((tmp_path / "content" / "work").iterdir()) == []

    last = opened()
    [later] = keep(last, b"later")
    expected = {one.id: b"one", two.id: b"two", later.id: b"later"}
    if work == "destroy":
        del expected[one.id]
    assert check_content(last, tmp_path) == expected


def test_a_store_is_closed_while_it_waits_for_the_database(
    keeping, owner, opened, tmp_path
):
    """The next store can get the number of its socket. Then the first one took the
    answers that were for the next one, and both waited for ever."""
    [one] = keep(keeping, b"one")
    writing = int.from_bytes(b"mekoria")
    owner.execute("SELECT pg_advisory_lock(%s)", [writing])
    first = Using(partial(keeping.append, [FILE]))
    waiting = "SELECT count(*) FROM pg_locks WHERE NOT granted"
    while owner.execute(waiting).fetchone() == (0,):
        assert first.is_alive()
        time.sleep(0.01)
    keeping.close()
    last = opened()
    # Closing the store ends the wait, also if nobody gives the lock back.
    first.join(10)
    assert not first.is_alive()
    assert "The store was closed" in first.error.__notes__[0]
    owner.execute("SELECT pg_advisory_unlock(%s)", [writing])
    second = Using(partial(last.append, [FILE]))
    second.join(10)
    assert (second.is_alive(), second.error) == (False, None)
    assert check_content(last, tmp_path) == {one.id: b"one"}


def test_two_threads_close_a_store_at_once(keeping, tmp_path, monkeypatch):
    keep(keeping, b"one")
    remove = shutil.rmtree

    def close_again(path: Path, **options) -> None:
        monkeypatch.undo()
        keeping.close()
        remove(path, **options)

    monkeypatch.setattr(shutil, "rmtree", close_again)
    keeping.close()
    assert list((tmp_path / "content" / "work").iterdir()) == []


@pytest.mark.parametrize(
    "moment", ["before it begins", "it begins", "it ends", "after it ended"]
)
def test_a_store_is_closed_right_when_a_method_begins_or_ends(
    moment, keeping, tmp_path, monkeypatch
):
    """Another thread can do it. One of the two has to close everything."""
    [one] = keep(keeping, b"one")
    find, found = Vault.find, []

    class Running(set):
        def add(self, this: object) -> None:
            self.close_at("before it begins")
            super().add(this)
            self.close_at("it begins")

        def discard(self, this: object) -> None:
            self.close_at("it ends")
            super().discard(this)
            self.close_at("after it ended")

        def close_at(self, now: str) -> None:
            if now == moment:
                keeping.close()

    def look(vault: Vault, id: str):
        found.append(id)
        return find(vault, id)

    monkeypatch.setattr(Vault, "find", look)
    keeping._running = Running()
    if "begins" in moment:
        with pytest.raises(psycopg.OperationalError, match="the connection is closed"):
            keeping.read_content(one.id)
        assert found == []
    else:
        assert keeping.read_content(one.id) == b"one"
    assert keeping._connection.closed
    assert list((tmp_path / "content" / "work").iterdir()) == []


def test_a_method_begins_right_when_the_store_is_closed(keeping, tmp_path):
    """`close` has seen that no method runs, and goes on to close the connection."""
    errors = []

    class Running(set):
        def __len__(self) -> int:
            length = super().__len__()
            if not errors:
                errors.append(None)
                try:
                    keeping.append([FILE])
                except psycopg.OperationalError as error:
                    errors.append(str(error))
            return length

    keeping._running = Running()
    keeping.close()
    assert errors == [None, "the connection is closed"]
    assert keeping._connection.closed


def failing(connection: psycopg.Connection, statement: str, error: BaseException):
    """Return the method `execute` of a connection, which raises an error when it gets
    a statement: after a lock was taken, or instead of giving it back."""
    execute = connection.execute

    def run(query, *arguments):
        if statement in query:
            if "unlock" not in statement:
                execute(query, *arguments)
            raise error
        return execute(query, *arguments)

    return run


# A handler of a signal can raise any error, such as TimeoutError after `signal.alarm`.
@pytest.mark.parametrize("error", [KeyboardInterrupt, TimeoutError])
def test_a_lock_that_cannot_be_given_back(
    error, keeping, opened, tmp_path, monkeypatch
):
    """The database still has it, so the connection ends. What was done is done."""
    one, two = keep(keeping, b"one", b"two")
    unlock = "pg_advisory_unlock_shared"
    canceled = psycopg.errors.QueryCanceled("canceling statement due to timeout")
    with opened() as other:
        run = failing(other._connection, unlock, canceled)
        monkeypatch.setattr(other._connection, "execute", run)
        export = other.export(tmp_path / "exports")
        assert export.read_content(next(iter(export.records(Version)))) == b"one"
        with pytest.raises(psycopg.OperationalError, match="the connection is closed"):
            other.size()
    with opened() as other:
        run = failing(other._connection, unlock, error())
        monkeypatch.setattr(other._connection, "execute", run)
        with pytest.raises(error):
            other.read_content(one.id)
        keeping._connection.execute("SET lock_timeout = '10s'")
        keeping.destroy([one.id], actor_id=SOMEONE.id, policy=REQUEST)
    assert check_content(keeping, tmp_path) == {two.id: b"two"}


class Interrupts:
    """Raises an interrupt at one of the moments after which nothing is released: when a
    `with` statement has taken a lock and its block has not begun, when its block has
    ended and it has not released the lock, and when the driver has just taken its own
    lock, for which each of its statements waits."""

    def __init__(
        self, number: int, kind: type[BaseException] = KeyboardInterrupt
    ) -> None:
        self.left, self.kind = number, kind
        self.is_stuck = False

    def watch(self, connection: psycopg.Connection) -> psycopg.Connection:
        """Count the moments when the driver takes the lock of a connection."""
        self._lock, connection.lock = connection.lock, self
        return connection

    def _count(self) -> None:
        self.left -= 1
        if self.left == 0:
            sys.settrace(None)
            raise self.kind

    def stop(self, work: Callable[[], object]) -> BaseException | None:
        """Return the error with which the work ended. It has all that the methods had,
        as an interactive Python keeps it."""
        before = sys.gettrace()
        sys.settrace(self._called)
        try:
            work()
        except BaseException as error:
            return error
        finally:
            sys.settrace(before)
            self.left = min(self.left, 0)
        return None

    def _called(self, frame, event, _):
        if frame.f_code.co_filename != contextlib.__file__:
            return None
        if frame.f_code.co_name == "__exit__":
            self._count()
        return self._returns if frame.f_code.co_name == "__enter__" else None

    def _returns(self, frame, event, _):
        if event == "return":
            self._count()
        return self._returns

    def __enter__(self) -> None:
        if not self._lock.acquire(timeout=5):
            self.is_stuck = True
            raise TimeoutError("the driver would wait for its own lock for ever")
        self._count()

    def __exit__(self, *_) -> None:
        self._lock.release()


def take_each_lock(app: str, directory: Path) -> None:
    """Take every lock of the cell with another store, and fail if one is not free."""
    for name in (".lock", "cell.json"):
        file = directory / "content" / name
        assert not file.exists() or is_free(file)
    # A connection that was closed can have its locks for a moment.
    patient = make_conninfo(app, options="-c lock_timeout=10s")
    with Store(patient, **directories(directory)) as store:
        # The Source is that of `Fixed`.
        run = store._only_run(ids.source_id(CELL, "fixed", "a"))
        with run, store._vault.alone(), store._writing():
            pass


WORKS = ["size", "records", "append", "run", "embed", "read", "destroy", "export"]


@pytest.mark.parametrize(
    ("work", "kind"),
    [(work, KeyboardInterrupt) for work in WORKS]
    # As a handler of a signal raises with `sys.exit()`.
    + [(work, SystemExit) for work in ("records", "append", "read")],
)
def test_an_interrupt_that_releases_nothing(work, kind, keeping, opened, app, tmp_path):
    """It comes at each moment in turn. The store is closed then, and has no lock."""
    [stays] = keep(keeping, b"stays")
    targets = []
    if work == "destroy":
        targets = keep(keeping, *[b"destroyed"] * 100, name="b.txt")
    if work == "embed":
        connector = Fixed()
        connector.found = [found(version=f"{n}", content=b"b") for n in range(100)]
        keeping.run(connector)
        targets = [one for one in keeping.records(5) if isinstance(one, Version)]
    keeping.close()

    def use(store: Store, number: int) -> object:
        match work:
            case "size":
                return store.size()
            case "records":
                return list(store.records())
            case "append":
                return store.append([person(SHARE, f"{number}")])
            case "run":
                return keep(store, b"new")
            case "embed":
                return store.embed(targets[number].id, b"b", actor_id=SOMEONE.id)
            case "read":
                return store.read_content(stays.id)
            case "destroy":
                target = targets[number].id
                return store.destroy([target], actor_id=SOMEONE.id, policy=REQUEST)
            case "export":
                return store.export(tmp_path / f"{number}", check=False)

    for number in itertools.count(1):
        store = opened()
        interrupts = Interrupts(number, kind)
        interrupts.watch(store._connection)
        error = interrupts.stop(partial(use, store, number))
        if error is None:
            break
        assert not interrupts.is_stuck
        if isinstance(error, kind):
            for again in (store.size, partial(store.append, [FILE])):
                with pytest.raises(psycopg.OperationalError, match="is closed"):
                    again()
        else:
            # The driver has an error of its own for an interrupt in a pipeline.
            assert store._connection.closed
        take_each_lock(app, tmp_path)
    assert number > (1 if work in ("size", "records") else 5)

    # A store that keeps content removes the files that were not finished.
    last = opened()
    [other] = keep(last, b"other", name="c.txt")
    readable = check_content(last, tmp_path)
    assert (readable[stays.id], readable[other.id]) == (b"stays", b"other")


def test_an_interrupt_while_the_first_store_opens(server, new_database, tmp_path):
    """Nobody gets this store, so nobody can close it."""
    for number in itertools.count(1):
        app = conninfo(server, new_database("TEMPLATE prepared"), APP)
        directory = tmp_path / f"{number}"
        opening = partial(Store, app, **directories(directory))
        error = Interrupts(number).stop(opening)
        if error is None:
            break
        assert isinstance(error, KeyboardInterrupt)
        take_each_lock(app, directory)
    assert number > 5


def test_an_interrupt_while_the_tables_are_made(server, new_database, monkeypatch):
    """The transaction ends then, so the next call does not wait for it."""
    connect = psycopg.connect

    def watched(interrupts: Interrupts, *arguments, **options) -> psycopg.Connection:
        return interrupts.watch(connect(*arguments, **options))

    for number in itertools.count(1):
        name = conninfo(server, new_database())
        interrupts = Interrupts(number)
        with monkeypatch.context() as patch:
            patch.setattr(psycopg, "connect", partial(watched, interrupts))
            error = interrupts.stop(partial(create_store, name, app_role=APP))
        if error is None:
            break
        assert isinstance(error, KeyboardInterrupt)
        assert not interrupts.is_stuck
        patient = make_conninfo(name, options="-c lock_timeout=10s")
        create_store(patient, app_role=APP)
    assert number > 5


@pytest.mark.parametrize("error", [KeyboardInterrupt, psycopg.OperationalError])
def test_an_error_right_after_a_lock(
    error, keeping, opened, app, tmp_path, monkeypatch
):
    """The database has given the lock, and the store has not got the answer. It is
    closed after an interrupt, and not after another error."""
    [one] = keep(keeping, b"one")
    for lock, use in (
        ("pg_advisory_lock_shared", lambda store: store.read_content(one.id)),
        (
            "pg_advisory_lock(",
            lambda store: store.destroy([one.id], actor_id=SOMEONE.id, policy=REQUEST),
        ),
        ("pg_try_advisory_lock", lambda store: store.run(Fixed())),
    ):
        store = opened()
        run = failing(store._connection, lock, error())
        monkeypatch.setattr(store._connection, "execute", run)
        with pytest.raises(error):
            use(store)
        assert store._connection.closed == (error is KeyboardInterrupt)
        take_each_lock(app, tmp_path)
    assert check_content(keeping, tmp_path) == {one.id: b"one"}


@pytest.mark.parametrize(
    "work", ["records", "content", "get", "about", "decisions", "people"]
)
def test_an_interrupt_closes_a_reader(work, keeping, app, server, database, tmp_path):
    """It comes at each moment in turn. A reader that stays open could keep the lock of
    the content, and every destruction would wait."""
    connector = Fixed()
    anyone = AccessEntry.model_validate({"principal_kind": "anyone", "principal": None})
    connector.found = [found("a.txt", content=b"one", access=(anyone,))]
    keeping.run(connector, keeps=lambda one: True)
    one = ids.version_id(ids.document_id(SOURCE, "a.txt"), "1")
    reason = {"kind": "stated", "text": "Cheaper.", "stated_by": SOMEONE.id}
    fields = {"subject_id": one, "statement": "Send it.", "reason": reason}
    decision = Draft(Decision, ids.uuid7(), fields)
    keeping.append([SHARE, SOMEONE, decision])
    keeping.close()

    def use(reader: Reader) -> object:
        match work:
            case "records":
                return len(list(reader.records([])))
            case "content":
                return reader.read_content([], one)
            case "get":
                return list(reader.get([], [one]))
            case "about":
                return [each.id for each in reader.about([], [one])]
            case "decisions":
                return [each.id for each in reader.decisions([])]
        return list(reader.people([], [decision.id]))

    for number in itertools.count(1):
        reader = Reader(conninfo(server, database, READER), **directories(tmp_path))
        interrupts = Interrupts(number)
        interrupts.watch(reader._connection)
        error = interrupts.stop(partial(use, reader))
        if error is None:
            break
        assert not interrupts.is_stuck
        assert isinstance(error, KeyboardInterrupt)
        with pytest.raises(psycopg.OperationalError, match="is closed"):
            use(reader)
        take_each_lock(app, tmp_path)
    assert number > 5
    assert use(reader) == {
        "records": 3,
        "content": b"one",
        "get": [one],
        "about": [decision.id],
        "decisions": [decision.id],
        "people": [SOMEONE.id],
    }.get(work)
    reader.close()


def test_an_interrupt_while_a_file_is_unlocked(keeping, app, tmp_path, monkeypatch):
    """The file is closed after that, and the store is still to be closed."""
    [one] = keep(keeping, b"one")
    flock = fcntl.flock

    def stop(file: int, operation: int) -> None:
        flock(file, operation)
        if operation == fcntl.LOCK_UN:
            monkeypatch.undo()
            raise KeyboardInterrupt

    monkeypatch.setattr(fcntl, "flock", stop)
    with pytest.raises(KeyboardInterrupt):
        keeping.read_content(one.id)
    take_each_lock(app, tmp_path)


@pytest.mark.parametrize(
    ("work", "number"),
    [("append", 1), ("keep", 1), ("destroy", 1), ("destroy", 2), ("destroy", 3)],
)
def test_an_interrupt_right_before_a_commit(
    work, number, keeping, app, tmp_path, monkeypatch
):
    """The transaction number `number` of the work is still open then. All that the
    store did next was undone in the end, also after `destroy` had removed the master
    key that the database then needed again."""
    one, two = keep(keeping, b"one", b"two")
    end, ends = psycopg.Transaction.__exit__, []

    def interrupt(transaction, *error):
        ends.append(error)
        if len(ends) == number:
            raise KeyboardInterrupt
        return end(transaction, *error)

    def destroy(store: Store) -> None:
        store.destroy([one.id], actor_id=SOMEONE.id, policy=REQUEST)

    with monkeypatch.context() as patch:
        patch.setattr(psycopg.Transaction, "__exit__", interrupt)
        with pytest.raises(KeyboardInterrupt):
            if work == "append":
                keeping.append([FILE])
            elif work == "keep":
                keep(keeping, b"three")
            else:
                destroy(keeping)
    for again in (keeping.size, partial(destroy, keeping)):
        with pytest.raises(psycopg.OperationalError, match="the connection is closed"):
            again()

    with Store(app, **directories(tmp_path)) as other:
        if number == 3:
            with pytest.raises(ValueError, match="was destroyed before"):
                destroy(other)
        else:
            destroy(other)
        assert check_content(other, tmp_path) == {two.id: b"two"}
    assert len(master_keys(tmp_path)) == 1


@pytest.mark.parametrize("state", ["its transaction is open", "it was closed"])
def test_a_store_that_cannot_write_does_not_wait(state, keeping, opened):
    """Another store that writes has the lock of the files. It can wait for the lock of
    the database, which a transaction that stayed open can have."""

    def drafts() -> Iterator[Draft]:
        if state == "it was closed":
            keeping.close()
        yield FILE

    if state == "its transaction is open":
        keeping._connection.execute("BEGIN")
    with opened()._vault.files.locked():
        writer = Using(lambda: keeping.append(drafts()))
        writer.join(10)
        assert str(writer.error) == "the connection is closed: open the store again"
    assert keeping._connection.closed


@pytest.mark.parametrize("state", ["closed", "closing", "being removed"])
def test_a_store_closes_while_another_begins_to_write(
    state, keeping, opened, tmp_path, monkeypatch
):
    """Each removes the directory of the first one in `work/`."""
    keep(keeping, b"one")
    [directory] = (tmp_path / "content" / "work").iterdir()

    def late(path: Path):
        if path != directory:
            return _try_lock(path)
        if state != "closing":
            keeping.close()
            if state == "being removed":
                # What macOS says for a short time. Later, the directory is not there.
                raise OSError(errno.EINVAL, os.strerror(errno.EINVAL))
            return _try_lock(path)
        # The first one has removed the file that it locks, and then the directory.
        (path / ".lock").unlink()
        lock = _try_lock(path)
        assert lock is not None
        keeping.close()
        return lock

    monkeypatch.setattr("mekoria_core.content._try_lock", late)
    other = opened()
    keep(other, b"two")
    assert sorted(check_content(other, tmp_path).values()) == [b"one", b"two"]
    assert not directory.exists()


def test_a_store_that_cannot_lock_its_own_directory(keeping, tmp_path, monkeypatch):
    """Another one would remove what it has there."""

    def full(path: Path, *arguments):
        if path.name == ".lock" and path.parent.parent.name == "work":
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        return open(path, *arguments)

    with monkeypatch.context() as patch:
        patch.setattr("mekoria_core.content.open", full, raising=False)
        with pytest.raises(OSError, match="No space left"):
            keep(keeping, b"one")
    [two] = keep(keeping, b"two")
    assert check_content(keeping, tmp_path) == {two.id: b"two"}


# The disk


def test_the_order_in_which_files_reach_the_disk(app, tmp_path, monkeypatch):
    """What a step needs is on the disk before the step, as it is then."""
    flushed: dict[int, int] = {}
    drive = []
    content, keys = tmp_path / "content", tmp_path / "keys"
    fsync, rename = os.fsync, os.rename

    def record_fsync(descriptor: int) -> None:
        fsync(descriptor)
        status = os.fstat(descriptor)
        flushed[status.st_ino] = status.st_mtime_ns
        drive.append(False)

    def check(*paths: Path) -> None:
        """Check the paths, what is in them, and that the drive has all of it. What is
        in work/ counts only if it is named."""
        for top in paths:
            for path in (top, *top.rglob("*")):
                if path.name in HIDDEN or "work" in path.relative_to(top).parts:
                    continue
                status = path.stat()
                assert flushed.get(status.st_ino) == status.st_mtime_ns, path
        assert drive[-1]

    def check_first(owner: type, name: str, *paths: Path, after: bool = False) -> None:
        method = getattr(owner, name)

        def checked(*arguments):
            if not after:
                check(*paths)
            result = method(*arguments)
            if after:
                check(*paths)
            steps.append(name)
            return result

        monkeypatch.setattr(owner, name, checked)

    def record_rename(old, new) -> None:
        root = content / "ocfl"
        if Path(new) == root:
            check(Path(old))
        elif Path(new).is_relative_to(root):
            # The note about the objects, and what gets its name in one of them.
            check(content / "changing", Path(old))
            steps.append("rename")
        rename(old, new)

    steps: list[str] = []
    # As on a Mac, also on Linux, which has no cache of the drive to empty.
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(fcntl, "F_FULLFSYNC", 51, raising=False)
    monkeypatch.setattr(fcntl, "fcntl", lambda *arguments: drive.append(True))
    monkeypatch.setattr(os, "fsync", record_fsync)
    monkeypatch.setattr(os, "rename", record_rename)

    with Store(app, **directories(tmp_path)) as store:
        check(content, keys)
        store.append([SHARE, SOMEONE])
        # The log says that a content is there, and what its key is.
        check_first(ContentStore, "add", content / "ocfl", after=True)
        # The database has the records after this one.
        check_first(ContentStore, "log", content, keys, after=True)
        check_first(KeyDirectory, "destroy_others", content, keys)
        [one, _] = keep(store, b"one", b"two")
        assert steps == ["rename", "add", "log"]
        keep(store, b"three")
        keep(store, b"of another file", name="b.txt")
        assert steps == ["rename", "add", "log"] * 3
        store.destroy([one.id], actor_id=SOMEONE.id, policy=REQUEST)
        # The transaction ends with the log again, which has the Tombstone already.
        assert steps[9:] == ["log", "destroy_others", "log"]
        check(keys)
        steps.clear()

        # What a killed writer left is removed before the note about it.
        check_first(ContentStore, "cut", content / "ocfl", after=True)
        for name in ("a.txt", "new.txt"):
            with monkeypatch.context() as patch:
                patch.setattr(Vault, "add", after(Vault.add, ConnectionError))
                patch.setattr(ContentStore, "settle", lambda self: None)
                with pytest.raises(ConnectionError):
                    keep(store, b"not written", name=name)
            store.append([person(SHARE, ids.uuid7())])
        # A new object is moved away as a whole.
        assert steps == [
            *("rename", "add", "cut", "log"),
            *("rename", "add", "cut", "log"),
        ]


# All together


@pytest.mark.parametrize("seed", range(8))
def test_a_random_history_with_content(seed, opened, keeping, tmp_path, monkeypatch):
    rng = random.Random(seed)
    now = time.time_ns()
    monkeypatch.setattr(time, "time_ns", lambda: now)
    stores = [keeping, opened()]
    data: dict[str, bytes] = {}
    readable: set[str] = set()
    held: set[str] = set()
    for number in range(60):
        now += rng.choice([0, 1, 10**9, -(10**10)])
        store = rng.choice(stores)
        kind = rng.randrange(6)
        if kind <= 1:
            connector = Fixed()
            chosen = set(rng.sample(range(3), rng.randrange(4)))
            connector.found = [
                found(
                    f"{rng.randrange(4)}.txt", f"{number}.{step}", content=b"%d" % step
                )
                for step in range(3)
            ]
            wanted = {
                one.version
                for step, one in enumerate(connector.found)
                if step in chosen
            }
            start = store.size()
            store.run(connector, keeps=lambda one, wanted=wanted: one.version in wanted)
            for one in store.records(start):
                if isinstance(one, Version):
                    data[one.id] = one.native_id.rpartition(".")[2].encode()
                    if one.native_id in wanted:
                        readable.add(one.id)
        elif kind == 2 and data:
            id = rng.choice(sorted(data))
            if store._vault.find(id) is None:
                store.embed(id, data[id], actor_id=SOMEONE.id)
                readable.add(id)
        elif kind == 3 and readable:
            id = rng.choice(sorted(readable))
            is_held = id in held
            changes = {"unset": ["hold"]} if is_held else {"set": {"hold": ["LH"]}}
            store.append([relabeled(id, **changes)])
            held ^= {id}
        elif kind == 4 and readable - held:
            chosen = rng.sample(sorted(readable - held), 1 + (len(readable - held) > 3))
            store.destroy(chosen, actor_id=SOMEONE.id, policy=REQUEST)
            readable -= set(chosen)
        elif kind == 5:
            store.export(tmp_path / "exports" / str(rng.randrange(2)), check=False)
    expected = {id: data[id] for id in readable}
    assert check_content(keeping, tmp_path) == expected
    for name in ("0", "1"):
        keeping.export(tmp_path / "exports" / name)
        assert contents_of(read(tmp_path / "exports" / name)) == expected
