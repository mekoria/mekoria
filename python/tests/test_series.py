"""The series reader, against the test cell and the validator."""

import json
import random
import shutil
from pathlib import Path

import pytest
from bag_writer import json_file, json_line, sha512
from golden_bag import GOLDEN_BAG
from honest_cell import DAY, HonestCell
from spec_support import DIGEST, UUID_V7, body_digest
from test_export import NOTES
from test_validate import history, is_public
from test_validate_faults import FAULTS, scene, series

from mekoria.export import (
    ContentState,
    ContentUnavailable,
    Export,
    ExportError,
    LimitReached,
    Limits,
    Series,
    UnsupportedVersion,
)
from mekoria.models import Document, Event, Person, Tombstone, Version
from mekoria.validate import validate

CHAIN = "data/chain.jsonl"


def labels_of(records: list[dict]) -> dict[str, dict]:
    """Return the effective labels of records whose Events are in chain order."""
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
        path.write_text(json_file(value), encoding="utf-8")
    else:
        # str.splitlines would split at other characters too.
        values = [json.loads(line) for line in data.split("\n") if line]
        edit(values)
        path.write_text("".join(map(json_line, values)), encoding="utf-8")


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
        assert read.cut == last.manifest["created_at"]
        assert read.chain_head == last.manifest["chain"]["head"]
        gone = [
            {r["target_id"] for r in export.records if r["type"] == "tombstone"}
            for export in last.series
        ]
        assert read.destroyed() == set().union(*gone)
        for export, written, targets in zip(
            read.exports, last.series, gone, strict=True
        ):
            assert export.destroyed() == targets
            # The test cell gives its Events and Tombstones in chain order.
            chained = [record for record in written.records if "prev_hash" in record]
            assert [record.to_dict() for record in export.chained()] == chained
            some = export.chained(lambda record: isinstance(record, Tombstone))
            assert [record.to_dict() for record in some] == [
                record for record in chained if record["type"] == "tombstone"
            ]
        found = {record.id: record for record in read.records()}
        assert {id: record.to_dict() for id, record in found.items()} == {
            record["id"]: record for record in records
        }
        expected = labels_of(records)
        for id, record in found.items():
            assert read.labels(record).to_dict() == expected[id]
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
    relabeled = destroyed_later = filtered = content_later = 0
    for seed in range(40):
        for last in history(tmp_path / str(seed), seed):
            place = {r["id"]: n for n, e in enumerate(last.series) for r in e.records}
            for number, export in enumerate(last.series):
                for record in export.records:
                    target = place.get(record.get("target_id"), number)
                    relabeled += target < number and record.get("action") == "relabeled"
                    destroyed_later += target < number and record["type"] == "tombstone"
            filtered += len(last.series) > 1 and "filter" in last.manifest["scope"]
            read = Series(export.path for export in last.series)
            for export in read.exports[1:]:
                for version in export.records(Version):
                    content_later += (
                        read.content_state(version) is ContentState.VERIFIED
                    )
    assert min(relabeled, destroyed_later, filtered, content_later) > 10


def test_one_export_is_a_series():
    read, export = Series([GOLDEN_BAG]), Export(GOLDEN_BAG)
    assert list(read.records()) == list(export.records())
    assert list(read.records(Event)) == list(export.records(Event))
    assert repr(read) == f"Series([{str(GOLDEN_BAG)!r}])"
    assert read.limits == export.limits == read.exports[0].limits == Limits()
    limits = Limits(json_depth=20)
    assert Series([GOLDEN_BAG], limits).limits is limits
    assert Series([GOLDEN_BAG], limits).exports[0].limits is limits
    assert (read.cell_id, read.cut, read.chain_head) == (
        export.manifest.cell_id,
        export.manifest.created_at,
        export.manifest.chain.head,
    )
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
            *(both.labels, both.content_state),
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
            *(read.labels, read.content_state),
            *(read.content_path, read.read_content),
        ):
            assert ask(mine) == ask(version)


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
        (None, {"created_at": "2026-11-01T00:00:00Z"}, "its created_at is earlier"),
        ("chain", {"base": DIGEST}, "its chain.base is not the chain.head"),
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


@pytest.mark.parametrize(
    ("created_at", "is_earlier"),
    [
        # Each of the first three is earlier as text, and not as an instant.
        ("2026-11-06T08:30:00Z", False),
        ("2026-11-06T08:00:00.000000001Z", False),
        ("2026-11-06T08:00:00Z", False),
        ("2026-11-06T16:59:59.999999999+09:00", True),
    ],
)
def test_an_export_follows_another_by_the_instant(created_at, is_earlier, tmp_path):
    first, second = (Export(path).manifest for path in series(scene(tmp_path)))
    first = first.model_copy(update={"created_at": "2026-11-06T17:00:00+09:00"})
    second = second.model_copy(update={"created_at": created_at})
    message = second.cannot_follow(first)
    assert (message is not None) == is_earlier
    assert not is_earlier or "its created_at is earlier" in message


def test_a_record_that_is_not_later_than_the_export_before(tmp_path):
    paths = series(scene(tmp_path))
    created = Export(paths[0]).manifest.created_at
    path = paths[1] / "data/records/version.jsonl"
    change(path, lambda versions: versions[0].update(recorded_at=created))
    assert list(Export(paths[1]).records(Version))
    read = Series(paths)
    with pytest.raises(ExportError, match=r"version\.jsonl:1: .*not later than the ex"):
        list(read.records(Version))


# The chain


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda lines: lines.pop(), r"chain\.jsonl: it has 2 lines, 0 of them omitted"),
        (lambda lines: lines.append(lines[0]), r":4: no record left has this chain"),
        (lambda lines: lines.reverse(), r":1: the prev_hash of its record is not"),
        (lambda lines: lines[1].update(hash=DIGEST), r":2: no record left has this"),
        (lambda lines: lines[1].update(omitted=DIGEST), ":2: .*either hash or omitted"),
        (lambda lines: lines[1].update(a=1), ":2: .*Extra inputs"),
        (lambda lines: lines[1].clear(), ":2: .*either hash or omitted"),
        (lambda lines: lines[1].update(hash=None), ":2: .*hash is null"),
        (
            lambda lines: lines.append({"omitted": DIGEST}),
            "it has 4 lines, 1 of them omitted, and the manifest gives 3 and 0",
        ),
    ],
)
def test_a_chain_that_does_not_follow_the_spec(edit, message, tmp_path):
    cell = HonestCell(tmp_path)
    source = cell.source()
    person = cell.person(source, "a@example.com")
    quote = cell.document(source, "quote")
    for number in range(3):
        cell.relabel(person, quote, {"x-a": number})
    path = cell.export().path
    read = Series([path])
    [known] = read.records(Person)
    assert read.labels(known).to_dict() == {}

    change(path / CHAIN, edit)
    read = Series([path])
    for _ in range(2):
        with pytest.raises(ExportError, match=message):
            read.labels(known)
    # The rest of the series does not need the chain.
    assert list(read.records())
    # An export gives no record of a chain with an error, not those before it.
    found = []
    with pytest.raises(ExportError, match=message):
        for event in Export(path).chained():
            found.append(event)
    assert found == []


def test_the_function_that_chooses_chained_records_returns_a_bool():
    export = Export(GOLDEN_BAG)
    assert list(export.chained(lambda record: True)) == list(export.chained())
    assert list(export.chained(lambda record: False)) == []
    for answer in (1, 0, None, "yes"):
        with pytest.raises(TypeError, match="which is not a bool"):
            list(export.chained(lambda record, answer=answer: answer))


def test_the_limits_cannot_be_set_after_opening():
    read = Series([GOLDEN_BAG])
    for opened in (read, read.exports[0]):
        with pytest.raises(AttributeError):
            opened.limits = Limits(model_items=0)


def test_a_wrong_head_and_a_wrong_order_of_times(tmp_path):
    s = scene(tmp_path)
    s.cell.clock += DAY
    s.cell.event(s.sato, s.quote_1)
    path = s.cell.export().path
    [person, _] = Series([path]).records(Person)

    copied = shutil.copytree(path, tmp_path / "head")
    change_manifest(copied, "chain", head=DIGEST)
    with pytest.raises(ExportError, match=r"chain\.jsonl: its last chain hash is not"):
        Series([copied]).labels(person)

    # A cell that wrote an Event with an earlier time, and the right hashes.
    s.cell.latest, s.cell.cut = 0, -1
    s.cell.clock -= DAY
    s.cell.event(s.sato, s.quote_1)
    s.cell.clock += 2 * DAY
    with pytest.raises(ExportError, match="its record is earlier than one before it"):
        Series([s.cell.export().path]).labels(person)


def test_a_chain_with_an_error_is_read_once(tmp_path, monkeypatch):
    paths = series(scene(tmp_path))
    change(paths[1] / CHAIN, lambda lines: lines.reverse())
    change(paths[1] / CHAIN, lambda lines: lines.append(lines[0]))
    read = Series(paths)
    asked = []
    for export in read.exports:
        records = export.records
        monkeypatch.setattr(
            export,
            "records",
            lambda kind, records=records: asked.append(kind) or records(kind),
        )
    errors = []
    for person in read.records(Person):
        with pytest.raises(ExportError, match="chain") as raised:
            read.labels(person)
        errors.append(raised.value)
    assert len(errors) == len(set(map(id, errors))) == 2
    assert [error.__context__ for error in errors] == [None] * 2
    # Once for each export, and the Persons once more for what records() gives.
    assert asked.count(Event) == asked.count(Tombstone) == 2


def test_a_record_that_the_chain_calls_left_out(tmp_path):
    """The chain hashes are still right, but the Event that is there has no line."""
    s = scene(tmp_path)
    event = s.cell.relabel(s.sato, s.quote_1, {"hold": ["LH-1"]})
    path = s.cell.export().path
    line = {"omitted": body_digest(event)}
    change(path / CHAIN, lambda lines: lines.__setitem__(-1, line))
    read = Series([path])
    with pytest.raises(ExportError, match="2 lines, 1 of them omitted"):
        read.labels(next(read.records(Version)))


def test_limits_of_the_chain(tmp_path):
    path = scene(tmp_path).cell.export().path
    [person, _] = Series([path]).records(Person)
    (path / CHAIN).write_bytes(b'{"hash": "' + b"a" * 10_000 + b'"}\n')
    with pytest.raises(LimitReached, match=r"chain\.jsonl:1: "):
        Series([path], Limits(json_bytes=5_000)).labels(person)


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
    assert [export.manifest.chain.omitted for export in read.exports] == [2, 1]
    found = {v.id: read.labels(v).to_dict() for v in read.records(Version)}
    assert found[s.quote_1["id"]] == {"x-b": 2}

    change(paths[1] / CHAIN, lambda lines: lines[0].update(omitted=DIGEST))
    with pytest.raises(ExportError, match=r"chain\.jsonl:2: the prev_hash"):
        Series(paths).labels(next(read.records(Version)))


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
    failed = {finding.name for finding in validate(paths).failed}
    assert not failed & {
        *("manifest-schema", "record-json", "record-schema", "record-count"),
        *("record-cell", "record-time", "id-version", "id-name", "version-pointer"),
        *("chain-schema", "chain-base", "chain-match", "chain-link", "chain-head"),
        *("chain-count", "chain-omitted", "chain-time"),
        *("series-links", "series-cell", "series-scope", "series-time"),
    }
    assert states_of(read) == states_of_the_validator(paths)
