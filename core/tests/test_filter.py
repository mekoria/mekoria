"""The store writes filtered exports, which leave out records by their labels."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from conftest import CELL
from drafts import document, person, relabel, scene, source, version
from test_export import exports_in, read
from test_run import SOURCE, Fixed, found

from mekoria import ids
from mekoria.export import RecordFilter
from mekoria.models import Document, Labels, Policy, Record, Version
from mekoria.sdk import Draft
from mekoria_core import Store

SHARE = source(CELL)
SOMEONE = person(SHARE)
FILE = document(SHARE)
REQUEST = Policy(kind="deletion_request", reference="DR-1")


def is_open(record: Record, labels: Labels) -> bool:
    return labels.confidentiality not in ("confidential", "restricted")


OPEN = RecordFilter("records that are confidential or restricted", is_open)
SECRET = {"confidentiality": "restricted"}


@pytest.fixture
def keeping(app: str, tmp_path) -> Iterator[Store]:
    with Store(app, content=tmp_path / "content", keys=tmp_path / "keys") as store:
        yield store


def held(directory) -> set[str]:
    return {record.id for record in read(directory).records()}


def test_a_filtered_series(store, tmp_path):
    directory = tmp_path / "exports"
    first = store.append(
        [
            *(SHARE, SOMEONE, FILE, version(FILE, "1")),
            *(version(FILE, "2", labels=SECRET), version(FILE, "3")),
        ]
    )
    store.export(directory, filter=OPEN)
    secret, other = (ids.version_id(FILE.id, name) for name in "23")
    later = store.append(
        [
            relabel(SOMEONE, version(FILE, "3"), set=SECRET),
            relabel(SOMEONE, version(FILE, "2"), unset=["confidentiality"]),
            version(FILE, "4", labels=SECRET),
        ]
    )
    added = store.export(directory, filter=OPEN)

    assert added is not None
    assert added.manifest.scope.filter.description == OPEN.description
    everything = {record.id for record in first + later}
    secret_four = ids.version_id(FILE.id, "4")
    # Version 2 was left out, and stays out of the series, and so does the Event that
    # relabels it. Version 3 is in it with its Event.
    assert held(directory) == everything - {secret, later[1].id, secret_four}
    assert {other, later[0].id} <= held(directory)


def test_the_filter_of_a_series(store, tmp_path):
    filtered, plain = tmp_path / "filtered", tmp_path / "plain"
    store.append(scene())
    store.export(filtered, filter=OPEN)
    store.export(plain)
    store.append([version(FILE, "2")])

    with pytest.raises(ValueError, match="have a filter"):
        store.export(filtered)
    with pytest.raises(ValueError, match="do not have a filter"):
        store.export(plain, filter=OPEN)
    with pytest.raises(ValueError, match="have another filter"):
        store.export(filtered, filter=RecordFilter("other records", is_open))
    with pytest.raises(TypeError, match="not a RecordFilter"):
        store.export(filtered, filter=is_open)  # ty: ignore[invalid-argument-type]
    assert [len(exports_in(path)) for path in (filtered, plain)] == [1, 1]
    assert store.export(filtered, filter=OPEN) is not None


def embedded_later(store: Store, directory) -> str:
    """Write a Version, export it, restrict it, and copy its content. Return its id."""
    store.append([SHARE, SOMEONE, FILE, version(FILE, "1", b"a")])
    store.export(directory, filter=OPEN, content=True)
    store.append([relabel(SOMEONE, version(FILE, "1"), set=SECRET)])
    one = ids.version_id(FILE.id, "1")
    store.embed(one, b"a", actor_id=SOMEONE.id)
    return one


def test_a_content_that_the_filter_leaves_out(keeping, tmp_path):
    directory = tmp_path / "exports"
    one = embedded_later(keeping, directory)

    with pytest.raises(ValueError, match=f"Version {one} is in the series"):
        keeping.export(directory, filter=OPEN)
    assert len(exports_in(directory)) == 1

    # A new series leaves the Version out, and with it the Event and the content.
    new = keeping.export(tmp_path / "new", filter=OPEN)
    assert new is not None
    assert one not in held(tmp_path / "new")
    assert not (new.path / "data" / "ocfl").exists() or not any(
        (new.path / "data" / "ocfl").rglob("content")
    )


def test_a_destroyed_content_that_the_filter_leaves_out(keeping, tmp_path):
    directory = tmp_path / "exports"
    one = embedded_later(keeping, directory)
    keeping.destroy([one], actor_id=SOMEONE.id, policy=REQUEST)

    added = keeping.export(directory, filter=OPEN)

    assert added is not None
    assert {record.type for record in added.records()} == {"event", "tombstone"}
    assert not list((added.path / "data" / "ocfl").rglob("content*"))


def test_a_content_that_the_filter_keeps(keeping, tmp_path):
    directory = tmp_path / "exports"
    keeping.append([SHARE, SOMEONE, FILE, version(FILE, "1", b"a")])
    keeping.export(directory, filter=OPEN, content=True)
    one = ids.version_id(FILE.id, "1")
    keeping.embed(one, b"a", actor_id=SOMEONE.id)

    keeping.export(directory, filter=OPEN)

    series = read(directory)
    [found] = [record for record in series.records(Version) if record.id == one]
    assert series.read_content(found) == b"a"


def test_a_hidden_content_after_two_that_are_no_reason_to_refuse(keeping, tmp_path):
    """The filter keeps one of them, and the series never had the other one."""
    directory = tmp_path / "exports"
    first, second = version(FILE, "1", b"a"), version(FILE, "2", b"b")
    never = version(FILE, "3", b"c", labels=SECRET)
    keeping.append([SHARE, SOMEONE, FILE, first, second, never])
    keeping.export(directory, filter=OPEN, content=True)
    keeping.append([relabel(SOMEONE, second, set=SECRET)])
    keeping.embed(first.id, b"a", actor_id=SOMEONE.id)
    keeping.embed(never.id, b"c", actor_id=SOMEONE.id)
    keeping.embed(second.id, b"b", actor_id=SOMEONE.id)

    with pytest.raises(ValueError, match=f"Version {second.id} is in the series"):
        keeping.export(directory, filter=OPEN)


def test_a_content_that_an_earlier_export_gave_out(keeping, tmp_path):
    directory = tmp_path / "exports"
    one = version(FILE, "1", b"a")
    keeping.append([SHARE, SOMEONE, FILE, one])
    keeping.embed(one.id, b"a", actor_id=SOMEONE.id)
    keeping.export(directory, filter=OPEN)
    keeping.append([relabel(SOMEONE, one, set=SECRET)])

    # This export has the Event only, and the series had the content before.
    added = keeping.export(directory, filter=OPEN)

    assert added is not None
    assert [record.type for record in added.records()] == ["event"]


def test_a_series_without_content_hides_none(keeping, tmp_path):
    directory = tmp_path / "exports"
    one = version(FILE, "1", b"a")
    keeping.append([SHARE, SOMEONE, FILE, one])
    keeping.export(directory, filter=OPEN, content=False)
    keeping.append([relabel(SOMEONE, one, set=SECRET)])
    keeping.embed(one.id, b"a", actor_id=SOMEONE.id)

    added = keeping.export(directory, filter=OPEN)

    assert added is not None
    assert [record.type for record in added.records()] == ["event", "event"]
    assert not (added.path / "data" / "ocfl").exists()


def test_a_content_of_a_version_that_the_series_left_out(keeping, tmp_path):
    directory = tmp_path / "exports"
    keeping.append([SHARE, SOMEONE, FILE, version(FILE, "1", b"a", labels=SECRET)])
    keeping.export(directory, filter=OPEN, content=True)
    one = ids.version_id(FILE.id, "1")
    keeping.embed(one, b"a", actor_id=SOMEONE.id)

    added = keeping.export(directory, filter=OPEN)

    # The embedded Event is left out with its target, and so is the content.
    assert added is not None
    assert list(added.records()) == []
    assert one not in held(directory)


def test_a_version_that_the_series_left_out_of_a_document_that_it_has(
    keeping, tmp_path
):
    """The filter keeps the Version by now and leaves out its Document, which is in the
    series. The Version stays out, so the export gives out nothing."""
    directory = tmp_path / "exports"
    one = version(FILE, "1", b"a", labels=SECRET)
    keeping.append([SHARE, SOMEONE, FILE, one])
    keeping.export(directory, filter=OPEN, content=True)
    keeping.append(
        [
            relabel(SOMEONE, one, unset=["confidentiality"]),
            relabel(SOMEONE, FILE, set=SECRET),
        ]
    )
    keeping.embed(one.id, b"a", actor_id=SOMEONE.id)

    added = keeping.export(directory, filter=OPEN)

    assert one.id not in held(directory)
    assert contents_in(added) == set()


def contents_in(export: Any) -> set[bytes]:
    files = (export.path / "data" / "ocfl").rglob("content*")
    return {path.read_bytes() for path in files if path.is_file()}


OTHER = document(SHARE, "b.txt")
FIRST, SECOND = version(FILE, "1", b"b"), version(FILE, "2", b"b")
OTHER_FIRST = version(OTHER, "1", b"b")


@pytest.mark.parametrize(
    ("restricted", "later", "one"),
    [
        (FILE, [SECOND], SECOND),
        (FILE, [], FIRST),
        (SHARE, [SECOND], SECOND),
        (SHARE, [OTHER, OTHER_FIRST], OTHER_FIRST),
    ],
    ids=["new version", "old version", "source", "new document of a source"],
)
def test_a_content_of_a_restricted_document_or_source(
    restricted, later, one, keeping, tmp_path
):
    """The Version itself is open, because it does not get the labels of its Document
    (section 3.4). A new series would leave it out with its Document."""
    directory = tmp_path / "exports"
    keeping.append([SHARE, SOMEONE, FILE, FIRST])
    keeping.export(directory, filter=OPEN, content=True)
    keeping.append([*later, relabel(SOMEONE, restricted, set=SECRET)])
    keeping.embed(one.id, b"b", actor_id=SOMEONE.id)

    message = f"{restricted.id} is in the series, .* content of Version {one.id}"
    with pytest.raises(ValueError, match=message):
        keeping.export(directory, filter=OPEN)
    assert len(exports_in(directory)) == 1
    new = keeping.export(tmp_path / "new", filter=OPEN)
    assert one.id not in held(tmp_path / "new")
    assert contents_in(new) == set()

    keeping.append([relabel(SOMEONE, restricted, unset=["confidentiality"])])
    assert contents_in(keeping.export(directory, filter=OPEN)) == {b"b"}


def test_a_run_that_finds_a_new_version_of_a_restricted_document(keeping, tmp_path):
    directory = tmp_path / "exports"
    connector = Fixed()
    connector.found = [found("a.txt", content=b"open")]
    keeping.run(connector, keeps=lambda one: True)
    keeping.append([SHARE, SOMEONE])
    keeping.export(directory, filter=OPEN)
    file = Draft(Document, ids.document_id(SOURCE, "a.txt"), {})
    keeping.append([relabel(SOMEONE, file, set=SECRET)])
    connector.found = [found("a.txt", "2", content=b"secret")]
    keeping.run(connector, keeps=lambda one: True)

    with pytest.raises(ValueError, match=f"Document {file.id} is in the series"):
        keeping.export(directory, filter=OPEN)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (
            [],
            [
                relabel(SOMEONE, FILE, set=SECRET),
                version(FILE, "2", b"b", labels=SECRET),
            ],
        ),
        ([relabel(SOMEONE, FILE, set=SECRET)], [SECOND]),
        (
            [],
            [
                relabel(SOMEONE, SHARE, set=SECRET),
                OTHER,
                relabel(SOMEONE, OTHER, set=SECRET),
                OTHER_FIRST,
            ],
        ),
    ],
    ids=["its version", "its document", "its new document"],
)
def test_a_content_that_the_series_leaves_out_anyway(before, after, keeping, tmp_path):
    """Then the export gives out nothing, so there is nothing to refuse."""
    directory = tmp_path / "exports"
    keeping.append([SHARE, SOMEONE, FILE, *before])
    keeping.export(directory, filter=OPEN, content=True)
    keeping.append(after)
    keeping.embed(after[-1].id, b"b", actor_id=SOMEONE.id)

    added = keeping.export(directory, filter=OPEN)

    assert after[-1].id not in held(directory)
    assert contents_in(added) == set()


def test_a_new_version_of_a_restricted_document_without_content(keeping, tmp_path):
    """The filter keeps its record, and there is no content to give out."""
    directory = tmp_path / "exports"
    keeping.append([SHARE, SOMEONE, FILE])
    keeping.export(directory, filter=OPEN, content=True)
    keeping.append([relabel(SOMEONE, FILE, set=SECRET), SECOND])

    assert keeping.export(directory, filter=OPEN) is not None
    assert SECOND.id in held(directory)


def test_a_filter_that_gives_no_answer(keeping, tmp_path):
    directory = tmp_path / "exports"
    one = embedded_later(keeping, directory)

    def unsure(record: Record, labels: Labels) -> Any:
        return None if record.id == one else is_open(record, labels)

    with pytest.raises(TypeError, match="not True or False"):
        keeping.export(directory, filter=RecordFilter(OPEN.description, unsure))


def after_the_end(store: Store, monkeypatch, write: Any) -> None:
    """Call write after the store chose the end of its next export, and before it
    checks the contents of the series, as another store can write then."""
    check = store._refuse_hidden_content

    def later(*arguments: Any) -> None:
        # In a thread, so that the test fails if the other store waits for the export.
        # Without the thread, both would wait for ever.
        ThreadPoolExecutor(1).submit(write).result(timeout=10)
        check(*arguments)

    monkeypatch.setattr(store, "_refuse_hidden_content", later)


def test_a_relabel_after_the_end_of_the_export(keeping, app, tmp_path, monkeypatch):
    directory = tmp_path / "exports"
    one = embedded_later(keeping, directory)

    def open_again() -> None:
        directories = {"content": tmp_path / "content", "keys": tmp_path / "keys"}
        with Store(app, **directories) as other:
            other.append(
                [relabel(SOMEONE, version(FILE, "1"), unset=["confidentiality"])]
            )

    after_the_end(keeping, monkeypatch, open_again)

    # The export ends before the Version is open again, so it would hold the content
    # of a Version that the filter leaves out.
    with pytest.raises(ValueError, match=f"Version {one} is in the series"):
        keeping.export(directory, filter=OPEN)


def test_a_content_copied_after_the_end_of_the_export(
    keeping, app, tmp_path, monkeypatch
):
    directory = tmp_path / "exports"
    keeping.append([SHARE, SOMEONE, FILE, version(FILE, "1", b"a")])
    keeping.export(directory, filter=OPEN, content=True)
    keeping.append([relabel(SOMEONE, version(FILE, "1"), set=SECRET)])
    one = ids.version_id(FILE.id, "1")

    def embed() -> None:
        directories = {"content": tmp_path / "content", "keys": tmp_path / "keys"}
        with Store(app, **directories) as other:
            other.embed(one, b"a", actor_id=SOMEONE.id)

    after_the_end(keeping, monkeypatch, embed)

    # The content is not in this export, which ends before it was copied.
    added = keeping.export(directory, filter=OPEN)
    assert added is not None
    assert [record.type for record in added.records()] == ["event"]
