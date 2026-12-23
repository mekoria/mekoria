"""The export reader, against the golden bag, the test cell and the validator."""

import copy
import json
import os
import pickle
import random
import shutil
import subprocess
import sys
import time
import tracemalloc
from pathlib import Path
from types import SimpleNamespace

import pytest
from bag_writer import json_file, json_line, sha512
from golden_bag import GOLDEN_BAG
from honest_cell import HonestCell
from pydantic import ValidationError
from spec_support import DIGEST, RECORD_TYPES, UUID_V5, UUID_V7, validator
from test_validate import history
from test_validate_faults import FAULTS, scene, series
from test_values import mutate, places

from mekoria.bag import Bag, _is_junction
from mekoria.errors import NotIJson
from mekoria.export import (
    Checkpoint,
    ContentState,
    ContentUnavailable,
    Export,
    ExportError,
    LimitReached,
    Limits,
    Manifest,
    UnsupportedVersion,
)
from mekoria.export.manifest import TreeLine
from mekoria.models import (
    Document,
    Embedded,
    Event,
    Labels,
    Person,
    Record,
    Tombstone,
    Version,
    read_object,
    read_record,
)
from mekoria.validate import validate
from mekoria.values import canonical

MANIFEST = json.loads((GOLDEN_BAG / "data/manifest.json").read_bytes())
NOTES = {
    "content-destroyed": ContentState.DESTROYED,
    "content-fingerprint": ContentState.FINGERPRINT,
    "content-external": ContentState.EXTERNAL,
    "content-omitted": ContentState.OMITTED,
    "content-missing": ContentState.MISSING,
    "content-corrupt": ContentState.CORRUPT,
}


@pytest.fixture
def bag(tmp_path) -> Path:
    """A copy of the golden bag that a test can change."""
    return shutil.copytree(GOLDEN_BAG, tmp_path / "bag")


def lines_of(export: Path, record_type: str) -> list[dict]:
    path = export / f"data/records/{record_type}.jsonl"
    return [json.loads(line) for line in path.read_bytes().splitlines()]


# The records


def test_records_are_those_of_the_files():
    export = Export(GOLDEN_BAG)
    found = []
    for name in RECORD_TYPES:
        records = list(export.records(type_named(name)))
        assert {type(record) for record in records} == {type_named(name)}
        assert [r.to_dict() for r in records] == lines_of(GOLDEN_BAG, name)
        found += records
    assert list(export.records()) == found == list(export.records(Record))
    assert len(found) == sum(MANIFEST["record_counts"].values())


def type_named(name: str) -> type[Record]:
    return next(one for one in all_types() if one.model_fields["type"].default == name)


def all_types() -> set[type[Record]]:
    return {type(record) for record in Export(GOLDEN_BAG).records()}


def test_manifest_is_that_of_the_file():
    export = Export(str(GOLDEN_BAG))
    assert canonical(export.manifest.to_dict()) == canonical(MANIFEST)
    assert export.path == GOLDEN_BAG
    assert repr(export) == f"Export({str(GOLDEN_BAG)!r})"


@pytest.mark.parametrize(
    "kind", [Labels, Manifest, type("Mine", (Version,), {}), "version", None]
)
def test_records_of_what_is_not_a_record_type(kind):
    with pytest.raises(TypeError, match="is not the class of a record"):
        Export(GOLDEN_BAG).records(kind)


def test_lines_are_read_when_they_are_asked_for(bag):
    path = bag / "data/records/event.jsonl"
    with open(path, "ab") as file:
        file.write(b"{}\n")
    records = Export(bag).records(Event)
    number = len(lines_of(GOLDEN_BAG, "event"))
    assert len([next(records) for _ in range(number)]) == number
    with pytest.raises(ExportError, match=rf"event\.jsonl:{number + 1}: "):
        next(records)


def replace_line(change):
    """Return a function that changes the first line of a file, which is bytes."""

    def replace(path: Path) -> None:
        first, *others = path.read_bytes().splitlines(keepends=True)
        path.write_bytes(b"".join([change(first), *others]))

    return replace


def change_record(**fields):
    return replace_line(lambda line: json_line({**json.loads(line), **fields}).encode())


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (Path.unlink, "version.jsonl: the file is missing"),
        (replace_line(lambda line: b""), "version.jsonl: it has .* the manifest gives"),
        (replace_line(lambda line: line + line), "version.jsonl: it has .* records"),
        (replace_line(lambda line: b"\n" + line), "version.jsonl:1: "),
        (replace_line(lambda line: b"\xff" + line), "version.jsonl:1: it is not UTF-8"),
        (replace_line(lambda line: line[:-1] + b"\r\n"), "version.jsonl:1: .*white"),
        (replace_line(lambda line: b"[]\n"), "version.jsonl:1: it is not a JSON obj"),
        (
            lambda path: path.write_bytes(path.read_bytes()[:-1]),
            r"version.jsonl:\d+: the file does not end with a line feed",
        ),
        (
            lambda path: shutil.copy(path.with_name("event.jsonl"), path),
            "version.jsonl:1: it is a record of type event",
        ),
        (change_record(cell_id=UUID_V7), "version.jsonl:1: its cell_id is not that"),
        (change_record(filename=1), "version.jsonl:1: filename: Input should be"),
    ],
)
def test_a_file_that_does_not_follow_the_spec(bag, change, message):
    change(bag / "data/records/version.jsonl")
    with pytest.raises(ExportError, match=message):
        list(Export(bag).records(Version))


def test_one_line_gives_a_short_message(bag):
    many = {f"{'a' * 1000}{number}": number for number in range(2000)}
    change_record(**many)(bag / "data/records/version.jsonl")
    message = r"version\.jsonl:1: a{100}: Extra inputs .* \(and 1999 more\)$"
    with pytest.raises(ExportError, match=message) as raised:
        list(Export(bag).records(Version))
    # A traceback would show the error of Pydantic, with all of them.
    assert raised.value.__suppress_context__
    assert raised.value.__cause__ is None

    long = change_record(native_id="x" * 10_000, id=UUID_V5)
    long(bag / "data/records/document.jsonl")
    with pytest.raises(ExportError, match="…$") as raised:
        list(Export(bag).records(Document))
    assert len(str(raised.value)) < len(str(bag)) + 500


def test_a_record_that_is_later_than_the_export_is_read(bag):
    """The clock of the cell stepped back between the two (section 3.5)."""
    late = "2026-12-01T09:00:00.000000001+09:00"
    assert Export(bag).manifest.created_at == "2026-12-01T09:00:00+09:00"
    change_record(recorded_at=late)(bag / "data/records/person.jsonl")
    assert next(Export(bag).records(Person)).recorded_at == late


def test_many_wrong_items_do_not_take_much_memory(bag):
    """Pydantic makes an error for each of them."""
    path = bag / "data/records/person.jsonl"
    change_record(identifiers=[0] * 500_000)(path)
    export = Export(bag)
    tracemalloc.start()
    with pytest.raises(LimitReached, match=r"person\.jsonl:1: it has over 100000 com"):
        list(export.records(Person))
    _, most = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert most < 10 * path.stat().st_size


def test_limit_on_items(bag):
    path = bag / "data/records/person.jsonl"
    change_record(display_name='a,"\\,\n' * 1000)(path)
    # The 1,000 commas of the text do not count.
    assert list(Export(bag, Limits(model_items=100)).records(Person))
    with pytest.raises(LimitReached, match="it has over 5 commas"):
        list(read_record(line, Limits(model_items=5)) for line in path.open("rb"))
    with pytest.raises(LimitReached, match=r"manifest\.json: it has over 5 commas"):
        Export(bag, Limits(model_items=5))


def items_of(value) -> int:
    """Count the commas, [ and { of a JSON value from the value itself."""
    if not isinstance(value, dict | list):
        return 0
    inner = value.values() if isinstance(value, dict) else value
    return 1 + max(len(value) - 1, 0) + sum(map(items_of, inner))


def test_limit_is_the_number_of_items():
    texts = ['"', "\\", ',"[{', "\\\\", '\\",', "é\n", "", "]}"]
    labels = {"x-a": [[], {}, [[[]]], {text: text for text in texts}, texts, 1.5]}
    for separators in ((",", ":"), (" , ", " : ")):
        for name in RECORD_TYPES:
            record = {**lines_of(GOLDEN_BAG, name)[0], "labels": labels}
            number = items_of(record)
            line = json.dumps(record, separators=separators).encode()
            assert read_record(line, Limits(model_items=number))
            with pytest.raises(LimitReached, match="commas"):
                read_record(line, Limits(model_items=number - 1))


def test_limit_on_items_of_models_that_parse_json():
    many = {"x-a": [0] * 100_001}
    for model, record in (
        (Manifest, MANIFEST),
        (Person, lines_of(GOLDEN_BAG, "person")[0]),
    ):
        with pytest.raises(LimitReached, match="it has over 100000 commas"):
            model.model_validate_json(json.dumps({**record, **many}))


@pytest.mark.parametrize(
    ("line", "error"),
    [
        (b"," * 100_001 + b'"' + b'\\"' * 500_000, LimitReached),
        (b"," * 100_001 + b'"' * 1_000_001, LimitReached),
        (b"," * 100_001 + b"\\" * 1_000_001, LimitReached),
        # What comes after the last quote is in a string that has no end.
        (b"," * 99_999 + b'"' + b"," * 1_000_000, NotIJson),
        (b"," * 99_999 + b'"' + b'\\"[' * 300_000, NotIJson),
        (b'"' + b"," * 100_001 + b'"' + b" " * 1_000_000, NotIJson),
    ],
)
def test_lines_that_are_not_json_do_not_take_long(line, error):
    """Time that grows with the square of these would be minutes."""
    start = time.process_time()
    with pytest.raises(error):
        read_record(line + b"!")
    assert time.process_time() - start < 5


@pytest.mark.parametrize("model", [Record, Manifest], ids=["a line", "a file"])
def test_a_long_text_is_refused_before_its_items_are_counted(model):
    with pytest.raises(LimitReached, match="over 1000 bytes"):
        read_object(model, b"," * 1001, Limits(json_bytes=1000, model_items=1))


def test_limits_are_kept(bag):
    path = bag / "data/records/version.jsonl"
    longest = max(map(len, path.read_bytes().splitlines()))
    assert list(Export(bag, Limits(json_bytes=longest)).records(Version))
    with pytest.raises(LimitReached, match=r"version\.jsonl:\d+: "):
        list(Export(bag, Limits(json_bytes=longest - 1)).records(Version))
    # A file with no line feed is not read whole.
    path.write_bytes(b"[" * 20_000_000)
    export = Export(bag, Limits(json_bytes=longest))
    tracemalloc.start()
    with pytest.raises(LimitReached, match=r"version\.jsonl:1: "):
        list(export.records(Version))
    _, most = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert most < 2_000_000
    with pytest.raises(LimitReached, match=r"manifest\.json: "):
        Export(bag, Limits(json_bytes=100))


def test_a_line_that_is_cut_after_a_space_is_over_the_limit(bag):
    """The reader takes in no more of a line than the limit, and one byte."""
    path = bag / "data/records/person.jsonl"
    change_record(display_name="word " * 1000)(path)
    space = path.read_bytes().index(b" ", 3000)
    for most in (space - 1, space, space + 1):
        with pytest.raises(LimitReached, match=rf"person\.jsonl:1: .* {most} bytes"):
            list(Export(bag, Limits(json_bytes=most)).records(Person))


# The manifest


@pytest.mark.parametrize(
    ("content", "error", "message"),
    [
        (None, ExportError, "the file is missing"),
        (b"", ExportError, "it is not JSON"),
        (b"[]", ExportError, "valid dictionary"),
        (b'{"a": 1, "a": 1}', ExportError, "two members named 'a'"),
        (b'{"spec_version": "0.1"}', UnsupportedVersion, r"spec version '0\.1'"),
        (b'{"spec_version": "0.3"}', UnsupportedVersion, r"spec version '0\.3'"),
        (b'{"spec_version": 0.2}', ExportError, r"\(and \d more\)"),
        (
            json_file({**MANIFEST, "actor_id": None}).encode(),
            ExportError,
            "actor_id is null",
        ),
    ],
)
def test_a_manifest_that_cannot_be_read(bag, content, error, message):
    path = bag / "data/manifest.json"
    path.unlink()
    if content is not None:
        path.write_bytes(content)
    with pytest.raises(error, match=f"manifest.json: .*{message}"):
        Export(bag)


def test_a_path_that_is_not_a_directory(tmp_path):
    with pytest.raises(FileNotFoundError):
        Export(tmp_path / "none")
    with pytest.raises(NotADirectoryError):
        Export(GOLDEN_BAG / "bagit.txt")


def manifest_with(**sections) -> dict:
    found = copy.deepcopy(MANIFEST)
    for name, fields in sections.items():
        if isinstance(fields, dict):
            found[name] |= fields
        else:
            found[name] = fields
    return found


INCREMENTAL = {"range": "incremental", "previous_export_id": UUID_V7}
FILTERED = {"content": "omitted", "filter": {"description": "restricted records"}}


def follows_the_rules(manifest: dict) -> bool:
    """Tell whether a manifest that its schema accepts follows the other rules."""
    tree, counts = manifest["tree"], manifest["record_counts"]
    covered, held = tree["size"] - tree["base"], sum(counts.values())
    return (
        manifest["cell_id"][14] == manifest["export_id"][14] == "7"
        and (held <= covered if "filter" in manifest["scope"] else held == covered)
        and manifest["scope"].get("previous_export_id") != manifest["export_id"]
        and all(count < 2**53 for count in [*counts.values(), tree["size"]])
    )


def check_agreement(manifest: dict) -> bool:
    expected = validator("manifest").is_valid(manifest) and follows_the_rules(manifest)
    try:
        made = Manifest.model_validate_json(json_file(manifest))
    except ValueError:
        assert not expected, manifest
    else:
        assert expected, manifest
        assert canonical(made.to_dict()) == canonical(manifest)
    return expected


COUNTS = MANIFEST["record_counts"]
SIZE = MANIFEST["tree"]["size"]
LATER = {"base": 5, "size": SIZE + 5}


@pytest.mark.parametrize(
    ("manifest", "accepted"),
    [
        (manifest_with(), True),
        (manifest_with(scope=INCREMENTAL, tree=LATER), True),
        (manifest_with(scope=INCREMENTAL), True),
        (manifest_with(scope={"range": "incremental"}), False),
        (manifest_with(scope={"previous_export_id": UUID_V7}), False),
        (manifest_with(scope=FILTERED), True),
        (manifest_with(scope={**FILTERED, "content": "included"}), True),
        (manifest_with(tree=LATER), False),
        (manifest_with(tree={"root": None}), False),
        (
            manifest_with(
                scope={**INCREMENTAL, "previous_export_id": MANIFEST["export_id"]}
            ),
            False,
        ),
        (manifest_with(tree={"size": SIZE + 1}), False),
        (manifest_with(scope=FILTERED, tree={"size": SIZE + 1}), True),
        (manifest_with(tree={"size": SIZE - 1}), False),
        (manifest_with(scope=FILTERED, tree={"size": SIZE - 1}), False),
        (manifest_with(scope=INCREMENTAL, tree={"base": 5}), False),
        (manifest_with(scope=INCREMENTAL, tree={"base": SIZE + 1}), False),
        (manifest_with(tree={"size": float(SIZE)}), True),
        (manifest_with(record_counts={"source": 1.5}), False),
        (manifest_with(record_counts={"source": True}), False),
        (manifest_with(record_counts={"source": -1}), False),
        (manifest_with(export_id=UUID_V5), False),
        (manifest_with(cell_id=UUID_V5), False),
        (manifest_with(actor_id=None), False),
        (manifest_with(tree={"size": 0}), False),
        (
            manifest_with(tree={"size": 0}, record_counts=dict.fromkeys(COUNTS, 0)),
            True,
        ),
    ],
)
def test_whether_a_manifest_is_accepted(manifest, accepted):
    assert check_agreement(manifest) == accepted


def test_manifest_agrees_with_the_schema_on_changed_ones():
    rng = random.Random(5)
    starts = [
        manifest_with(),
        manifest_with(scope=INCREMENTAL, tree=LATER),
        manifest_with(scope=FILTERED, tree={"size": SIZE + 1}),
    ]
    pool = [container[key] for start in starts for container, key in places(start)]
    changed = (mutate(rng.choice(starts), pool, rng) for _ in range(3000))
    assert sum(map(check_agreement, changed)) > 100


NODE = {"start": 24, "count": 2, "hash": DIGEST}
"""24 is a multiple of 3 and 6 too, which are no powers of two."""
CHECKPOINT = Export(GOLDEN_BAG).manifest.checkpoint().to_dict()


def is_a_node(line: dict) -> bool:
    start, count = line["start"], line["count"]
    return start < 2**53 and count in {2**n for n in range(53)} and start % count == 0


def is_of_a_cell(checkpoint: dict) -> bool:
    return checkpoint["cell_id"][14] == "7" and checkpoint["size"] < 2**53


@pytest.mark.parametrize(
    ("model", "schema", "start", "follows_the_rules"),
    [
        (TreeLine, "tree", NODE, is_a_node),
        (Checkpoint, "checkpoint", CHECKPOINT, is_of_a_cell),
    ],
)
def test_small_models_agree_with_their_schemas(model, schema, start, follows_the_rules):
    """Each field with each of many values, and each field left out."""
    values = ["", "x", 0, 1, 2, 3, 4, 6, 8, -1, 1.5, 2.0, 2**53, True, None, [], {}]
    values += [UUID_V5, UUID_V7, UUID_V7.upper(), DIGEST, DIGEST[:-1], DIGEST + "0"]
    values += [DIGEST.upper(), DIGEST + "\n", "2026-02-30T00:00:00Z", "2026-02-28"]
    values += ["2026-02-28T00:00:00+09:00", "0.1", "0.2"]
    changed = [start, start | {"other": 1}]
    for name in start:
        changed.append({key: start[key] for key in start if key != name})
        changed += [start | {name: value} for value in values]
    accepted = 0
    for one in changed:
        expected = validator(schema).is_valid(one) and follows_the_rules(one)
        try:
            made = model.model_validate_json(json_line(one))
        except ValueError:
            assert not expected, one
        else:
            assert expected, one
            assert canonical(made.to_dict()) == canonical(one)
        accepted += expected
    assert accepted >= 10


# The content


def test_golden_bag_has_every_state_but_the_errors():
    export = Export(GOLDEN_BAG)
    found = {export.content_state(version) for version in export.records(Version)}
    expected = set(ContentState) - {
        ContentState.OMITTED,
        ContentState.MISSING,
        ContentState.CORRUPT,
    }
    assert found == expected


def test_content_is_that_of_the_cell(tmp_path):
    cell = HonestCell(tmp_path)
    source = cell.source()
    person = cell.person(source, "tanaka@example.com")
    quote = cell.document(source, "quote")
    kept = cell.version(quote, "1", b"one")
    gone = cell.version(quote, "2", b"two")
    cell.version(quote, "3", b"", kind="fingerprint")
    cell.destroy(person, gone)
    export = Export(cell.export().path)
    versions = {version.id: version for version in export.records(Version)}

    assert export.read_content(versions[kept["id"]]) == b"one"
    path = export.content_path(versions[kept["id"]])
    assert path.read_bytes() == b"one"
    assert path.is_relative_to(export.path)
    for id, version in versions.items():
        if id != kept["id"]:
            assert export.content_path(version) is None
            with pytest.raises(ContentUnavailable) as raised:
                export.read_content(version)
            state = export.content_state(version)
            # An error goes from one process to another as a pickle.
            for error in (raised.value, pickle.loads(pickle.dumps(raised.value))):
                assert (error.version, error.state) == (version, state)
                assert str(error) == f"the content of Version {id} is {state}"


def test_version_of_another_export(tmp_path):
    s = scene(tmp_path)
    first, second = map(Export, series(s))
    [of_second] = second.records(Version)
    for export, others in ((first, [of_second]), (second, first.records(Version))):
        for version in others:
            for ask in (export.content_state, export.content_path, export.read_content):
                with pytest.raises(ValueError, match="does not hold this Version"):
                    ask(version)


def test_version_with_the_id_of_another(bag):
    labels = {"x-a": 1.0, "x-b": {"c": 1, "d": 2}}
    change_record(labels=labels)(bag / "data/records/version.jsonl")
    export = Export(bag)
    for version in export.records(Version):
        # The same record made in code, with its labels in another order and the
        # number 1.0 written as 1.
        fields = version.to_dict()
        if fields.get("labels") == labels:
            fields["labels"] = {"x-b": {"d": 2, "c": 1}, "x-a": 1}
        same = Version(**fields)
        assert export.content_state(same) is export.content_state(version)
        pointer = version.content.model_copy(update={"digest": DIGEST})
        for change in ({"content": pointer}, {"filename": "other.txt"}):
            changed = version.model_copy(update=change)
            for ask in (export.content_state, export.content_path, export.read_content):
                with pytest.raises(ValueError, match="does not hold this Version"):
                    ask(changed)


def test_content_of_an_instance_of_a_subclass():
    class Mine(Version):
        pass

    export = Export(GOLDEN_BAG)
    for version in export.records(Version):
        mine = Mine(**version.to_dict())
        assert export.content_state(mine) is export.content_state(version)
        assert export.content_path(mine) == export.content_path(version)


def test_content_of_a_record_that_is_not_a_version():
    export = Export(GOLDEN_BAG)
    for record in (next(export.records(Document)), next(export.records(Person))):
        for ask in (export.content_state, export.content_path, export.read_content):
            with pytest.raises(ValueError, match="does not hold this Version"):
                ask(record)


@pytest.mark.parametrize("name", ["version", "tombstone"])
@pytest.mark.parametrize(
    ("change", "error"),
    [
        (lambda line: b"{}\n", ExportError),
        (lambda line: b"[" * 200 + b"\n", LimitReached),
    ],
)
def test_a_file_with_an_error_is_read_once(name, change, error, bag, monkeypatch):
    version = next(Export(bag).records(Version))
    path = bag / f"data/records/{name}.jsonl"
    replace_line(change)(path)
    export = Export(bag)
    read = []
    records = export.records
    monkeypatch.setattr(
        export, "records", lambda kind: read.append(kind) or records(kind)
    )
    errors = []
    for _ in range(3):
        with pytest.raises(error, match=rf"{name}\.jsonl:1: ") as raised:
            export.content_state(version)
        errors.append(raised.value)
    assert len(read) == len(set(read))
    assert len(set(map(str, errors))) == 1
    # One error for each caller, and none keeps the line through its context.
    assert len(set(map(id, errors))) == 3
    assert [one.__context__ for one in errors] == [None] * 3


@pytest.mark.parametrize("name", ["version", "tombstone"])
def test_an_error_of_the_disk_is_not_remembered(name, bag):
    export = Export(bag)
    version = next(export.records(Version))
    path = bag / f"data/records/{name}.jsonl"
    away = path.rename(bag / "away")
    with pytest.raises(FileNotFoundError):
        export.content_state(version)
    away.rename(path)
    assert export.content_state(version)


@pytest.mark.parametrize("kind", ["embedded", "fingerprint", "referenced"])
def test_tombstone_counts_for_every_kind_of_content(kind, tmp_path):
    """Only the first kind is valid, but the reader does not check that."""
    s = scene(tmp_path)
    version = s.cell.version(s.quote, "2", b"", kind=kind)
    s.cell.destroy(s.sato, version)
    export = s.cell.export()
    failed = {finding.name for finding in validate([export.path]).failed}
    assert failed == (set() if kind == "embedded" else {"tombstone-target"})
    states = states_of_the_reader(export.path)
    assert states[version["id"]] is ContentState.DESTROYED


def test_wrong_content_is_not_returned(bag):
    export = Export(bag)
    version = next(v for v in export.records(Version) if export.content_path(v))
    path = export.content_path(version)
    path.write_bytes(path.read_bytes() + b"!")
    with pytest.raises(ContentUnavailable, match="is corrupt") as raised:
        export.read_content(version)
    assert raised.value.state is ContentState.CORRUPT
    assert export.content_state(version) is ContentState.CORRUPT

    path.unlink()
    assert Export(bag).content_state(version) is ContentState.MISSING


def test_content_that_the_manifest_does_not_include(bag):
    manifest = manifest_with(scope={"content": "omitted"})
    (bag / "data/manifest.json").write_text(json_file(manifest), encoding="utf-8")
    whole = Export(GOLDEN_BAG)
    version = next(v for v in whole.records(Version) if whole.content_path(v))
    assert Export(bag).content_path(version) is None
    assert Export(bag).content_state(version) is ContentState.OMITTED


def test_destroyed_content_is_not_returned_if_its_bytes_are_there(bag):
    export = Export(bag)
    [tombstone] = export.records(Tombstone)
    [version] = (v for v in export.records(Version) if v.id == tombstone.target_id)
    data = b"not destroyed"
    assert isinstance(version.content, Embedded)
    [directory] = bag.glob(f"data/ocfl/*/*/{version.document_id}")
    inventory = json.loads((directory / "inventory.json").read_bytes())
    [(name, block)] = [
        one for one in inventory["versions"].items() if one[1]["message"] == version.id
    ]
    assert block["state"] == {}
    block["state"] = {sha512(data): ["content"]}
    (directory / "inventory.json").write_text(json_file(inventory), encoding="utf-8")
    (directory / name / "content").mkdir()
    (directory / name / "content/content").write_bytes(data)
    export = Export(bag)
    assert export.content_state(version) is ContentState.CORRUPT
    records = lines_of(bag, "version")
    for record in records:
        if record["id"] == version.id:
            record["content"]["digest"] = f"sha512:{sha512(data)}"
    path = bag / "data/records/version.jsonl"
    path.write_bytes("".join(map(json_line, records)).encode())
    export = Export(bag)
    version = next(v for v in export.records(Version) if v.id == version.id)
    assert export.content_path(version)
    assert export.content_state(version) is ContentState.DESTROYED
    with pytest.raises(ContentUnavailable, match="destroyed"):
        export.read_content(version)


@pytest.mark.skipif(sys.platform == "win32", reason="it needs symbolic links")
def test_links_are_not_followed(bag, tmp_path):
    export = Export(bag)
    version = next(v for v in export.records(Version) if export.content_path(v))
    path = export.content_path(version)
    outside = tmp_path / "outside"
    path.rename(outside)
    path.symlink_to(outside)
    assert Export(bag).content_path(version) is None

    records = bag / "data/records"
    records.rename(tmp_path / "records")
    records.symlink_to(tmp_path / "records")
    with pytest.raises(ExportError, match="the file is missing"):
        list(Export(bag).records(Version))


@pytest.mark.parametrize("version", [(3, 11), (3, 12)])
@pytest.mark.parametrize("is_junction", [True, False])
def test_junctions_of_windows_are_known(version, is_junction, monkeypatch):
    monkeypatch.setattr(sys, "version_info", version)
    status = SimpleNamespace(st_reparse_tag=0xA0000003 if is_junction else 0)
    entry = SimpleNamespace(stat=lambda follow_symlinks: status)
    if version >= (3, 12):
        entry = SimpleNamespace(is_junction=lambda: is_junction)
    assert _is_junction(entry) == is_junction


def test_junctions_are_not_followed(bag, monkeypatch):
    monkeypatch.setattr("mekoria.bag._is_junction", lambda entry: entry.name == "ocfl")
    found = Bag(bag, Limits())
    assert found.others == ["data/ocfl"]
    assert not [name for name in found.files if name.startswith("data/ocfl")]
    assert "data/records/version.jsonl" in found.files


# Against the validator


def states_of_the_validator(path: Path) -> dict[str, ContentState]:
    report = validate([path])
    return {
        finding.where: NOTES[finding.name]
        for finding in [*report.notes, *report.failed]
        if finding.name in NOTES
    }


def states_of_the_reader(path: Path) -> dict[str, ContentState]:
    export = Export(path)
    states = {v.id: export.content_state(v) for v in export.records(Version)}
    return {id: s for id, s in states.items() if s is not ContentState.VERIFIED}


@pytest.mark.parametrize(("function", "checks"), FAULTS)
def test_reader_agrees_with_the_validator_on_faults(function, checks, tmp_path):
    """What the reader reads has none of the faults that it looks for."""
    for path in function(scene(tmp_path)):
        try:
            list(Export(path).records())
        except (ExportError, LimitReached, UnsupportedVersion):
            assert validate([path]).result != "valid"
            continue
        assert not {finding.name for finding in validate([path]).failed} & {
            *("manifest-schema", "record-json", "record-schema", "record-count"),
            *("record-cell", "id-version", "id-name"),
        }
        held = {version.id for version in Export(path).records(Version)}
        expected = states_of_the_validator(path)
        assert states_of_the_reader(path) == {
            id: state for id, state in expected.items() if id in held
        }


@pytest.mark.parametrize("seed", range(20))
def test_reader_reads_every_export_that_follows_the_rules(seed, tmp_path):
    for export in history(tmp_path, seed):
        read = Export(export.path)
        held = {record.id: record.to_dict() for record in read.records()}
        assert held == {record["id"]: record for record in export.records}
        # The validator also gives a state to a Version of an earlier export, if
        # this one has the `embedded` Event that targets it.
        expected = states_of_the_validator(export.path)
        assert states_of_the_reader(export.path) == {
            id: state for id, state in expected.items() if id in held
        }
        assert expected.keys() - held.keys() <= {
            r["target_id"] for r in export.records if r.get("action") == "embedded"
        }


# The package


@pytest.mark.parametrize("arguments", [["validate", str(GOLDEN_BAG)], ["schema"]])
def test_only_inspect_needs_pydantic(arguments):
    code = "import sys; from mekoria.cli import main; print(main(sys.argv[1:]))"
    code += "; print('pydantic' in sys.modules)"
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    done = subprocess.run(
        [sys.executable, "-c", code, *arguments],
        capture_output=True,
        text=True,
        check=True,
        env=environment,
    )
    assert done.stdout.splitlines()[-2:] == ["0", "False"]


def test_manifest_made_in_code():
    made = Manifest(**{k: v for k, v in MANIFEST.items() if k != "spec_version"})
    assert made.to_dict() == MANIFEST
    with pytest.raises(ValidationError):
        Manifest(**manifest_with(record_counts={"source": 2**53}))
