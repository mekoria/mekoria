"""The series reader, against the test cell and the validator."""

import json
import random
import shutil
from pathlib import Path

import pytest
from bag_writer import json_file, json_line, sha512, write
from golden_bag import GOLDEN_BAG
from honest_cell import DAY, HonestCell
from spec_support import UUID_V7
from test_export import NOTES
from test_validate import history, is_public
from test_validate_faults import FAULTS, change_inventories, rename, scene, series

from mekoria.export import (
    ContentState,
    ContentUnavailable,
    Export,
    ExportError,
    LimitReached,
    Limits,
    Series,
    UnsupportedVersion,
    series_in,
)
from mekoria.models import (
    Decision,
    Document,
    Edge,
    Event,
    Person,
    Tombstone,
    Version,
)
from mekoria.validate import validate


def labels_of(records: list[dict]) -> dict[str, dict]:
    """Return the effective labels of records that are in the order of seq."""
    found = {record["id"]: dict(record["labels"]) for record in records}
    for record in records:
        if record.get("action") == "relabeled":
            # A filter can leave out the target and keep the Event.
            labels = found.get(record["target_id"], {})
            for name in record["changes"].get("unset", []):
                labels.pop(name, None)
            labels.update(record["changes"].get("set", {}))
    return found


def states_of_the_validator(paths: list[Path]) -> dict[str, ContentState]:
    report = validate(paths)
    return {
        finding.where: NOTES[finding.name]
        for finding in [*report.notes, *report.failed]
        if finding.name in NOTES
    }


def states_of(read: Series) -> dict[str, ContentState]:
    states = {v.id: read.content_state(v) for v in read.records(Version)}
    return {id: s for id, s in states.items() if s is not ContentState.VERIFIED}


def change(path: Path, edit) -> None:
    """Change the JSON value of a file, or the list of those of a JSON Lines file."""
    data = path.read_text(encoding="utf-8")
    if path.suffix == ".json":
        value = json.loads(data)
        edit(value)
        write(path, json_file(value))
    else:
        # str.splitlines would split at other characters too.
        values = [json.loads(line) for line in data.split("\n") if line]
        edit(values)
        write(path, "".join(map(json_line, values)))


def change_manifest(path: Path, section: str | None = None, **fields) -> None:
    def edit(manifest: dict) -> None:
        (manifest[section] if section else manifest).update(fields)

    change(path / "data/manifest.json", edit)


# What follows the rules


@pytest.mark.parametrize("seed", range(40))
def test_every_series_that_follows_the_rules(seed, tmp_path):
    rng = random.Random(seed)
    exports = history(tmp_path, seed)
    states = [
        states_of_the_validator([export.path for export in last.series])
        for last in exports
    ]
    # The order of the lines has no meaning. The validator ran first, because the
    # new order breaks the checksums.
    for path in sorted(tmp_path.rglob("data/records/*.jsonl")):
        lines = path.read_bytes().splitlines(keepends=True)
        path.write_bytes(b"".join(rng.sample(lines, len(lines))))

    for last, expected_states in zip(exports, states, strict=True):
        paths = [export.path for export in last.series]
        records = [record for export in last.series for record in export.records]
        read = Series(rng.sample(paths, len(paths)))

        assert [export.path for export in read.exports] == paths
        # What the cell needs to write the next export.
        assert read.cell_id == last.manifest["cell_id"]
        assert read.next_seq == len(last.cell_records)
        gone = [
            {r["target_id"] for r in export.records if r["type"] == "tombstone"}
            for export in last.series
        ]
        assert read.destroyed() == set().union(*gone)
        assert [export.destroyed() for export in read.exports] == gone
        found = {record.id: record for record in read.records()}
        assert {id: record.to_dict() for id, record in found.items()} == {
            record["id"]: record for record in records
        }
        expected = labels_of(records)
        for id, record in found.items():
            assert read.labels(record).to_dict() == expected[id]
        given = {
            r["target_id"]: r["content"]
            for r in records
            if r.get("action") == "embedded"
        }
        for version in read.records(Version):
            pointer = read.pointer(version).to_dict()
            assert pointer == given.get(version.id, version.content.to_dict())
        assert states_of(read) == expected_states
        for version in read.records(Version):
            if version.id in expected_states:
                with pytest.raises(ContentUnavailable) as error:
                    read.read_content(version)
                assert error.value.state is expected_states[version.id]
            else:
                data = read.read_content(version)
                assert f"sha512:{sha512(data)}" == version.content.digest
                assert read.content_path(version).read_bytes() == data


def test_histories_have_what_the_test_above_needs(tmp_path):
    relabeled = destroyed_later = filtered = content_later = embedded_later = 0
    for seed in range(40):
        for last in history(tmp_path / str(seed), seed):
            place = {r["id"]: n for n, e in enumerate(last.series) for r in e.records}
            for number, export in enumerate(last.series):
                for record in export.records:
                    target = place.get(record.get("target_id"), number)
                    relabeled += target < number and record.get("action") == "relabeled"
                    destroyed_later += target < number and record["type"] == "tombstone"
                    embedded_later += (
                        target < number and record.get("action") == "embedded"
                    )
            filtered += len(last.series) > 1 and "filter" in last.manifest["scope"]
            read = Series(export.path for export in last.series)
            for export in read.exports[1:]:
                for version in export.records(Version):
                    content_later += (
                        read.content_state(version) is ContentState.VERIFIED
                    )
    counts = (relabeled, destroyed_later, filtered, content_later, embedded_later)
    assert min(counts) > 10


def test_one_export_is_a_series():
    read, export = Series([GOLDEN_BAG]), Export(GOLDEN_BAG)
    assert list(read.records()) == list(export.records())
    assert list(read.records(Event)) == list(export.records(Event))
    assert repr(read) == f"Series([{str(GOLDEN_BAG)!r}])"
    assert read.limits == export.limits == read.exports[0].limits == Limits()
    limits = Limits(json_depth=20)
    assert Series([GOLDEN_BAG], limits).limits is limits
    assert Series([GOLDEN_BAG], limits).exports[0].limits is limits
    assert read.cell_id == export.manifest.cell_id
    assert read.next_seq == export.manifest.tree.size
    assert read.destroyed() == export.destroyed()
    assert len(read.destroyed()) == len(list(export.records(Tombstone))) > 0
    for version in read.records(Version):
        assert read.content_state(version) is export.content_state(version)
        assert read.content_path(version) == export.content_path(version)


def test_a_later_export_changes_labels_and_content(tmp_path):
    s = scene(tmp_path)
    s.cell.relabel(s.sato, s.quote_1, {"x-a": 1, "x-b": None})
    first = s.cell.export()
    s.cell.clock += DAY
    s.cell.relabel(s.sato, s.quote_1, {"x-a": [2], "confidentiality": "public"})
    s.cell.relabel(s.sato, s.quote_1, {"x-c": 3}, remove=["x-a"])
    s.cell.destroy(s.sato, s.prices_1)
    paths = [first.path, s.cell.export(first).path]

    both, alone = Series(paths), Series(paths[:1])
    versions = {version.id: version for version in both.records(Version)}
    quote, prices = versions[s.quote_1["id"]], versions[s.prices_1["id"]]
    assert alone.labels(quote).to_dict() == {"x-a": 1, "x-b": None}
    labels = {"confidentiality": "public", "x-b": None, "x-c": 3}
    assert both.labels(quote).to_dict() == labels
    # The record itself stays as it was written.
    assert quote.labels.to_dict() == {}
    assert both.read_content(quote) == b"quote 1"

    assert alone.read_content(prices) == b"prices 1"
    assert both.content_state(prices) is ContentState.DESTROYED
    with pytest.raises(ContentUnavailable, match="is intentionally destroyed") as error:
        both.read_content(prices)
    assert error.value.state is ContentState.DESTROYED
    assert error.value.__context__ is None


def test_changes_to_labels_that_a_record_was_written_with(tmp_path):
    cell = HonestCell(tmp_path)
    source = cell.source()
    person = cell.person(source, "a@example.com")
    written = {"confidentiality": "public", "x-a": 1, "x-b": 2}
    quote = cell.document(source, "quote", written)
    cell.relabel(person, quote, {"confidentiality": "restricted"}, remove=["x-a"])
    read = Series([cell.export().path])
    [document] = read.records(Document)
    assert document.labels.to_dict() == written
    expected = {"confidentiality": "restricted", "x-b": 2}
    assert read.labels(document).to_dict() == expected


def test_a_later_tombstone_does_not_excuse_lost_content(tmp_path):
    s = scene(tmp_path)
    first = s.cell.export()
    s.cell.clock += DAY
    s.cell.destroy(s.sato, s.quote_1)
    s.cell.destroy(s.sato, s.prices_1)
    paths = [first.path, s.cell.export(first).path]
    read = Series(paths)
    files = {v.id: read.content_path(v) for v in read.records(Version)}
    files[s.quote_1["id"]].unlink()
    files[s.prices_1["id"]].write_bytes(b"other")

    read = Series(paths)
    expected = {
        s.quote_1["id"]: ContentState.MISSING,
        s.prices_1["id"]: ContentState.CORRUPT,
    }
    assert states_of(read) == states_of_the_validator(paths) == expected
    for version in read.records(Version):
        with pytest.raises(ContentUnavailable) as error:
            read.read_content(version)
        assert error.value.state is expected[version.id]


def test_records_that_the_series_does_not_hold(tmp_path):
    s = scene(tmp_path)
    paths = series(s)
    first, both = Series(paths[:1]), Series(paths)
    last = max(both.records(Event), key=lambda event: event.recorded_at)
    for record in (last, *Export(paths[1]).records(Version)):
        assert both.labels(record) == record.labels
        with pytest.raises(ValueError, match=f"not hold this {record.type} "):
            first.labels(record)
    for version in both.records(Version):
        changed = version.model_copy(update={"filename": "other.txt"})
        for ask in (
            *(both.labels, both.pointer, both.content_state),
            *(both.content_path, both.read_content),
        ):
            with pytest.raises(ValueError, match="not hold this version"):
                ask(changed)


def test_an_instance_of_a_subclass_is_the_same_record(tmp_path):
    class Mine(Version):
        pass

    read = Series(series(scene(tmp_path)))
    for version in read.records(Version):
        mine = Mine(**version.to_dict())
        for ask in (
            *(read.labels, read.pointer, read.content_state),
            *(read.content_path, read.read_content),
        ):
            assert ask(mine) == ask(version)


# Content that is embedded later


@pytest.mark.parametrize(
    ("kind", "state"),
    [
        ("fingerprint", ContentState.FINGERPRINT),
        ("referenced", ContentState.EXTERNAL),
    ],
)
def test_content_that_a_later_export_embeds(kind, state, tmp_path):
    s = scene(tmp_path)
    s.draft = s.cell.version(s.quote, "draft", b"draft", kind=kind)
    paths = series(s, lambda: s.cell.embed(s.sato, s.draft, b"draft"))
    read = Series(paths)
    first, second = read.exports
    [version] = [v for v in read.records(Version) if v.id == s.draft["id"]]
    [event] = [e for e in read.records(Event) if e.action == "embedded"]

    assert version.content.kind == kind
    assert read.pointer(version) == event.content
    assert read.content_state(version) is ContentState.VERIFIED
    assert read.read_content(version) == b"draft"
    path = read.content_path(version)
    assert path.is_relative_to(second.path) and path.read_bytes() == b"draft"
    # The first export knows nothing of it, and the second one lacks the record.
    assert first.pointer(version) == version.content
    assert first.content_path(version) is None
    assert first.content_state(version) is state
    with pytest.raises(ValueError, match="does not hold this Version"):
        second.pointer(version)
    assert Series(paths[:1]).pointer(version) == version.content

    path.unlink()
    assert Series(paths).content_state(version) is ContentState.MISSING
    path.write_bytes(b"other")
    with pytest.raises(ContentUnavailable, match="is corrupt"):
        Series(paths).read_content(version)


def test_content_that_is_destroyed_after_it_was_embedded_later(tmp_path):
    s = scene(tmp_path)
    s.draft = s.cell.version(s.quote, "draft", b"draft", kind="fingerprint")
    first = s.cell.export()
    s.cell.clock += DAY
    s.cell.embed(s.sato, s.draft, b"draft")
    second = s.cell.export(first)
    s.cell.clock += DAY
    s.cell.destroy(s.sato, s.draft)
    paths = [first.path, second.path, s.cell.export(second).path]

    assert validate(paths).result == "valid"
    for read, state in (
        (Series(paths[:1]), ContentState.FINGERPRINT),
        (Series(paths[:2]), ContentState.VERIFIED),
        (Series(paths), ContentState.DESTROYED),
    ):
        [version] = [v for v in read.records(Version) if v.id == s.draft["id"]]
        assert read.content_state(version) is state


def test_two_pointers_for_one_version(tmp_path):
    """This is an error, which the validator reports. The first pointer counts."""
    s = scene(tmp_path)
    s.draft = s.cell.version(s.quote, "draft", b"draft", kind="fingerprint")
    embedded = s.cell.embed(s.sato, s.draft, b"draft")
    s.cell.embed(s.sato, s.quote_1, b"quote 1")
    s.cell.records["again"] = embedded | {"content": s.cell.store(b"other")}
    s.cell.renumber()
    path = s.cell.export(content=False).path
    # The order of the lines has no meaning.
    change(path / "data/records/event.jsonl", lambda events: events.reverse())
    assert "embed-target" in {one.name for one in validate([path]).failed}
    expected = {
        s.draft["id"]: embedded["content"],
        s.quote_1["id"]: s.quote_1["content"],
    }
    for read in (Export(path), Series([path])):
        versions = {v.id: v for v in read.records(Version)}
        for id, pointer in expected.items():
            assert read.pointer(versions[id]).to_dict() == pointer


def test_two_pointers_for_one_version_in_two_exports(tmp_path):
    s = scene(tmp_path)
    s.draft = s.cell.version(s.quote, "draft", b"draft", kind="fingerprint")
    embedded = s.cell.embed(s.sato, s.draft, b"draft")
    first = s.cell.export(content=False)
    s.cell.clock += DAY
    s.cell.records["again"] = embedded | {"content": s.cell.store(b"other")}
    s.cell.renumber()
    second = s.cell.export(first, content=False)
    paths = [first.path, second.path]
    assert "embed-target" in {one.name for one in validate(paths).failed}
    read = Series(paths)
    assert len([e for e in read.records(Event) if e.action == "embedded"]) == 2
    [version] = [v for v in read.records(Version) if v.id == s.draft["id"]]
    assert read.pointer(version).to_dict() == embedded["content"]


def test_an_embedded_event_whose_target_is_in_an_export_that_is_not_given(tmp_path):
    """One incremental export is read and checked alone."""
    s = scene(tmp_path)
    s.draft = s.cell.version(s.quote, "draft", b"draft", kind="fingerprint")
    _, path = series(s, lambda: s.cell.embed(s.sato, s.draft, b"draft"))
    report = validate([path])
    assert report.failed == []
    assert {"embed-target", "version-pointer"} <= {one.name for one in report.not_made}
    assert s.draft["id"] not in {v.id for v in Export(path).records(Version)}

    [file] = path.glob("data/ocfl/*/*/*/v3/content/*")
    file.write_bytes(b"other")
    report = validate([path])
    assert s.draft["id"] in {
        one.where for one in report.failed if one.name == "content-corrupt"
    }


# A directory with a series


def test_the_series_in_a_directory(tmp_path):
    directory = tmp_path / "new" / "exports"
    with series_in(directory) as found:
        assert found is None
        with pytest.raises(BlockingIOError), series_in(directory):
            pass
    for path, name in zip(series(scene(tmp_path)), ("b", "a"), strict=True):
        path.rename(directory / name)
    (directory / "notes.txt").write_text("not an export")
    for name in (".spool-left", ".mekoria-left", ".other"):
        (directory / name).mkdir()

    with series_in(str(directory), Limits(model_items=1000)) as found:
        assert [export.path.name for export in found.exports] == ["b", "a"]
        assert found.limits == Limits(model_items=1000)
    names = {path.name for path in directory.iterdir()}
    assert names == {"a", "b", "notes.txt", ".lock", ".other"}

    shutil.rmtree(directory / "b")
    with pytest.raises(ValueError, match="no full export was given"):
        with series_in(directory):
            pass
    # An error does not keep the lock.
    shutil.rmtree(directory / "a")
    with pytest.raises(KeyError), series_in(directory):
        raise KeyError
    with series_in(directory) as found:
        assert found is None


def test_what_no_writer_left_in_a_directory(tmp_path):
    """A file or a link with the name of a writer's directory stays as it is."""
    directory, other = tmp_path / "exports", tmp_path / "other"
    other.mkdir()
    (other / "kept.txt").write_text("kept")
    directory.mkdir()
    (directory / ".mekoria-file").write_text("kept")
    links = [directory / ".spool-link", directory / ".mekoria-broken"]
    try:
        links[0].symlink_to(other, target_is_directory=True)
        links[1].symlink_to(tmp_path / "nothing")
    except OSError:
        links = []  # Windows needs a permission to make a link.

    with series_in(directory) as found:
        assert found is None
    assert (directory / ".mekoria-file").read_text() == "kept"
    assert all(link.is_symlink() for link in links)
    assert (other / "kept.txt").read_text() == "kept"


# What does not make a series


def test_exports_that_are_not_one_series(tmp_path):
    cell = scene(tmp_path).cell
    exports = [cell.export()]
    exports.append(cell.export(exports[0]))
    exports += [cell.export(exports[1]), cell.export(exports[1]), cell.export()]
    first, second, third, other, full = (export.path for export in exports)
    copied = shutil.copytree(second, tmp_path / "copy")
    for paths, message in (
        ([], "no export was given"),
        ([second], "no full export was given"),
        ([first, third], "it builds on .*, which is not given"),
        ([first, second, copied], "another export has its export_id"),
        ([first, first], "another export has its export_id"),
        ([first, second, third, other], "build on one export"),
        ([first, full], "are full exports"),
    ):
        for given in (paths, paths[::-1]):
            with pytest.raises(ValueError, match=message) as error:
                Series(given)
            assert not isinstance(error.value, ExportError)
    for path in (first, str(first)):
        with pytest.raises(TypeError, match="not a list of paths"):
            Series(path)
    assert len(Series(path for path in (third, first, second)).exports) == 3


def test_exports_that_build_on_each_other(tmp_path):
    cell = scene(tmp_path).cell
    first = cell.export()
    second = cell.export(first)
    third = cell.export(second)
    change_manifest(second.path, "scope", previous_export_id=third.id)
    with pytest.raises(ValueError, match="build on each other") as error:
        Series([first.path, second.path, third.path])
    assert str(second.path) in str(error.value)
    assert str(third.path) in str(error.value)


@pytest.mark.parametrize(
    ("section", "fields", "message"),
    [
        (None, {"cell_id": UUID_V7}, "its cell_id is not that"),
        (
            "scope",
            {"content": "omitted", "filter": {"description": "some"}},
            "one of it and the export before has a filter",
        ),
        ("scope", {"content": "omitted"}, "its scope.content is not that"),
        ("tree", {"base": 9, "size": 13}, "its tree.base is not the tree.size"),
    ],
)
def test_an_export_that_does_not_follow_the_one_before(
    section, fields, message, tmp_path
):
    paths = series(scene(tmp_path))
    first, second = (Export(path).manifest for path in paths)
    assert second.cannot_follow(first) is None
    change_manifest(paths[1], section, **fields)
    with pytest.raises(ExportError, match=rf"manifest\.json: {message}"):
        Series(paths)
    assert message in Export(paths[1]).manifest.cannot_follow(first)


def test_a_clock_that_steps_back(tmp_path):
    """The order of the exports and of the records is that of tree.size and seq."""
    s = scene(tmp_path)
    s.cell.relabel(s.sato, s.quote_1, {"x-a": 1})
    exports = [s.cell.export()]
    for number in (2, 3):
        s.cell.clock -= DAY // 4
        s.cell.relabel(s.sato, s.quote_1, {"x-a": number})
        s.cell.version(s.quote, str(number), b"quote %d" % number)
        exports.append(s.cell.export(exports[-1]))
    paths = [export.path for export in exports]
    assert validate(paths).result == "valid"

    read = Series(reversed(paths))
    assert [export.path for export in read.exports] == paths
    versions = {v.native_id: v for v in read.records(Version) if v.native_id != "1"}
    for number in (2, 3):
        version = versions[str(number)]
        assert read.read_content(version) == b"quote %d" % number
    [quote_1] = [v for v in read.records(Version) if v.id == s.quote_1["id"]]
    assert read.labels(quote_1).to_dict() == {"x-a": 3}
    assert Series(paths[:2]).labels(quote_1).to_dict() == {"x-a": 2}


def test_a_record_that_is_withdrawn(tmp_path):
    s = scene(tmp_path)
    decision = s.cell.decision(s.quote_1, s.sato)
    edge = s.cell.edge(s.prices_1, s.quote_1)
    exports = [s.cell.export()]
    s.cell.relabel(s.sato, decision, {"withdrawn": True, "x-a": 1})
    exports.append(s.cell.export(exports[0]))
    s.cell.relabel(s.sato, decision, remove=["withdrawn"])
    s.cell.relabel(s.sato, edge, {"withdrawn": True})
    exports.append(s.cell.export(exports[1]))

    paths, found = [export.path for export in exports], []
    for count in (1, 2, 3):
        read = Series(paths[:count])
        labels = [read.labels(next(read.records(kind))) for kind in (Decision, Edge)]
        found.append([one.withdrawn for one in labels])
    assert found == [[None, None], [True, None], [None, True]]
    assert labels[0].to_dict() == {"x-a": 1}
    # The records stay as they were written.
    assert all(record.labels.withdrawn is None for record in read.records())


# Where the content is


def test_a_content_file_has_the_name_that_the_inventory_gives(tmp_path):
    s = scene(tmp_path)
    s.cell.version(s.quote, "2", b"quote 2", filename="a/b.txt")
    s.cell.version(s.quote, "3", b"quote 3", filename=None)
    read = Series([s.cell.export().path])
    names = {}
    for version in read.records(Version):
        path = read.content_path(version)
        names[read.read_content(version)] = path.relative_to(path.parents[2])
    assert {data: path.as_posix() for data, path in names.items()} == {
        b"quote 1": "v1/content/見積書.txt",
        b"prices 1": "v1/content/見積書.txt",
        b"quote 2": "v2/content/content",
        b"quote 3": "v3/content/content",
    }


@pytest.mark.parametrize("name", ["../../../../../manifest.json", "/etc/hosts", "a\0"])
def test_an_inventory_cannot_name_a_file_outside_the_content(name, tmp_path):
    s = scene(tmp_path)
    path = s.cell.export().path
    change_inventories(path, s.prices, lambda inventory: rename(inventory, "v1", name))
    read = Series([path])
    [prices] = [v for v in read.records(Version) if v.id == s.prices_1["id"]]
    assert read.content_path(prices) is None
    assert read.content_state(prices) is ContentState.MISSING


def test_an_inventory_that_cannot_be_read(tmp_path, monkeypatch):
    s = scene(tmp_path)
    path = s.cell.export().path
    [inventory] = path.glob(f"data/ocfl/*/*/{s.prices['id']}/inventory.json")
    good = inventory.read_bytes()
    records = max(len(r) for p in path.rglob("*.jsonl") for r in p.open("rb"))
    limits = Limits(json_bytes=max(records, 2_000))
    for data, error in (
        (b"{", ExportError),
        (good + b"1", ExportError),
        (good + b" " * limits.json_bytes, LimitReached),
    ):
        inventory.write_bytes(data)
        read = Series([path], limits)
        versions = {version.id: version for version in read.records(Version)}
        prices = versions[s.prices_1["id"]]
        for ask in (read.content_path, read.content_state, read.read_content):
            with pytest.raises(error, match=r"inventory\.json: "):
                ask(prices)
        # The other object has an inventory of its own.
        assert read.read_content(versions[s.quote_1["id"]]) == b"quote 1"

    inventory.write_bytes(good)
    read = Series([path])
    [export], asked = read.exports, []
    inventory_of = export._inventory
    monkeypatch.setattr(
        export, "_inventory", lambda id: asked.append(id) or inventory_of(id)
    )
    for _ in range(2):
        use(read)
    assert sorted(asked) == sorted([s.quote["id"], s.prices["id"]])


# The order of the records


def test_labels_follow_the_order_of_seq_and_not_of_the_times(tmp_path):
    s = scene(tmp_path)
    for number in range(3):
        s.cell.relabel(s.sato, s.quote, {"x-a": number})
    # The same instant three times, which as text has another order than seq.
    events = [r for r in s.cell.records.values() if r.get("action") == "relabeled"]
    for event, time in zip(events, ("17:00:00+09:00", "08:00:00Z"), strict=False):
        event["recorded_at"] = f"2026-11-02T{time}"
    events[2]["recorded_at"] = "2026-11-02T08:00:00.000Z"
    s.cell.clock += DAY
    path = s.cell.export().path
    change(path / "data/records/event.jsonl", lambda lines: lines.reverse())
    read = Series([path])
    [quote] = [r for r in read.records(Document) if r.id == s.quote["id"]]
    assert read.labels(quote).to_dict() == {"x-a": 2}


def test_a_seq_that_the_export_does_not_cover(tmp_path):
    paths = series(scene(tmp_path))
    for seq in (7, 12):
        path = paths[1] / "data/records/edge.jsonl"
        change(path, lambda edges, seq=seq: edges[0].update(seq=seq))
        with pytest.raises(ExportError, match=r"edge\.jsonl:1: its seq is not one"):
            list(Export(paths[1]).records())


def test_two_relabeled_events_with_one_seq_are_read_once(tmp_path, monkeypatch):
    s = scene(tmp_path)
    for number in range(2):
        s.cell.relabel(s.sato, s.quote, {"x-a": number})["seq"] = 9
    read = Series([s.cell.export().path])
    [export] = read.exports
    records, asked = export.records, []
    monkeypatch.setattr(
        export, "records", lambda kind: asked.append(kind) or records(kind)
    )
    errors = []
    for person in read.records(Person):
        with pytest.raises(
            ExportError, match="two relabeled Events have the seq 9"
        ) as e:
            read.labels(person)
        errors.append(e.value)
    assert len(errors) == len(set(map(id, errors))) == 2
    assert [error.__context__ for error in errors] == [None] * 2
    assert asked.count(Event) == 1


def test_reading_does_not_need_the_tree(tmp_path):
    """The validator checks it, and the writer does for the next export."""
    s = scene(tmp_path)
    s.cell.relabel(s.sato, s.quote_1, {"x-a": 1})
    path = s.cell.export().path
    (path / "data/tree.jsonl").unlink()
    read = Series([path])
    use(read)
    found = {v.id: read.labels(v).to_dict() for v in read.records(Version)}
    assert found[s.quote_1["id"]] == {"x-a": 1}


def test_the_limits_cannot_be_set_after_opening():
    read = Series([GOLDEN_BAG])
    for opened in (read, read.exports[0]):
        with pytest.raises(AttributeError):
            opened.limits = Limits(model_items=0)


def test_a_filter_leaves_out_events(tmp_path):
    s = scene(tmp_path)
    hidden = {"confidentiality": "restricted"}
    s.cell.event(s.sato, s.quote_1, hidden)
    s.cell.relabel(s.sato, s.quote_1, {"x-a": 1}, labels=hidden)
    s.cell.event(s.sato, s.quote_1, hidden)
    first = s.cell.export(keep=is_public)
    s.cell.clock += DAY
    s.cell.event(s.sato, s.quote_1, hidden)
    s.cell.relabel(s.sato, s.quote_1, {"x-b": 2}, remove=["x-a"])
    paths = [first.path, s.cell.export(first, keep=is_public).path]
    read = Series(paths)
    covered = [one.manifest.tree.size - one.manifest.tree.base for one in read.exports]
    assert covered == [11, 2]
    assert [len(list(export.records())) for export in read.exports] == [9, 1]
    found = {v.id: read.labels(v).to_dict() for v in read.records(Version)}
    assert found[s.quote_1["id"]] == {"x-b": 2}


# Against the validator


def use(read: Series) -> None:
    for record in read.records():
        read.labels(record)
    for version in read.records(Version):
        read.content_state(version)


@pytest.mark.parametrize(("function", "checks"), FAULTS)
def test_series_agrees_with_the_validator_on_faults(function, checks, tmp_path):
    """What the series reads has none of the faults that it looks for."""
    paths = function(scene(tmp_path))
    try:
        read = Series(paths)
    except (ExportError, LimitReached, UnsupportedVersion):
        assert validate(paths).result != "valid"
        return
    except ValueError:
        return  # They are not one whole series.
    try:
        use(read)
    except (ExportError, LimitReached):
        assert validate(paths).result != "valid"
        return
    assert not {finding.name for finding in validate(paths).failed} & {
        *("manifest-schema", "record-json", "record-schema", "record-count"),
        *("record-cell", "id-version", "id-name"),
        *("series-links", "series-cell", "series-scope"),
    }
    held = {version.id: version for version in read.records(Version)}
    expected = states_of_the_validator(paths)
    expected = {id: s for id, s in expected.items() if id in held}
    for id, version in held.items():
        # The validator reports the two records, and the reader the bytes.
        if read.pointer(version).digest != version.content.digest:
            expected[id] = ContentState.CORRUPT
    assert states_of(read) == expected
