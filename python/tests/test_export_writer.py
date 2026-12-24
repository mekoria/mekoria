"""The export writer, against the bag writer of the tests and the validator."""

import io
import json
import os
import random
import re
import shutil
import stat
import tracemalloc
from pathlib import Path

import bagit
import pytest
from bag_writer import seal, sha512, write
from golden_bag import GOLDEN_BAG
from honest_cell import DAY, HonestCell, timestamp
from spec_support import DIGEST, UUID_V7, leaf_hash, tree_nodes, tree_root
from test_validate import history, is_public
from test_validate_faults import change_inventories, object_of, rename, scene

from mekoria.export import (
    Export,
    ExportError,
    LimitReached,
    Limits,
    RecordFilter,
    Series,
    write_export,
)
from mekoria.export.writer import _Files
from mekoria.models import (
    Document,
    Event,
    Person,
    Tombstone,
    Version,
    read_record,
    record_from_dict,
)
from mekoria.validate import validate
from mekoria.values import instant

CHECKSUMS = {"manifest-sha512.txt", "tagmanifest-sha512.txt"}


def files_of(bag: Path) -> dict[str, object]:
    """Return the files of a bag, without what depends on the order of the lines
    and of the members in the records."""
    found = {}
    for path in sorted(bag.rglob("*")):
        name = path.relative_to(bag).as_posix()
        data = None if path.is_dir() else path.read_bytes()
        if name.startswith("data/records/"):
            records = [json.loads(line) for line in data.splitlines()]
            data = {record["id"]: record for record in records}
            assert len(data) == len(records)
        elif name == "bag-info.txt":
            lines = data.splitlines()
            data = [line for line in lines if not line.startswith(b"Payload-Oxum: ")]
            assert len(data) == len(lines) - 1
        elif name in ("data/tree.jsonl", "data/manifest.json"):
            lines = data.splitlines() if name.endswith("l") else [data]
            data = [json.loads(line) for line in lines]
        found[name] = None if name in CHECKSUMS else data
    return found


def write_again(
    export: Export, path: Path, previous=None, rng=None, has_content=None, series=None
) -> Export:
    """Write an export that was read, with its records in another order.

    series is the one that ends with the export, if it is incremental: an `embedded`
    Event can target a Version of an earlier export. With no has_content, the new
    export has content if the one that was read has.
    """
    if has_content is None:
        has_content = export.manifest.scope.content == "included"
    records = list(export.records())
    if rng:
        rng.shuffle(records)

    def content(version):
        read = series or export
        as_path = rng and rng.random() < 0.5
        return read.content_path(version) if as_path else read.read_content(version)

    manifest = export.manifest
    return write_export(
        path,
        iter(records),
        cell_id=manifest.cell_id,
        created_at=manifest.created_at,
        content=content if has_content else None,
        previous=previous,
        actor_id=manifest.actor_id,
        export_id=manifest.export_id,
    )


def test_the_golden_bag_is_written_again(tmp_path):
    written = write_again(Export(GOLDEN_BAG), tmp_path / "bag")
    assert written.path == tmp_path / "bag"
    assert files_of(written.path) == files_of(GOLDEN_BAG)
    assert os.listdir(tmp_path) == ["bag"]
    assert validate([written.path]).result == "valid"
    bagit.Bag(str(written.path)).validate()


def test_the_golden_bag_without_its_content(tmp_path):
    written = write_again(Export(GOLDEN_BAG), tmp_path / "bag", has_content=False)
    found, expected = files_of(written.path), files_of(GOLDEN_BAG)
    expected["data/manifest.json"][0]["scope"]["content"] = "omitted"
    info = expected["bag-info.txt"]
    place = info.index(b"Mekoria-Export-Scope: full")
    info[place] += b", metadata-only"
    assert found == {
        name: value
        for name, value in expected.items()
        if not name.startswith("data/ocfl")
    }


@pytest.mark.parametrize("seed", range(40))
def test_every_export_that_a_cell_writes(seed, tmp_path):
    rng = random.Random(seed)
    (tmp_path / "new").mkdir()
    for last in history(tmp_path / "old", seed, is_discreet=True):
        before = [tmp_path / "new" / export.id for export in last.series[:-1]]
        previous = Series(before) if before else None
        path = tmp_path / "new" / last.id
        series = Series(export.path for export in last.series)
        if "filter" in last.manifest["scope"]:
            write_filtered(last, path, previous, rng, series=series)
        else:
            write_again(Export(last.path), path, previous, rng, series=series)
        assert files_of(path) == files_of(last.path)


def has_grown(export) -> bool:
    """Tell whether an object of an export has versions of an earlier export."""
    for path in export.path.glob("data/ocfl/*/*/*/inventory.json"):
        found = {one.name for one in path.parent.iterdir() if one.is_dir()}
        if json.loads(path.read_bytes())["versions"].keys() - found:
            return True
    return False


def test_histories_have_what_the_test_above_needs(tmp_path):
    grown = empty = omitted = forced = later = raised = lowered = 0
    filled = filled_later = back = silent = 0
    for seed in range(40):
        for last in history(tmp_path / str(seed), seed, is_discreet=True):
            if len(last.series) > 1:
                back += last.series[-2].created > last.created
            if "filter" in last.manifest["scope"]:
                filled += any(last.path.glob("data/ocfl/*/*/*/v1/content/*"))
                filled_later += has_grown(last)
                covered = last.cell_records[last.manifest["tree"]["base"] :]
                omitted += len(covered) > len(last.records)

                def now(record, labels=last.cell_labels):
                    return is_public({"labels": labels[record["id"]]})

                # Records that the filter would leave out, and that a rule keeps.
                forced += not all(map(now, last.records))
                # Claims that the filter keeps, and that name a record it leaves out.
                claims = [r for r in covered if r["type"] in ("edge", "decision")]
                silent += any(now(r) and r not in last.records for r in claims)
                later += len(last.series) > 1
                # Records whose relabels change what the filter answers.
                new = [r for r in last.cell_records if r["id"] not in before(last)]
                raised += any(is_public(r) and not now(r) for r in new)
                lowered += any(now(r) and not is_public(r) for r in new)
                continue
            empty += bool(last.empty)
            grown += has_grown(last)
    assert min(grown, empty, omitted, forced, later, raised, lowered, silent) > 5
    assert min(filled, back) > 5 and filled_later > 2


def before(export) -> set[str]:
    """Return the ids of the records that the earlier exports of a series hold."""
    return {r["id"] for one in export.series[:-1] for r in one.records}


# One cell, to write its exports with other arguments


class Cell(HonestCell):
    """A cell whose exports the writer writes."""

    def __init__(self, directory: Path) -> None:
        super().__init__(directory / "cell")
        self.person_1 = self.person(self.source(), "a@example.com")
        self.source_1 = self.records[self.person_1["source_id"]]
        self.quote = self.document(self.source_1, "quote")

    def all(self) -> list:
        return [record_from_dict(record) for record in self.records.values()]

    def after(self, export: Export) -> list:
        held = {record.id for record in export.records()}
        return [record for record in self.all() if record.id not in held]

    def send(self, path: Path, records=None, **options) -> Export:
        return write_export(
            path,
            self.all() if records is None else records,
            **{
                "cell_id": self.id,
                "created_at": timestamp(self.clock),
                "content": lambda version: self.content[version.content.digest],
                **options,
            },
        )


@pytest.fixture
def cell(tmp_path) -> Cell:
    return Cell(tmp_path)


def test_exports_with_no_records(cell, tmp_path):
    for content in (None, lambda version: b""):
        name = "with" if content else "without"
        first = cell.send(tmp_path / name, [], content=content)
        assert list(first.records()) == []
        assert first.manifest.tree.to_dict() == {
            "base": 0,
            "size": 0,
            "root": f"sha512:{sha512(b'')}",
        }
        second = cell.send(
            tmp_path / f"{name}-2", [], content=content, previous=Series([first.path])
        )
        assert second.manifest.scope.previous_export_id == first.manifest.export_id
        assert validate([first.path, second.path]).result == "valid"


def test_the_cell_is_that_of_previous(cell, tmp_path):
    previous = Series([cell.send(tmp_path / "0").path])
    cell.clock += DAY
    cell.document(cell.source_1, "other")
    records = cell.after(previous)
    export = write_export(
        tmp_path / "1",
        records,
        created_at=timestamp(cell.clock),
        content=lambda version: b"",
        previous=previous,
    )
    assert export.manifest.cell_id == cell.id
    assert list(export.records()) == records


def test_a_series_is_continued(cell, tmp_path):
    cell.version(cell.quote, "1", b"one")
    paths = [cell.send(tmp_path / "0").path]
    for number in range(1, 4):
        cell.clock += DAY
        version = cell.version(cell.quote, str(number + 1), b"one")
        cell.relabel(cell.person_1, version, {"x-a": number})
        series = Series(paths)
        records = cell.after(series)
        paths.append(cell.send(tmp_path / str(number), records, previous=series).path)
    read = Series(paths)
    assert validate(paths).result == "valid"
    assert [read.labels(v).custom for v in read.records(Version)] == [
        {},
        *({"x-a": number} for number in range(1, 4)),
    ]
    assert [read.read_content(v) for v in read.records(Version)] == [b"one"] * 4


def test_content_is_asked_for_what_the_export_holds(cell, tmp_path):
    kept = cell.version(cell.quote, "1", b"kept")
    destroyed = cell.version(cell.quote, "2", b"destroyed")
    cell.version(cell.quote, "3", kind="fingerprint")
    cell.version(cell.quote, "4", kind="referenced")
    cell.destroy(cell.person_1, destroyed)
    asked = []

    def content(version):
        asked.append(version.id)
        return b"kept"

    cell.send(tmp_path / "bag", content=content)
    assert asked == [kept["id"]]


@pytest.mark.parametrize("kind", ["fingerprint", "referenced"])
def test_content_of_versions_that_are_embedded_later(kind, cell, tmp_path):
    """The Event can be in the export of its target or in a later one."""
    old = cell.version(cell.quote, "1", b"old", kind=kind)
    same = cell.version(cell.quote, "2", b"same", kind=kind)
    new = cell.version(cell.quote, "3", b"new")
    cell.embed(cell.person_1, same, b"same")
    asked = []

    def content(version):
        assert isinstance(version, Version)
        asked.append((version.native_id, version.content.kind))
        return cell.content[version.content.digest]

    for seed in range(3):
        records = cell.all()
        random.Random(seed).shuffle(records)
        first = cell.send(tmp_path / f"first-{seed}", records, content=content)
        assert sorted(asked) == [("2", kind), ("3", "embedded")]
        asked.clear()
    cell.clock += DAY
    cell.embed(cell.person_1, old, b"old")
    newest = cell.version(cell.quote, "4", b"newest")
    previous = Series([first.path])
    records = cell.after(first)
    second = cell.send(tmp_path / "second", records, content=content, previous=previous)
    assert sorted(asked) == [("1", kind), ("4", "embedded")]

    read = Series([first.path, second.path])
    found = {
        v.id: (ocfl_version(read, v), read.read_content(v)) for v in versions(read)
    }
    # In the order in which the cell wrote the pointers.
    assert found == {
        new["id"]: ("v1", b"new"),
        same["id"]: ("v2", b"same"),
        old["id"]: ("v3", b"old"),
        newest["id"]: ("v4", b"newest"),
    }
    assert validate([first.path, second.path]).result == "valid"


def versions(read: Export | Series) -> list[Version]:
    return list(read.records(Version))


def ocfl_version(read: Export | Series, version: Version) -> str:
    """Return the OCFL version that has the content of a Version, such as v1."""
    return read.content_path(version).parents[1].name


def test_content_that_is_embedded_later_and_destroyed_in_one_export(cell, tmp_path):
    version = cell.version(cell.quote, "1", b"one", kind="fingerprint")
    first = cell.send(tmp_path / "first")
    cell.clock += DAY
    cell.embed(cell.person_1, version, b"one")
    cell.destroy(cell.person_1, version)
    options = {"previous": Series([first.path]), "content": lambda _: pytest.fail()}
    second = cell.send(tmp_path / "second", cell.after(first), **options)
    [root] = second.path.glob("data/ocfl/????/????/*")
    assert sorted(os.listdir(root / "v1")) == [
        "inventory.json",
        "inventory.json.sha512",
    ]
    assert validate([first.path, second.path]).result == "valid"


@pytest.mark.parametrize("check", [True, False])
def test_embedded_events_that_make_no_export(cell, tmp_path, check):
    version = cell.version(cell.quote, "1", b"one", kind="fingerprint")
    cell.embed(cell.person_1, version, b"one")
    path, records = tmp_path / "bag", cell.all()
    message = f"^{version['id']}: an embedded Event targets it, and no Version has"
    left = renumbered(without(records, Version, 0))
    is_refused(cell, path, ValueError, message, left, check=check)
    options = {"content": lambda version: b"two", "check": check}
    message = f"^version {version['id']}: .* not have its digest"
    is_refused(cell, path, ValueError, message, records, **options)


def test_an_embedded_event_with_another_digest_than_its_target(cell, tmp_path):
    version = cell.version(cell.quote, "1", b"one", kind="fingerprint")
    cell.embed(cell.person_1, version, b"two")
    content = {"content": lambda version: b"two"}
    message = "not valid.*: version-pointer fails at "
    is_refused(cell, tmp_path / "bag", ExportError, message, **content)


def test_large_content_is_not_kept_in_memory(cell, tmp_path):
    data = random.Random(0).randbytes(1000) * 30_000
    (tmp_path / "large").write_bytes(data)
    cell.version(cell.quote, "1", data)
    cell.version(cell.quote, "2", b"two")
    memory = []

    def content(version):
        if version.native_id == "1":
            tracemalloc.start()
            return tmp_path / "large"
        # The first one is written now.
        memory.append(tracemalloc.get_traced_memory()[1])
        tracemalloc.stop()
        return b"two"

    written = cell.send(tmp_path / "bag", content=content)
    assert memory[0] < 5_000_000
    large = next(v for v in written.records(Version) if v.native_id == "1")
    assert written.read_content(large) == data


def test_content_from_an_open_file(cell, tmp_path):
    data = random.Random(0).randbytes(3_000_000)
    cell.version(cell.quote, "1", data)
    opened = io.BytesIO(data)

    written = cell.send(tmp_path / "bag", content=lambda version: opened)

    assert opened.closed
    assert [written.read_content(v) for v in written.records(Version)] == [data]


def test_content_from_a_file_that_fails(cell, tmp_path):
    class Failing(io.BytesIO):
        def read(self, *_):
            raise RuntimeError("it is damaged")

    cell.version(cell.quote, "1", b"one")
    opened = Failing()
    content = {"content": lambda version: opened}
    is_refused(cell, tmp_path / "bag", RuntimeError, "it is damaged", **content)
    assert opened.closed


def test_content_that_cannot_be_written(cell, tmp_path, monkeypatch):
    """The open file that was given is closed, although nothing read it."""
    make = _Files.open

    def full(files: _Files, name: str):
        if "/content/" in name:
            raise OSError("No space left on device")
        return make(files, name)

    monkeypatch.setattr(_Files, "open", full)
    cell.version(cell.quote, "1", b"one")
    opened = io.BytesIO(b"one")
    content = {"content": lambda version: opened}
    is_refused(cell, tmp_path / "bag", OSError, "No space left", **content)
    assert opened.closed


def test_the_export_id_is_made(cell, tmp_path, monkeypatch):
    monkeypatch.setattr("time.time_ns", lambda: 0x0123456789AB * 10**6 + 999_999)
    ids = [cell.send(tmp_path / str(n)).manifest.export_id for n in range(20)]
    assert len(set(ids)) == 20
    # A version 7 UUID starts with the time in milliseconds.
    assert {id[:15] for id in ids} == {"01234567-89ab-7"}
    assert validate([tmp_path / "0"]).result == "valid"


def test_a_document_with_over_nine_versions(cell, tmp_path):
    for number in range(11):
        cell.version(cell.quote, str(number), b"%d" % number)
    records = cell.all()[::-1]
    first = cell.send(tmp_path / "first", records)
    cell.clock += DAY
    cell.version(cell.quote, "11", b"11")
    second = cell.send(
        tmp_path / "second", cell.after(first), previous=Series([first.path])
    )
    [inventory] = second.path.glob("data/ocfl/*/*/*/inventory.json")
    versions = json.loads(inventory.read_bytes())["versions"]
    assert list(versions) == [f"v{number}" for number in range(1, 13)]


def test_the_version_directories_that_have_an_inventory(cell, tmp_path):
    """The last version of each export, and the one whose content was destroyed."""

    def found(export: Export) -> dict[str, set[str]]:
        files = export.path.glob("data/ocfl/*/*/*/v*/*")
        names: dict[str, set[str]] = {}
        for path in files:
            names.setdefault(path.parent.name, set()).add(path.name)
        return names

    versions = [cell.version(cell.quote, str(n), b"%d" % n) for n in range(1, 5)]
    cell.destroy(cell.person_1, versions[1])
    first = cell.send(tmp_path / "first")
    cell.clock += DAY
    for number in (5, 6):
        cell.version(cell.quote, str(number), b"%d" % number)
    second = cell.send(
        tmp_path / "second", cell.after(first), previous=Series([first.path])
    )

    copy = {"inventory.json", "inventory.json.sha512"}
    assert found(first) == {
        "v1": {"content"},
        "v2": copy,
        "v3": {"content"},
        "v4": {"content"} | copy,
    }
    assert found(second) == {"v5": {"content"}, "v6": {"content"} | copy}
    for export, last in ((first, "v4"), (second, "v6")):
        [root] = export.path.glob("data/ocfl/????/????/*")
        for name in copy:
            assert (root / name).read_bytes() == (root / last / name).read_bytes()
    assert validate([first.path, second.path]).result == "valid"


def test_the_files_are_written_beside_the_export(cell, tmp_path):
    # A rename to another file system fails.
    cell.version(cell.quote, "1", b"one")
    (tmp_path / "in").mkdir()
    found = []

    def content(version):
        found.extend(os.listdir(tmp_path / "in"))
        return b"one"

    cell.send(tmp_path / "in" / "bag", content=content)
    assert len(found) == 1 and found[0].startswith(".mekoria-")


def test_the_limits_of_the_series(cell, tmp_path):
    first = cell.send(tmp_path / "first")
    cell.clock += DAY
    cell.version(cell.quote, "1", b"one", labels={"x-a": "a" * 10_000})
    records = cell.after(first)
    series = Series([first.path], Limits(json_bytes=5_000))
    path, message = tmp_path / "bag", "^version .*: a JSON text is over 5000 bytes"
    is_refused(cell, path, LimitReached, message, records, previous=series)
    assert cell.send(path, records, previous=Series([first.path]))


def test_the_limits_of_a_first_export(cell, tmp_path):
    path = tmp_path / "bag"
    small, large = Limits(line_length=50), Limits(line_length=1_000)
    message = "not valid.* was not made: .* over 50 characters"
    is_refused(cell, path, ExportError, message, limits=small)

    export = cell.send(path, limits=large)

    assert export.limits == large
    assert cell.send(tmp_path / "default").limits == Limits()


@pytest.mark.parametrize("check", [True, False])
@pytest.mark.parametrize(
    ("value", "limits", "message"),
    [
        ("a" * 10_000, Limits(json_bytes=5_000), "is over 5000 bytes"),
        ([[[[[[1]]]]]], Limits(json_depth=7), "is nested over 7 deep"),
        ([1] * 1_000, Limits(model_items=1_000), "has over 1000 commas"),
    ],
    ids=["json_bytes", "json_depth", "model_items"],
)
def test_a_record_over_a_limit_is_not_written(
    value, limits, message, check, cell, tmp_path
):
    """Nothing could read it with these limits, and so no export could follow it."""
    version = cell.version(cell.quote, "1", b"one", labels={"x-a": value})
    path, options = tmp_path / "bag", {"check": check, "limits": limits}
    message = f"^version {version['id']}: .* {message}"
    is_refused(cell, path, LimitReached, message, **options)

    # A record that a filter leaves out is not in the export.
    others = RecordFilter("no Versions", lambda one, _: not isinstance(one, Version))
    export = cell.send(path, filter=others, **options)
    assert len(list(export.records())) == len(cell.records) - 1


@pytest.mark.parametrize("name", ["json_bytes", "json_depth", "model_items"])
def test_a_record_as_large_as_a_limit_is_written(name, cell, tmp_path):
    """The line feed after it does not count, as for the reader."""
    value = [[[[[["a" * 100] * 100]]]]]
    cell.version(cell.quote, "1", b"one", labels={"x-a": value})
    first = cell.send(tmp_path / "first")
    [line] = (first.path / "data/records/version.jsonl").read_bytes().splitlines()
    most = {
        "json_bytes": len(line),
        # The record, its labels, and the six lists.
        "json_depth": 8,
        "model_items": sum(map(line.count, (b",", b"[", b"{"))),
    }[name]

    export = cell.send(tmp_path / "bag", limits=Limits(**{name: most}))

    assert len(list(export.records())) == len(cell.records)
    less = Limits(**{name: most - 1})
    is_refused(cell, tmp_path / "less", LimitReached, "^version ", limits=less)


@pytest.mark.parametrize("check", [True, False])
def test_a_record_over_a_limit_in_the_series(check, cell, tmp_path):
    """The one who wrote it had other limits."""
    cell.version(cell.quote, "1", b"one", labels={"x-a": [1] * 1_000})
    first = cell.send(tmp_path / "first")
    series = Series([first.path], Limits(model_items=1_000))
    # The validator does not use this limit.
    assert validate([first.path], limits=series.limits).result == "valid"
    message = "version.jsonl:1: .* over 1000 commas"
    options = {"previous": series, "check": check}
    is_refused(cell, tmp_path / "bag", LimitReached, message, [], **options)


@pytest.mark.parametrize("check", [True, False])
@pytest.mark.parametrize("limits", [Limits(model_items=1_000), Limits(json_depth=7)])
@pytest.mark.parametrize("filter", [None, RecordFilter("all", lambda one, _: True)])
def test_a_record_over_a_limit_in_an_earlier_export(
    filter, limits, check, cell, tmp_path
):
    """With a filter, the writer reads the records of every export of the series.
    Without one, only the validator does, and it does not use `model_items`."""
    cell.version(cell.quote, "1", b"one", labels={"x-a": [[[[[[1] * 1_000]]]]]})
    paths = [cell.send(tmp_path / "early", filter=filter).path]
    paths.append(
        cell.send(tmp_path / "last", [], previous=Series(paths), filter=filter).path
    )
    path = tmp_path / "bag"
    options = {"previous": Series(paths, limits), "filter": filter, "check": check}
    message = r"early.*version\.jsonl:1: "
    if filter is not None:
        is_refused(cell, path, LimitReached, message, [], **options)
    elif check and limits.json_depth == 7:
        message = f"not valid.*{message}.* nested over 7 deep"
        is_refused(cell, path, ExportError, message, [], **options)
    else:
        assert cell.send(path, [], **options)


def test_limits_that_are_not_those_of_the_series(cell, tmp_path):
    limits = Limits(json_bytes=20_000)
    first = cell.send(tmp_path / "first", limits=limits)
    cell.clock += DAY
    cell.version(cell.quote, "1", b"one")
    records, series = cell.after(first), Series([first.path], limits)
    path, message = tmp_path / "bag", "limits are not those of previous"
    is_refused(
        cell, path, ValueError, message, records, previous=series, limits=Limits()
    )

    same = Limits(json_bytes=20_000)
    assert cell.send(path, records, previous=series, limits=same).limits == limits


class EmptySeries(Series):
    """A series that is false as a list with nothing in it is."""

    def __len__(self) -> int:
        return 0


class EmptyLimits(Limits):
    def __len__(self) -> int:
        return 0


def test_a_series_and_limits_that_are_false_are_still_used(cell, tmp_path):
    first = cell.send(tmp_path / "first")
    cell.clock += DAY
    cell.version(cell.quote, "1", b"one", labels={"x-a": "a" * 10_000})
    limits = EmptyLimits(json_bytes=5_000)
    series, records = EmptySeries([first.path], limits), cell.after(first)
    assert not series and not limits
    path, message = tmp_path / "second", "over 5000 bytes"
    is_refused(cell, path, LimitReached, message, records, previous=series)
    is_refused(cell, path, LimitReached, message, limits=limits, check=False)
    larger = EmptyLimits(json_bytes=20_000)
    second = cell.send(path, records, previous=EmptySeries([first.path], larger))
    assert second.manifest.scope.range == "incremental"
    assert second.limits is larger
    paths = [first.path, second.path]
    assert validate(paths).result == "valid"
    assert validate(paths, limits=limits).result != "valid"
    line = (second.path / "data/records/version.jsonl").read_bytes()
    assert read_record(line).native_id == "1"
    for read in (
        lambda: list(Export(second.path, limits).records(Version)),
        lambda: list(Series(paths, limits).records(Version)),
        lambda: read_record(line, limits),
    ):
        with pytest.raises(LimitReached):
            read()


@pytest.mark.skipif(os.name != "posix", reason="Windows has no such modes")
def test_others_can_read_the_export_as_any_new_directory(cell, tmp_path):
    cell.send(tmp_path / "bag")
    (tmp_path / "other").mkdir()
    modes = {
        stat.S_IMODE((tmp_path / name).stat().st_mode) for name in ("bag", "other")
    }
    assert len(modes) == 1


# What is refused


@pytest.fixture
def filled(cell) -> Cell:
    cell.version(cell.quote, "1", b"one")
    cell.version(cell.quote, "2", b"two")
    cell.event(cell.person_1, cell.quote)
    cell.event(cell.person_1, cell.quote, action="modified")
    cell.event(cell.person_1, cell.quote, action="modified")
    return cell


def is_refused(cell: Cell, path: Path, error, match: str, records=None, **options):
    """Check that the writer raises an error and leaves nothing behind."""
    before = sorted(os.listdir(path.parent))
    with pytest.raises(error, match=match) as raised:
        cell.send(path, records, **options)
    assert sorted(os.listdir(path.parent)) == before
    return raised.value


def without(records: list, kind: type, number: int) -> list:
    left = [record for record in records if isinstance(record, kind)][number]
    return [record for record in records if record is not left]


def changed(records: list, kind: type, number: int, **fields) -> list:
    old = [record for record in records if isinstance(record, kind)][number]
    new = type(old).model_construct(**{**dict(old), **fields})
    return [new if record is old else record for record in records]


def renumbered(records: list, first: int = 0) -> list:
    """Return the records with the next positions from first on."""
    return [
        record.model_copy(update={"seq": seq})
        for seq, record in enumerate(records, first)
    ]


LATE = timestamp(1000 * DAY)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        # The id of a Document does not depend on the cell_id.
        (lambda r: changed(r, Document, 0, cell_id=UUID_V7), "^document .*its cell_id"),
        (lambda r: r[1:], "^no record has the seq 0, and one has a later seq$"),
        (lambda r: without(r, Event, 1), "^no record has the seq 6, and one has a"),
        (lambda r: changed(r, Event, 2, seq=6), "^event .* another .* has the seq 6$"),
        (lambda r: changed(r, Event, 2, seq=8), "^no record has the seq 7, and one"),
        (lambda r: [*r, r[-4]], "^version .*: another record has the seq 4$"),
        (lambda r: changed(r, Version, 0, location=""), "^version .* location: "),
        (lambda r: [*r, Document.model_construct()], "^document without an id: "),
        (
            lambda r: changed(
                r,
                Version,
                0,
                content=type(r[3].content).model_construct(
                    **dict(r[3].content) | {"digest": "sha512:../../../../../../out"}
                ),
            ),
            "^version .* content",
        ),
    ],
)
@pytest.mark.parametrize("check", [True, False])
def test_records_that_make_no_export(filled, tmp_path, change, message, check):
    records = change(filled.all())
    is_refused(filled, tmp_path / "bag", ValueError, message, records, check=check)


def test_arguments_that_make_no_export(filled, tmp_path):
    path = tmp_path / "bag"
    for options, error, message in (
        ({"cell_id": "a"}, ValueError, "cell_id"),
        ({"cell_id": None}, ValueError, "without previous needs a cell_id"),
        ({"created_at": "2026-02-30T00:00:00Z"}, ValueError, "created_at"),
        ({"export_id": ""}, ValueError, "export_id"),
        ({"actor_id": "a"}, ValueError, "actor_id"),
        ({"records": [{"type": "source"}]}, TypeError, "a dict is not a record"),
        ({"previous": tmp_path}, TypeError, "previous is a .*, not a Series"),
        ({"content": lambda version: None}, TypeError, "gave a NoneType for version"),
        ({"content": lambda version: "one"}, TypeError, "gave a str for version"),
        ({"content": lambda version: b"one"}, ValueError, "not have its digest"),
        ({"content": lambda version: tmp_path / "no"}, FileNotFoundError, "no"),
    ):
        is_refused(filled, path, error, message, **options)
    with pytest.raises(FileNotFoundError):
        filled.send(tmp_path / "no" / "bag")


def test_a_series_that_the_export_cannot_follow(filled, tmp_path):
    first = filled.send(tmp_path / "first")
    other = Cell(tmp_path / "other")
    other.id = filled.uuid7()
    for options, message in (
        ({"cell_id": other.id}, "its cell_id is not that"),
        ({"content": None}, "its scope.content is not that"),
        (
            {},
            "^source .*: its seq is 0, and the next one after the last export of "
            "previous is 8$",
        ),
    ):
        options = {"previous": Series([first.path]), **options}
        is_refused(filled, tmp_path / "bag", ValueError, message, **options)
    filled.clock += DAY
    for _ in range(2):
        filled.event(filled.person_1, filled.quote)
    records = filled.after(first)
    previous = Series([first.path])
    assert previous.next_seq == records[0].seq == 8
    for given, message in (
        (records[1:], "^no record has the seq 8, and one has a later seq$"),
        (
            renumbered(records, 7),
            "seq is 7, and the next one after the last export of previous is 8$",
        ),
    ):
        path = tmp_path / "bag"
        is_refused(filled, path, ValueError, message, given, previous=previous)


@pytest.mark.parametrize("make", [Path.mkdir, Path.touch, lambda p: p.symlink_to("no")])
def test_nothing_is_replaced(filled, tmp_path, make):
    path = tmp_path / "bag"

    def content(version):
        # Something else makes it while the export is written.
        if not os.path.lexists(path):
            make(path)
        return filled.content[version.content.digest]

    with pytest.raises(FileExistsError):
        filled.send(path, content=content)
    assert os.listdir(tmp_path) == ["bag"]
    # It is noticed before any record is read.
    records = (pytest.fail("a record was read") for _ in range(1))
    is_refused(filled, path, FileExistsError, "never replaces it", records)
    assert not (path.is_dir() and os.listdir(path))


def test_nothing_is_left_after_an_interruption(filled, tmp_path):
    def content(version):
        raise KeyboardInterrupt

    is_refused(filled, tmp_path / "bag", KeyboardInterrupt, "^$", content=content)


def test_an_export_that_is_not_valid(filled, tmp_path):
    records = renumbered(without(filled.all(), Person, 0))
    message = r"not valid.*: reference-found fails at .* \(and 2 more\)$"
    error = is_refused(filled, tmp_path / "bag", ExportError, message, records)
    assert str(tmp_path) not in str(error)
    filled.send(tmp_path / "bag", records, check=False)
    report = validate([tmp_path / "bag"])
    assert {finding.name for finding in report.failed} == {"reference-found"}


def test_a_series_that_is_not_valid(filled, tmp_path):
    first = filled.send(tmp_path / "first")
    with open(first.path / "bagit.txt", "ab") as file:
        file.write(b"\n")
    filled.clock += DAY
    series = Series([first.path])
    message = f"not valid.*: in {re.escape(str(first.path))}, bag-"
    is_refused(filled, tmp_path / "bag", ExportError, message, [], previous=series)
    filled.send(tmp_path / "bag", [], previous=series, check=False)


def test_an_export_id_that_the_series_has(filled, tmp_path):
    first = filled.send(tmp_path / "first")
    second = filled.send(tmp_path / "second", [], previous=Series([first.path]))
    series = Series([first.path, second.path])
    for export in series.exports:
        options = {"previous": series, "export_id": export.manifest.export_id}
        message = f"the export_id is that of {re.escape(str(export.path))}$"
        is_refused(filled, tmp_path / "bag", ValueError, message, [], **options)


def test_a_path_inside_an_export_of_the_series(filled, tmp_path):
    first = filled.send(tmp_path / "first")
    second = filled.send(tmp_path / "second", [], previous=Series([first.path]))
    (tmp_path / "link").symlink_to(second.path / "data")
    series = Series([first.path, second.path])
    for directory in (first.path, second.path / "data/records", tmp_path / "link"):
        for check in (True, False):
            path, message = directory / "bag", "is inside the export"
            options = {"previous": series, "check": check}
            is_refused(filled, path, ValueError, message, [], **options)
    assert validate([first.path, second.path]).result == "valid"


def test_a_manifest_over_a_limit_of_the_series(cell, tmp_path):
    """It is longer than that of the first one, because it has the id of that one."""
    first = cell.send(tmp_path / "first")
    data = (first.path / "data/manifest.json").read_bytes()
    items = sum(map(data.count, (b",", b"[", b"{")))
    path = tmp_path / "bag"
    message = f"^{re.escape(str(path / 'data/manifest.json'))}"
    # The validator compares it with the first limit, and not with the second.
    for limits, check, error in (
        (Limits(json_bytes=len(data)), True, ExportError),
        (Limits(json_bytes=len(data)), False, LimitReached),
        (Limits(model_items=items), True, LimitReached),
        (Limits(model_items=items), False, LimitReached),
    ):
        options = {"previous": Series([first.path], limits), "check": check}
        found = message if error is LimitReached else "not valid.* was not made: "
        is_refused(cell, path, error, found, [], **options)


@pytest.mark.parametrize("by_records", [True, False])
def test_the_working_directory_can_change(cell, tmp_path, monkeypatch, by_records):
    (tmp_path / "in").mkdir()

    def records(given):
        yield from given
        if by_records:
            os.chdir(tmp_path / "in")

    def content(version):
        os.chdir(tmp_path / "in")
        return cell.content[version.content.digest]

    cell.version(cell.quote, "1", b"one")
    monkeypatch.chdir(tmp_path)
    first = cell.send(Path("0"), records(cell.all()), content=content)
    assert first.path == tmp_path / "0"

    cell.clock += DAY
    cell.version(cell.quote, "2", b"two")
    monkeypatch.chdir(tmp_path)
    options = {"content": content, "previous": Series([Path("0")])}
    second = cell.send(Path("1"), records(cell.after(first)), **options)
    assert second.path == tmp_path / "1"
    assert os.listdir(tmp_path / "in") == []
    assert sorted(os.listdir(tmp_path)) == ["0", "1", "in"]


def test_which_records_of_the_earlier_exports_are_read(cell, tmp_path):
    """All of the last one, for the tree, and the Versions of each for an Event."""
    old = cell.version(cell.quote, "1", b"one", kind="fingerprint")
    cell.version(cell.quote, "2", b"two")
    first = cell.send(tmp_path / "first")
    second = cell.send(tmp_path / "second", [], previous=Series([first.path]))
    name = first.path / "data/records/version.jsonl"
    name.write_bytes(b"{}\n")
    cell.clock += DAY
    both = {"previous": Series([first.path, second.path]), "check": False}
    alone = {"previous": Series([first.path]), "check": False}
    path = tmp_path / "bag"
    is_refused(cell, path, ExportError, r"version\.jsonl:1", [], **alone)
    cell.version(cell.quote, "3", b"three")
    third = cell.send(tmp_path / "third", cell.all()[-1:], **both)
    assert [ocfl_version(third, version) for version in versions(third)] == ["v2"]
    cell.embed(cell.person_1, old, b"one")
    records = cell.all()[-2:]
    is_refused(cell, path, ExportError, r"version\.jsonl:1", records, **both)


# The times, and the versions of the OCFL objects


def test_a_clock_that_steps_back(cell, tmp_path):
    """The writer takes the times as they are (section 3.5)."""
    paths, made = [], []
    for number in range(3):
        for half in range(2):
            cell.version(cell.quote, f"{number}.{half}", b"%d.%d" % (number, half))
            cell.clock -= DAY // 8
        previous = Series(paths) if paths else None
        records = cell.all()[previous.next_seq if previous else 0 :]
        export = cell.send(tmp_path / str(number), records, previous=previous)
        paths.append(export.path)
        made.append(instant(export.manifest.created_at))
        written = [instant(record.recorded_at) for record in records]
        assert written == sorted(written, reverse=True)
        assert all(time > made[-1] for time in written)
        # A record of the next export is earlier than this export.
        cell.clock -= DAY // 8
    assert made == sorted(made, reverse=True)
    read = Series(paths)
    found = {v.native_id: ocfl_version(read, v) for v in versions(read)}
    assert list(found.values()) == [f"v{number}" for number in range(1, 7)]
    assert list(found) == ["0.0", "0.1", "1.0", "1.1", "2.0", "2.1"]
    report = validate(paths)
    assert report.result == "valid"
    assert "time-order" in {note.name for note in report.notes}


def test_the_order_of_seq_numbers_the_content(cell, tmp_path):
    """Not the order of the native ids, of the times or of the records given."""
    old = cell.version(cell.quote, "1", b"one", kind="fingerprint")
    cell.version(cell.quote, "9", b"nine")
    cell.clock -= DAY // 2
    cell.version(cell.quote, "3", b"three")
    cell.embed(cell.person_1, old, b"one")
    cell.version(cell.quote, "2", b"two")
    for seed in range(5):
        records = cell.all()
        random.Random(seed).shuffle(records)
        export = cell.send(tmp_path / str(seed), records)
        assert {v.native_id: ocfl_version(export, v) for v in versions(export)} == {
            "9": "v1",
            "3": "v2",
            "1": "v3",
            "2": "v4",
        }


def test_the_name_of_a_content_file(cell, tmp_path):
    names = ["a.txt", None, "a/b.txt", "../../../../out", ".", "", "が.txt", "50%.txt"]
    # The same file name on a Mac, where は and ゛are two characters.
    names.append("\u304b\u3099.txt")
    for number, name in enumerate(names):
        if name == "":
            continue  # The model refuses it.
        cell.version(cell.quote, str(number), b"%d" % number, filename=name)
    export = cell.send(tmp_path / "bag")
    found = {v.filename: export.content_path(v).name for v in versions(export)}
    assert found == {
        "a.txt": "a.txt",
        **dict.fromkeys(
            [None, "a/b.txt", "../../../../out", ".", "50%.txt"], "content"
        ),
        "が.txt": "が.txt",
        "\u304b\u3099.txt": "content",
    }
    for version in versions(export):
        assert export.read_content(version) == version.native_id.encode()


def test_an_object_that_another_writer_named_differently(cell, tmp_path):
    """The next export keeps what the inventory before it says (section 7.2)."""
    for number in (1, 2):
        cell.version(cell.quote, str(number), b"%d" % number)
    cell.destroy(cell.person_1, cell.version(cell.quote, "3", b"3"))
    first = cell.send(tmp_path / "first")
    change_inventories(
        first.path, cell.quote, lambda value: rename(value, "v2", "content")
    )
    [root] = first.path.glob("data/ocfl/????/????/*")
    (root / "v2/content/見積書.txt").rename(root / "v2/content/content")
    seal(first.path)
    assert validate([first.path]).result == "valid"

    paths = [first.path]
    for number in (4, 5):
        cell.clock += DAY
        cell.version(cell.quote, str(number), b"%d" % number)
        series = Series(paths)
        records = cell.all()[series.next_seq :]
        path = tmp_path / str(number)
        paths.append(cell.send(path, records, previous=series).path)
    [last] = paths[-1].glob("data/ocfl/????/????/*/inventory.json")
    value = json.loads(last.read_bytes())
    files = {
        name: [file for files in block["state"].values() for file in files]
        for name, block in value["versions"].items()
    }
    assert files == {
        "v1": ["見積書.txt"],
        "v2": ["content"],
        "v3": [],
        "v4": ["見積書.txt"],
        "v5": ["見積書.txt"],
    }
    read = Series(paths)
    kept = [version for version in versions(read) if version.native_id != "3"]
    assert [read.read_content(v) for v in kept] == [b"1", b"2", b"4", b"5"]


@pytest.mark.parametrize(
    "edit",
    [
        lambda value: value.pop("versions"),
        lambda value: value.update(versions=[]),
        lambda value: value.update(versions={}),
        lambda value: value.update(versions=None),
        lambda value: value["versions"].update(v4=value["versions"].pop("v2")),
        lambda value: value["versions"].update(v2=[]),
        lambda value: value["versions"]["v1"].pop("created"),
        lambda value: value["versions"]["v1"].pop("message"),
        lambda value: value["versions"]["v1"].pop("state"),
        lambda value: value["versions"]["v1"].update(state={"a": ["b", "c"]}),
        lambda value: value["versions"]["v1"].update(state={"a": ["b"], "c": ["d"]}),
        lambda value: value["versions"]["v1"].update(state={"a": 1}),
        lambda value: value["versions"]["v1"].update(state=[1]),
    ],
)
@pytest.mark.parametrize("check", [True, False])
def test_an_earlier_inventory_that_is_wrong(filled, tmp_path, edit, check):
    first = filled.send(tmp_path / "first")
    [path] = first.path.glob("data/ocfl/????/????/*/inventory.json")
    value = json.loads(path.read_bytes())
    edit(value)
    write(path, json.dumps(value))
    filled.clock += DAY
    filled.version(filled.quote, "3", b"three")
    options = {"previous": Series([first.path]), "check": check}
    message = r"inventory\.json: its versions are not as section 7\.2 gives them$"
    records = filled.all()[-1:]
    is_refused(filled, tmp_path / "bag", ExportError, message, records, **options)


NOT_THE_LAST = "it is not the inventory of the last version that the export has"


@pytest.mark.parametrize(
    "damage",
    ["gone", "gone with its digest file", "old", "old with its digest file", "edit"],
)
def test_a_damaged_earlier_inventory_gives_no_wrong_numbers(cell, tmp_path, damage):
    """The last export that has the object has v2, so the next version is v3. An
    earlier inventory that is used in its place would give v2 again."""
    cell.version(cell.quote, "1", b"one")
    first = cell.send(tmp_path / "first")
    cell.clock += DAY
    cell.version(cell.quote, "2", b"two")
    previous = Series([first.path])
    second = cell.send(tmp_path / "second", cell.after(first), previous=previous)
    old, path = (
        next(export.path.glob("data/ocfl/????/????/*/inventory.json"))
        for export in (first, second)
    )
    sidecar = path.with_name("inventory.json.sha512")
    message = r"second.*inventory\.json: it does not have the digest that inventory"
    if damage.startswith("old"):
        shutil.copy(old, path)
        if damage != "old":
            shutil.copy(old.with_name(sidecar.name), sidecar)
            message = rf"second.*inventory\.json: {NOT_THE_LAST}$"
    elif damage == "edit":
        path.write_bytes(path.read_bytes().replace(b"v1/content", b"v1/Content"))
    else:
        path.unlink()
        message = r"second.*inventory\.json: it is missing$"
        if damage != "gone":
            sidecar.unlink()
    cell.clock += DAY
    cell.version(cell.quote, "3", b"three")
    options = {"previous": Series([first.path, second.path]), "check": False}
    records = cell.all()[-1:]
    is_refused(cell, tmp_path / "bag", ExportError, message, records, **options)


@pytest.mark.parametrize("is_of_the_first_export", [True, False])
def test_an_earlier_inventory_that_is_not_the_last_one(
    cell, tmp_path, is_of_the_first_export
):
    """Each has its own digest file. The export has the version after the head of the
    one, and not the head of the other."""
    cell.version(cell.quote, "1", b"one")
    paths = [cell.send(tmp_path / "first").path]
    cell.clock += DAY
    # An empty version has an inventory of its own (section 7.2).
    cell.destroy(cell.person_1, cell.version(cell.quote, "2", b"two"))
    if is_of_the_first_export:
        series = Series(paths)
        records = cell.all()[series.next_seq :]
        paths.append(cell.send(tmp_path / "second", records, previous=series).path)
    cell.version(cell.quote, "3", b"three")
    series = Series(paths)
    records = cell.all()[series.next_seq :]
    paths.append(cell.send(tmp_path / "last", records, previous=series).path)
    roots = [object_of(path, cell.quote) for path in paths]
    source = roots[0] if is_of_the_first_export else roots[-1] / "v2"
    for name in ("inventory.json", "inventory.json.sha512"):
        shutil.copy(source / name, roots[-1] / name)

    cell.clock += DAY
    cell.version(cell.quote, "4", b"four")
    options = {"previous": Series(paths), "check": False}
    message = rf"last.*inventory\.json: {NOT_THE_LAST}$"
    records = cell.all()[-1:]
    is_refused(cell, tmp_path / "bag", ExportError, message, records, **options)


@pytest.mark.parametrize("check", [True, False])
@pytest.mark.parametrize("has_another_document", [True, False])
def test_an_earlier_inventory_of_another_object(
    cell, tmp_path, has_another_document, check
):
    """It has its own digest file, and its last version has the same number. It is
    that of another Document, or of an export that the cell wrote again with another
    Version (section 6.3)."""
    other = cell.quote
    if has_another_document:
        other = cell.document(cell.source_1, "order")
        cell.version(other, "1", b"order")
    records = cell.all()
    cell.version(cell.quote, "1", b"one")
    first = cell.send(tmp_path / "first")
    wrong = first
    if not has_another_document:
        cell.version(cell.quote, "2", b"two")
        again = [*records, *renumbered(cell.all()[-1:], len(records))]
        wrong = cell.send(tmp_path / "again", again)
    for name in ("inventory.json", "inventory.json.sha512"):
        source, target = (
            object_of(export.path, document) / name
            for export, document in ((wrong, other), (first, cell.quote))
        )
        assert source.read_bytes() != target.read_bytes()
        shutil.copy(source, target)

    cell.clock += DAY
    cell.version(cell.quote, "3", b"three")
    records = renumbered(cell.all()[-1:], Series([first.path]).next_seq)
    options = {"previous": Series([first.path]), "check": check}
    message = rf"first.*inventory\.json: {NOT_THE_LAST}$"
    is_refused(cell, tmp_path / "bag", ExportError, message, records, **options)


@pytest.mark.parametrize("check", [True, False])
def test_an_earlier_digest_file_in_uppercase(cell, tmp_path, check):
    """OCFL allows both cases, and another writer can have chosen this one."""
    cell.version(cell.quote, "1", b"one")
    first = cell.send(tmp_path / "first")
    for sidecar in first.path.glob("data/ocfl/**/inventory.json.sha512"):
        digest, name = sidecar.read_text(encoding="utf-8").split()
        write(sidecar, f"{digest.upper()}  {name}\n")
    seal(first.path)
    assert validate([first.path]).result == "valid"
    cell.clock += DAY
    cell.version(cell.quote, "2", b"two")
    previous = Series([first.path])
    second = cell.send(
        tmp_path / "second", cell.all()[-1:], previous=previous, check=check
    )
    assert validate([first.path, second.path]).result == "valid"


def test_an_earlier_inventory_without_its_digest_file(cell, tmp_path):
    cell.version(cell.quote, "1", b"one")
    first = cell.send(tmp_path / "first")
    [sidecar] = first.path.glob("data/ocfl/????/????/*/inventory.json.sha512")
    sidecar.unlink()
    cell.clock += DAY
    cell.version(cell.quote, "2", b"two")
    options = {"previous": Series([first.path]), "check": False}
    message = r"inventory\.json: it does not have the digest"
    records = cell.all()[-1:]
    is_refused(cell, tmp_path / "bag", ExportError, message, records, **options)


def test_an_earlier_inventory_that_cannot_be_read(filled, tmp_path):
    first = filled.send(tmp_path / "first")
    [path] = first.path.glob("data/ocfl/????/????/*/inventory.json")
    filled.clock += DAY
    filled.version(filled.quote, "3", b"three")
    records, bag = filled.all()[-1:], tmp_path / "bag"
    for data, error in ((b"[", ExportError), (b"[" * 10_000, LimitReached)):
        path.write_bytes(data)
        options = {"previous": Series([first.path]), "check": False}
        is_refused(filled, bag, error, r"inventory\.json: ", records, **options)
    # Without content, and for another Document, nothing needs it.
    other = filled.document(filled.source_1, "other")
    filled.version(other, "1", b"one")
    filled.send(tmp_path / "other", renumbered(filled.all()[-2:], 8), **options)


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda lines: lines[0].update(hash=DIGEST), "do not give the tree.root"),
        (lambda lines: lines.pop(0), "do not give the tree.root"),
        (lambda lines: lines.append(lines[0]), "do not give the tree.root"),
        # One that covers a record that the export holds.
        (lambda lines: lines[0].update(start=2), "do not give the tree.root"),
        (lambda lines: lines[0].update(start=100), "do not give the tree.root"),
        (
            lambda lines: lines[0].update(start=0, count=2**52),
            "do not give the tree.root",
        ),
        (lambda lines: lines[0].update(count=2**53), "tree.jsonl:1: .* outside"),
        (lambda lines: lines[0].update(count=3), "tree.jsonl:1: .*count"),
        (lambda lines: lines[0].pop("count"), "tree.jsonl:1: .*count"),
        (lambda lines: lines[0].update(a=1), "tree.jsonl:1: .*Extra inputs"),
    ],
)
def test_a_tree_of_previous_that_is_wrong(cell, tmp_path, edit, message):
    """The next export cannot have the right root, so none is written."""
    for number in range(3):
        cell.document(cell.source_1, str(number), RESTRICTED)
    first = cell.send(tmp_path / "first", content=None, filter=PUBLIC)
    assert tree_lines(first) == [(3, 1), (4, 2)]
    path = first.path / "data/tree.jsonl"
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    edit(lines)
    write(path, "".join(f"{json.dumps(line)}\n" for line in lines))
    options = {"content": None, "filter": PUBLIC, "previous": Series([first.path])}
    for check in (True, False):
        options["check"] = check
        is_refused(cell, tmp_path / "bag", ExportError, message, [], **options)


def test_a_size_of_previous_that_is_wrong(cell, tmp_path):
    """Its root is that of the records it has, and its size counts one more."""
    first = cell.send(tmp_path / "first", content=None, filter=PUBLIC)
    path = first.path / "data/manifest.json"
    manifest = json.loads(path.read_bytes())
    manifest["tree"]["size"] += 1
    write(path, json.dumps(manifest))
    options = {"content": None, "filter": PUBLIC, "previous": Series([first.path])}
    cell.clock += DAY
    record = cell.document(cell.source_1, "new")
    records = renumbered([record_from_dict(record)], manifest["tree"]["size"])
    for check in (True, False):
        options["check"] = check
        message = "do not give the tree.root"
        is_refused(cell, tmp_path / "bag", ExportError, message, records, **options)


def test_the_tree_of_an_export_after_previous(cell, tmp_path):
    """Its size and root are those of a full export, whatever is left out."""
    for count in range(1, 12):
        paths = []
        for number in range(3):
            for place in range(count):
                labels = RESTRICTED if (place + number) % 3 else None
                cell.document(cell.source_1, f"{count} {number} {place}", labels)
            previous = Series(paths) if paths else None
            start = previous.next_seq if previous else 0
            path = tmp_path / f"{count}-{number}"
            options = {"content": None, "previous": previous, "filter": PUBLIC}
            export = cell.send(path, cell.all()[start:], **options)
            paths.append(path)
            leaves = [leaf_hash(record) for record in cell.records.values()]
            tree = export.manifest.tree
            assert (tree.base, tree.size) == (start, len(leaves))
            assert tree.root == tree_root(leaves)
            held = {record.seq for record in export.records()}
            assert tree_lines(export) == tree_nodes(start, len(leaves), held)
            cell.clock += DAY
        assert validate(paths).result == "valid"


def test_memory_of_an_export_without_content(cell, tmp_path):
    for number in range(300):
        cell.version(cell.document(cell.source_1, str(number)), "1", b"one")
    grown = []

    def records():
        for number, record in enumerate(cell.records.values()):
            if number == 10:
                before = tracemalloc.get_traced_memory()[0]
            yield record_from_dict(record)
        grown.append(tracemalloc.get_traced_memory()[0] - before)

    for content in (None, lambda version: b"one"):
        tracemalloc.start()
        cell.send(tmp_path / str(len(grown)), records(), content=content, check=False)
        tracemalloc.stop()
    # The tree needs the hash of each record. Only content needs the Versions
    # themselves.
    assert grown[0] < len(cell.records) * 350
    assert grown[1] - grown[0] > 300 * 1_000


def test_a_tombstone_of_an_earlier_version(tmp_path):
    s = scene(tmp_path / "old")
    first = write_again(Export(s.cell.export().path), tmp_path / "first")
    s.cell.clock += DAY
    s.cell.destroy(s.sato, s.quote_1)
    [quote] = [d for d in first.records(Document) if d.id == s.quote_1["document_id"]]
    s.cell.version(quote.to_dict(), "another", b"more")
    series = Series([first.path])
    held = {record.id for record in series.records()}
    records = map(record_from_dict, s.cell.records.values())
    second = write_export(
        tmp_path / "second",
        [record for record in records if record.id not in held],
        cell_id=s.cell.id,
        created_at=timestamp(s.cell.clock),
        content=lambda version: s.cell.content[version.content.digest],
        previous=series,
    )
    assert len(list(second.records(Tombstone))) == 1
    # The inventory keeps the version that the first export filled.
    [inventory] = second.path.glob(f"data/ocfl/*/*/{quote.id}/inventory.json")
    states = [
        v["state"] for v in json.loads(inventory.read_bytes())["versions"].values()
    ]
    assert len(states) > 1 and all(states)
    assert sha512(b"more") in states[-1] and DIGEST not in states[0]


# Exports with a filter

RESTRICTED = {"confidentiality": "restricted"}
PUBLIC = RecordFilter(
    "restricted records",
    lambda record, labels: labels.confidentiality != "restricted",
)


def write_filtered(last, path: Path, previous, rng, series: Series) -> Export:
    """Write a filtered export of the test cell again, from what the cell had.

    series is the one that ends with the export.
    """
    records = last.cell_records[last.manifest["tree"]["base"] :]
    records = [record_from_dict(record) for record in records]
    rng.shuffle(records)
    has_content = last.manifest["scope"]["content"] == "included"
    return write_export(
        path,
        iter(records),
        cell_id=last.manifest["cell_id"],
        created_at=last.manifest["created_at"],
        content=series.read_content if has_content else None,
        previous=previous,
        filter=PUBLIC,
        export_id=last.id,
    )


def ids(export: Export, kind=None) -> set[str]:
    return {
        record.id for record in (export.records(kind) if kind else export.records())
    }


def since(cell: Cell, export: Export) -> list:
    """Return what the cell wrote after an export, also what a filter leaves out."""
    return cell.all()[export.manifest.tree.size :]


def tree_lines(export: Export) -> list[tuple[int, int]]:
    """Return the start and the count of each line of tree.jsonl."""
    lines = (export.path / "data/tree.jsonl").read_text().splitlines()
    return [(line["start"], line["count"]) for line in map(json.loads, lines)]


def test_a_filter_leaves_records_out(cell, tmp_path):
    secret = cell.document(cell.source_1, "secret", RESTRICTED)
    under_secret = cell.version(secret, "1", b"one")
    kept = cell.version(cell.quote, "1", b"one")
    left_out = cell.version(cell.quote, "2", b"two", labels=RESTRICTED)
    events = [
        cell.event(cell.person_1, kept),
        cell.event(cell.person_1, kept, RESTRICTED),
        cell.event(cell.person_1, secret),
    ]
    asked = []

    def keeps(record, labels):
        asked.append(record.id)
        assert labels == record.labels
        return PUBLIC.keeps(record, labels)

    export = cell.send(
        tmp_path / "bag", content=None, filter=RecordFilter("the restricted", keeps)
    )
    assert sorted(asked) == sorted(cell.records)
    gone = {secret["id"], under_secret["id"], left_out["id"], events[1]["id"]}
    assert ids(export) == set(cell.records) - gone
    # An Event that is held can name a record that was left out.
    assert events[2]["id"] in ids(export)
    assert tree_lines(export) == [(3, 1), (4, 1), (6, 1), (8, 1)]
    manifest = export.manifest
    assert manifest.scope.filter.description == "the restricted"
    assert (manifest.tree.base, manifest.tree.size) == (0, 10)
    assert manifest.tree.root == tree_root(list(map(leaf_hash, cell.records.values())))
    info = (export.path / "bag-info.txt").read_text()
    assert "Mekoria-Export-Scope: full, metadata-only, filtered\n" in info
    whole = cell.export()
    report = validate([export.path, whole.path])
    assert report.result == "valid"
    assert {note.name for note in report.notes} >= {"reference-omitted"}
    bagit.Bag(str(export.path)).validate()


def test_a_filter_is_asked_with_the_effective_labels(cell, tmp_path):
    raised = cell.version(cell.quote, "1", b"one", labels={"x-a": 1})
    lowered = cell.version(cell.quote, "2", b"two", labels=RESTRICTED | {"x-a": 1})
    twice = cell.version(cell.quote, "3", b"three")
    to_raised = cell.relabel(cell.person_1, raised, RESTRICTED, ["x-a"])
    cell.destroy(cell.person_1, lowered)
    to_lowered = cell.relabel(cell.person_1, lowered, remove=["confidentiality"])
    cell.relabel(cell.person_1, twice, RESTRICTED | {"x-b": 2})
    last = cell.relabel(cell.person_1, twice, {"confidentiality": "internal"})
    # An Event is relabeled too. Both are held, because twice is.
    of_event = cell.relabel(cell.person_1, last, RESTRICTED)
    hidden = cell.event(cell.person_1, twice)
    to_hidden = cell.relabel(cell.person_1, hidden, RESTRICTED)
    asked = {}

    def keeps(record, labels):
        asked[record.id] = labels.to_dict()
        return PUBLIC.keeps(record, labels)

    for seed in range(5):
        records = cell.all()
        random.Random(seed).shuffle(records)
        options = {"content": None, "filter": RecordFilter("the restricted", keeps)}
        # The records can be read once only.
        export = cell.send(tmp_path / str(seed), iter(records), **options)
        assert asked[raised["id"]] == RESTRICTED
        assert asked[lowered["id"]] == {"x-a": 1}
        assert asked[twice["id"]] == {"confidentiality": "internal", "x-b": 2}
        assert asked[last["id"]] == RESTRICTED
        assert asked[hidden["id"]] == RESTRICTED
        # The filter keeps the Events that hide the two, which would name them.
        gone = {one["id"] for one in (raised, hidden, to_raised, to_hidden)}
        assert ids(export) == set(cell.records) - gone
        assert {event["id"] for event in (to_lowered, last, of_event)} <= ids(export)
        assert tree_lines(export) == [(3, 1), (6, 1), (12, 2)]
        series = Series([export.path])
        for record in series.records():
            assert series.labels(record).to_dict() == asked[record.id]
    # A later export also has the hashes of what the one before covers.
    cell.clock += DAY
    late = cell.version(cell.quote, "4", b"four")
    cell.relabel(cell.person_1, late, RESTRICTED)
    # The target of this one is not among the records of the later export.
    cell.relabel(cell.person_1, raised, {"x-a": 2})
    shown = cell.event(cell.person_1, twice)
    options["previous"] = series
    second = cell.send(tmp_path / "later", since(cell, export), **options)
    assert asked[late["id"]] == RESTRICTED
    assert ids(second) == {shown["id"]}
    assert tree_lines(second) == [(0, 8), (8, 4), (12, 2), (14, 2), (16, 1)]
    paths = [export.path, second.path, cell.export().path]
    assert validate(paths).result == "valid"


def test_a_filter_keeps_what_targets_a_record_of_the_series(cell, tmp_path):
    version = cell.version(cell.quote, "1", b"one")
    secret = cell.version(cell.quote, "2", b"two", labels=RESTRICTED)
    first = cell.send(tmp_path / "0", content=None, filter=PUBLIC)
    cell.clock += DAY
    raised = cell.relabel(cell.person_1, version, RESTRICTED, labels=RESTRICTED)
    # An Event that targets the Event above, which is held only for its target.
    again = cell.relabel(cell.person_1, raised, {"x-a": 1}, labels=RESTRICTED)
    destroyed = cell.destroy(cell.person_1, version, labels=RESTRICTED)
    of_secret = [
        cell.relabel(cell.person_1, secret, {"x-a": 1}, labels=RESTRICTED),
        cell.destroy(cell.person_1, secret, labels=RESTRICTED),
        cell.event(cell.person_1, version, RESTRICTED),
    ]
    needed = {raised["id"], again["id"], destroyed["id"]}
    for number, seed in enumerate(range(5), 1):
        series = Series([first.path])
        records = since(cell, first)
        assert len(records) == 6
        random.Random(seed).shuffle(records)
        path = tmp_path / str(number)
        export = cell.send(path, records, content=None, previous=series, filter=PUBLIC)
        assert ids(export) == needed
        tree = export.manifest.tree
        assert tree.size - tree.base - len(needed) == len(of_secret)
        read = Series([first.path, path])
        [held] = read.records(Version)
        assert read.labels(held).confidentiality == "restricted"
        assert read.content_state(held) == "intentionally destroyed"
    assert validate([first.path, path, cell.export().path]).result == "valid"


def test_a_filter_keeps_an_embedded_event_exactly_with_its_target(cell, tmp_path):
    """What the filter answers for the Event has no effect."""
    kinds = {"kind": "fingerprint"}
    public = cell.version(cell.quote, "1", b"one", **kinds)
    secret = cell.version(cell.quote, "2", b"two", labels=RESTRICTED, **kinds)
    later = [
        cell.version(cell.quote, "3", b"three", **kinds),
        cell.version(cell.quote, "4", b"four", labels=RESTRICTED, **kinds),
    ]
    needed = cell.embed(cell.person_1, public, b"one", labels=RESTRICTED)
    left_out = cell.embed(cell.person_1, secret, b"two")
    for seed in range(5):
        records = cell.all()
        random.Random(seed).shuffle(records)
        options = {"content": None, "filter": PUBLIC}
        first = cell.send(tmp_path / str(seed), records, **options)
        assert needed["id"] in ids(first)
        assert not {left_out["id"], secret["id"], later[1]["id"]} & ids(first)
    cell.clock += DAY
    held = cell.embed(cell.person_1, later[0], b"three", labels=RESTRICTED)
    cell.embed(cell.person_1, later[1], b"four")
    options["previous"] = Series([first.path])
    second = cell.send(tmp_path / "later", since(cell, first), **options)
    assert ids(second) == {held["id"]}
    paths = [first.path, second.path]
    read = Series(paths)
    for version in read.records(Version):
        assert read.pointer(version).kind == "embedded"
        assert read.content_state(version) == "intentionally omitted"
    assert validate([*paths, cell.export().path]).result == "valid"


def test_a_record_is_left_out_with_its_parent(cell, tmp_path):
    source = cell.source("secret")
    cell.records[source["id"]]["labels"] = RESTRICTED
    document = cell.document(source, "a")
    version = cell.version(document, "1", b"one")
    relabeled = cell.relabel(cell.person_1, version, {"x-a": 1})
    first = cell.send(tmp_path / "0", content=None, filter=PUBLIC)
    gone = {one["id"] for one in (source, document, version, relabeled)}
    assert ids(first) == set(cell.records) - gone
    # A later Version of a Document that was left out stays out, and what targets it.
    cell.clock += DAY
    later = cell.version(document, "2", b"two")
    cell.destroy(cell.person_1, later, labels=RESTRICTED)
    series = Series([first.path])
    second = cell.send(
        tmp_path / "1", since(cell, first), content=None, previous=series, filter=PUBLIC
    )
    assert ids(second) == set()
    assert tree_lines(second) == [(0, 4), (4, 2), (6, 1), (7, 1), (8, 1)]
    assert validate([first.path, second.path]).result == "valid"


def test_a_tombstone_is_left_out_with_its_target(cell, tmp_path):
    """The id of a Version is made from the path of its file, so a reader could test a
    guess at the path."""
    shown, secret, early = (
        cell.version(cell.quote, name, name.encode(), labels=labels)
        for name, labels in (("1", None), ("2", RESTRICTED), ("3", RESTRICTED))
    )
    # The Person who destroyed a content can be left out, and the Tombstone is held.
    person = {
        "display_name": "secret",
        "identifiers": [{"scheme": "email", "value": "secret@example.com"}],
        "source_id": cell.quote["source_id"],
    }
    id = cell.uuid5(person["source_id"], "person:email:secret@example.com")
    hidden = cell.write("person", id, labels=RESTRICTED, **person)
    graves = [cell.destroy(hidden, one) for one in (shown, secret)]
    first = cell.send(tmp_path / "0", content=None, filter=PUBLIC)
    gone = {one["id"] for one in (secret, early, hidden, graves[1])}
    assert ids(first) == set(cell.records) - gone
    # The second one is held although the filter leaves it out: its target is there.
    cell.clock += DAY
    cell.destroy(cell.person_1, early)
    held = cell.destroy(
        cell.person_1, shown, method="content_purged", labels=RESTRICTED
    )
    second = cell.send(
        tmp_path / "1",
        since(cell, first),
        content=None,
        previous=Series([first.path]),
        filter=PUBLIC,
    )
    assert ids(second) == {held["id"]}
    paths = [first.path, second.path, cell.export().path]
    assert validate(paths).result == "valid"


def test_an_edge_is_held_only_with_every_record_that_it_names(cell, tmp_path):
    """So is a Decision. The id of a hidden file is made from its path."""
    ends = [cell.version(cell.quote, name, name.encode()) for name in ("1", "2")]
    secret = cell.version(cell.quote, "3", b"3", labels=RESTRICTED)
    shown = cell.person_1
    boss = cell.person(cell.source_1, "boss@example.com")
    cell.records[boss["id"]]["labels"] = RESTRICTED
    approval = cell.event(shown, ends[0])
    to_boss = cell.event(shown, ends[0], action="sent_external", to=[boss])

    def edge(subject, target, person, *evidence) -> dict:
        return cell.write(
            "edge",
            cell.uuid7(),
            relation="derived_from",
            subject_id=subject["id"],
            object_id=target["id"],
            evidence=[
                {"description": "a"},
                *({"record_id": e["id"]} for e in evidence),
            ],
            decided_by={"kind": "person", "person_id": person["id"]},
        )

    decision = cell.decision

    def inferred(subject, *evidence) -> dict:
        one = decision(subject, shown)
        items = [{"record_id": e["id"]} for e in evidence]
        reason = {"kind": "inferred", "text": "a", "confidence": "low"}
        one["reason"] = reason | {"evidence": items}
        return one

    held = [
        *(edge(*ends, shown), edge(*ends, shown, approval, ends[1])),
        *(decision(approval, shown), inferred(ends[0], ends[1])),
    ]
    held.append(inferred(ends[0], held[0]))
    gone = [
        *(edge(ends[0], secret, shown), edge(secret, ends[0], shown)),
        *(edge(*ends, boss), edge(*ends, shown, approval, secret)),
        *(edge(*ends, shown, to_boss), edge(*ends, shown)),
        *(decision(secret, shown), decision(ends[0], boss), decision(to_boss, shown)),
        *(inferred(ends[0], ends[1], secret), decision(ends[0], shown)),
    ]
    # The filter still decides on those that name nothing hidden.
    gone[5]["labels"] = gone[10]["labels"] = RESTRICTED
    # What names one of them goes with it, one step after the other.
    gone.append(inferred(ends[0], approval, gone[0]))
    gone.append(cell.relabel(shown, gone[0], {"withdrawn": True}))
    gone.append(decision(gone[-1], shown))
    held.append(cell.relabel(shown, held[0], {"withdrawn": True}, labels=RESTRICTED))
    held.append(decision(held[-1], shown))
    without = {one["id"] for one in [secret, boss, to_boss, *gone]}
    for seed in range(5):
        records = cell.all()
        random.Random(seed).shuffle(records)
        path = tmp_path / str(seed)
        first = cell.send(path, records, content=None, filter=PUBLIC)
        assert {one["id"] for one in held} <= ids(first)
        assert ids(first) == set(cell.records) - without

    # A later export does not name them either, whatever its filter answers.
    cell.clock += DAY
    everything = RecordFilter(PUBLIC.description, lambda record, labels: True)
    edge(ends[1], secret, shown)
    cell.relabel(shown, gone[1], {"withdrawn": True})
    inferred(ends[0], gone[0])
    late = [edge(*ends, shown, held[1]), cell.relabel(shown, held[1], {"x-a": 1})]
    late.append(inferred(ends[1], late[0]))
    second = cell.send(
        tmp_path / "later",
        since(cell, first),
        content=None,
        previous=Series([first.path]),
        filter=everything,
    )
    assert ids(second) == {one["id"] for one in late}
    paths = [first.path, second.path, cell.export().path]
    assert validate(paths).result == "valid"


def test_no_reader_can_test_the_address_of_a_recipient_who_is_left_out(cell, tmp_path):
    version = cell.version(cell.quote, "1", b"one")
    shown = cell.person(cell.source_1, "shown@example.com")
    secret = cell.person(cell.source_1, "secret@example.com")
    cell.records[secret["id"]]["labels"] = RESTRICTED

    def sent(*people, actor=cell.person_1) -> dict:
        return cell.event(actor, version, action="sent_external", to=people)

    held = [sent(shown), sent(), sent(shown, cell.person_1)]
    # The rule is not about the actor.
    held.append(sent(shown, actor=secret))
    gone = [sent(secret), sent(shown, secret), sent(secret, shown)]
    # The filter still decides on the Events whose recipients are all there.
    gone.append(sent(shown))
    cell.records[gone[-1]["id"]]["labels"] = RESTRICTED
    # What targets one of them goes with it.
    held.append(cell.relabel(cell.person_1, held[0], {"x-a": 1}, labels=RESTRICTED))
    gone.append(cell.relabel(cell.person_1, gone[0], {"x-a": 1}, labels=RESTRICTED))
    # These are held for their target, whatever else they say.
    for labels in (None, RESTRICTED):
        held.append(cell.relabel(cell.person_1, version, {"x-a": 1}, labels=labels))
        cell.records[held[-1]["id"]]["recipients"] = [secret["id"]]
    # Without their target, these are left out, also if they name nobody hidden.
    for people in ([shown], [shown, secret]):
        gone.append(cell.relabel(cell.person_1, gone[0], {"x-a": 1}))
        cell.records[gone[-1]["id"]]["recipients"] = [one["id"] for one in people]
    for seed in range(5):
        records = cell.all()
        random.Random(seed).shuffle(records)
        path = tmp_path / str(seed)
        first = cell.send(path, records, content=None, filter=PUBLIC)
        without = {one["id"] for one in [secret, *gone]}
        assert ids(first) == set(cell.records) - without

    # A later export does not name them either, whatever its filter answers.
    cell.clock += DAY
    everything = RecordFilter(PUBLIC.description, lambda record, labels: True)
    later = [sent(shown), sent(secret), sent(shown, secret)]
    new = cell.person(cell.source_1, "new@example.com")
    later.append(sent(new, shown))
    second = cell.send(
        tmp_path / "later",
        since(cell, first),
        content=None,
        previous=Series([first.path]),
        filter=everything,
    )
    assert ids(second) == {later[0]["id"], new["id"], later[3]["id"]}
    assert validate([first.path, second.path]).result == "valid"


def test_a_filter_without_persons_leaves_out_every_event_with_recipients(
    cell, tmp_path
):
    version = cell.version(cell.quote, "1", b"one")
    sent = cell.event(
        cell.person_1, version, action="sent_external", to=[cell.person_1]
    )
    approved = cell.event(cell.person_1, version)
    nobody = RecordFilter("the people", lambda one, _: not isinstance(one, Person))
    export = cell.send(tmp_path / "bag", content=None, filter=nobody)
    assert ids(export, Event) == {approved["id"]}
    assert sent["id"] not in ids(export)
    assert validate([export.path]).result == "valid"


def test_arguments_that_make_no_filtered_export(filled, tmp_path):
    path = tmp_path / "bag"
    first = filled.send(tmp_path / "first")
    filtered = filled.send(tmp_path / "filtered", content=None, filter=PUBLIC)
    for options, error, message in (
        ({"filter": PUBLIC.keeps, "content": None}, TypeError, "not a RecordFilter"),
        (
            {"filter": RecordFilter("", PUBLIC.keeps), "content": None},
            ValueError,
            "description",
        ),
        (
            {"filter": RecordFilter(None, PUBLIC.keeps), "content": None},
            ValueError,
            "valid string",
        ),
        (
            {"filter": RecordFilter(None, PUBLIC.keeps), "content": None}
            | {"previous": Series([first.path])},
            ValueError,
            "valid string",
        ),
        *(
            (
                {"filter": RecordFilter("a", lambda *_, a=answer: a), "content": None},
                TypeError,
                f"^source .*: the filter gave a {name}, not True or False",
            )
            for answer, name in (
                (None, "NoneType"),
                (0, "int"),
                (1, "int"),
                ("", "str"),
            )
        ),
        (
            {"filter": PUBLIC, "content": None, "previous": Series([first.path])},
            ValueError,
            "one of it and the export before has a filter",
        ),
        (
            {"content": None, "previous": Series([filtered.path])},
            ValueError,
            "one of it and the export before has a filter",
        ),
    ):
        is_refused(filled, path, error, message, **options)
    # The positions are checked with the records that are left out.
    records = without(filled.all(), Event, 0)
    message = "^no record has the seq 5, and one has a later seq$"
    is_refused(filled, path, ValueError, message, records, content=None, filter=PUBLIC)


def test_records_that_make_no_filtered_export(filled, tmp_path):
    secret = record_from_dict(filled.document(filled.source_1, "secret", RESTRICTED))
    records = filled.all()
    for given, error, message in (
        ([*records, secret], ValueError, "^document .*: another record has the seq 8"),
        (
            renumbered([*records, secret]),
            ValueError,
            "^document .*: another record has its id",
        ),
        (
            renumbered([*records, records[0]]),
            ValueError,
            "^source .*: another record has its id",
        ),
        (changed(records, Document, 1, cell_id=UUID_V7), ValueError, "its cell_id"),
        (changed(records, Document, 1, native_id=""), ValueError, "native_id"),
        ([*records, secret.to_dict()], TypeError, "a dict is not a record"),
        # The third record, a Document, comes before the first, its Source.
        (
            renumbered([records[2], *records[:2], *records[3:]]),
            ValueError,
            f"^document .*: it names {records[0].id}, which does not come before it$",
        ),
    ):
        for check in (True, False):
            options = {"content": None, "filter": PUBLIC, "check": check}
            is_refused(filled, tmp_path / "bag", error, message, given, **options)
    first = filled.send(tmp_path / "first", content=None, filter=PUBLIC)
    message = "^document .*: its seq is 8, and the next one .* of previous is 9$"
    options = {"content": None, "filter": PUBLIC, "previous": Series([first.path])}
    is_refused(filled, tmp_path / "bag", ValueError, message, [secret], **options)
    # A record that is left out, with the id of one in an earlier export.
    filled.clock += DAY
    again = filled.person_1 | {
        "recorded_at": timestamp(filled.clock),
        "seq": 9,
        "labels": RESTRICTED,
    }
    message = "^person .*: another record has its id"
    for check in (True, False):
        given = [record_from_dict(again)]
        options["check"] = check
        is_refused(filled, tmp_path / "bag", ValueError, message, given, **options)


def test_a_filtered_export_with_content(cell, tmp_path):
    """It has the content of the Versions that it holds, and of no other one."""
    reference = {"kind": "fingerprint"}
    cell.version(cell.quote, "1", b"one", labels=RESTRICTED)
    two = cell.version(cell.quote, "2", b"two")
    three = cell.version(cell.quote, "3", b"three")
    four = cell.version(cell.quote, "4", b"four", **reference)
    five = cell.version(cell.quote, "5", b"five", labels=RESTRICTED, **reference)
    secret = cell.document(cell.source_1, "secret", RESTRICTED)
    cell.version(secret, "1", b"under secret")
    cell.relabel(cell.person_1, three, RESTRICTED)
    cell.embed(cell.person_1, four, b"four", labels=RESTRICTED)
    cell.embed(cell.person_1, five, b"five")
    cell.destroy(cell.person_1, cell.version(cell.quote, "6", b"six"))
    asked = []

    def content(version):
        asked.append(version.native_id)
        return cell.content[version.content.digest]

    options = {"content": content, "filter": PUBLIC}
    for seed in range(3):
        records = cell.all()
        random.Random(seed).shuffle(records)
        first = cell.send(tmp_path / str(seed), records, **options)
        assert asked == ["2", "4"]
        asked.clear()
    assert first.manifest.scope.content == "included"
    assert "Scope: full, filtered\n" in (first.path / "bag-info.txt").read_text()
    # The numbers have no gap that would tell of the Versions that are left out.
    [root] = first.path.glob("data/ocfl/????/????/*")
    inventory = json.loads((root / "inventory.json").read_bytes())
    found = {v.native_id: v.id for v in versions(first)}
    assert list(found) == ["2", "4", "6"]
    assert {
        name: (block["message"], len(block["state"]))
        for name, block in inventory["versions"].items()
    } == {"v1": (found["2"], 1), "v2": (found["4"], 1), "v3": (found["6"], 0)}
    files = first.path.glob("data/ocfl/**/content/*")
    assert {path.read_bytes() for path in files} == {b"two", b"four"}

    # The next export goes on with the numbers of what the series holds.
    cell.clock += DAY
    cell.version(cell.quote, "7", b"seven", labels=RESTRICTED)
    cell.destroy(cell.person_1, two, labels=RESTRICTED)
    cell.version(cell.quote, "8", b"eight")
    options["previous"] = Series([first.path])
    second = cell.send(tmp_path / "later", since(cell, first), **options)
    assert asked == ["8"]
    read = Series([first.path, second.path])
    states = {v.native_id: read.content_state(v).value for v in versions(read)}
    assert states == {
        "2": "intentionally destroyed",
        "4": "verified",
        "6": "intentionally destroyed",
        "8": "verified",
    }
    [eight] = versions(second)
    assert ocfl_version(read, eight) == "v4"
    for paths in ([first.path], [first.path, second.path]):
        assert validate([*paths, cell.export().path]).result == "valid"
        assert validate(paths).result == "valid"


class EmptyFilter(RecordFilter):
    """A filter that is false as a list with nothing in it is."""

    def __len__(self) -> int:
        return 0


def test_a_filter_that_is_false_is_still_a_filter(cell, tmp_path):
    secret = cell.document(cell.source_1, "secret", RESTRICTED)
    cell.version(cell.quote, "1", b"one", labels=RESTRICTED)
    cell.version(cell.quote, "2", b"two")
    cell.event(cell.person_1, secret, RESTRICTED)
    public = EmptyFilter("restricted records", PUBLIC.keeps)
    assert not public
    first = cell.send(tmp_path / "0", content=None, filter=public)
    assert first.manifest.scope.filter is not None
    assert secret["id"] not in ids(first)
    assert tree_lines(first) == [(3, 1), (4, 1), (6, 1)]
    cell.clock += DAY
    cell.event(cell.person_1, secret, RESTRICTED)
    series = Series([first.path])
    options = {"content": None, "filter": public, "previous": series}
    second = cell.send(tmp_path / "1", since(cell, first), **options)
    assert tree_lines(second) == [(0, 4), (4, 2), (6, 1), (7, 1)]


def test_a_filter_keeps_what_targets_any_record_of_an_earlier_export(cell, tmp_path):
    version = cell.version(cell.quote, "1", b"one")
    targets = [
        cell.source_1,
        cell.person_1,
        cell.event(cell.person_1, version),
        cell.edge(version, cell.version(cell.quote, "2", b"two")),
        cell.decision(version, cell.person_1),
        cell.relabel(cell.person_1, version, {"x-a": 1}),
    ]
    left_out = cell.event(cell.person_1, version, RESTRICTED)
    first = cell.send(tmp_path / "0", content=None, filter=PUBLIC)
    assert ids(first) == set(cell.records) - {left_out["id"]}
    cell.clock += DAY
    for target in targets:
        cell.relabel(cell.person_1, target, {"x-b": 2}, labels=RESTRICTED)
    cell.relabel(cell.person_1, left_out, {"x-b": 2}, labels=RESTRICTED)
    series = Series([first.path])
    options = {"content": None, "filter": PUBLIC, "previous": series}
    second = cell.send(tmp_path / "1", since(cell, first), **options)
    assert {event.target_id for event in second.records(Event)} == {
        target["id"] for target in targets
    }
    assert tree_lines(second) == [(0, 8), (8, 2), (16, 1)]
    paths = [first.path, second.path, cell.export().path]
    assert validate(paths).result == "valid"
