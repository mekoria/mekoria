"""Exports that follow the spec, the limits, and what the validator reads."""

import json
import os
import random
import shutil
import socket
import time

import pytest
from bag_writer import json_file, seal, sha512, write, write_inventory
from golden_bag import GOLDEN_BAG
from honest_cell import DAY, HOUR, HonestCell
from spec_support import RECORD_TYPES, SCHEMAS, SPEC
from spec_tables import named_rows, table_references
from test_validate_faults import change_lines

from mekoria import schema
from mekoria.cli import main
from mekoria.export import Export
from mekoria.rules import REFERENCES
from mekoria.validate import CHECKS, NOTES, Limits, UnsupportedVersion, validate
from mekoria.validate.report import MOST, Recorder


def names(findings) -> set[str]:
    return {finding.name for finding in findings}


# The validator and the spec


def test_checks_and_notes_are_those_of_the_spec():
    assert list(CHECKS) == [row[0].strip("`") for row in named_rows("Check")]
    assert list(NOTES) == [row[0].strip("`") for row in named_rows("Note")]


def test_references_are_those_of_the_spec():
    ours = {
        f"{owner}.{path}": set(types)
        for owner, fields in REFERENCES.items()
        for path, types in fields.items()
    }

    assert ours == table_references()


def test_packaged_schemas_are_copies_of_the_spec():
    packaged = schema.load("manifest.schema.json")
    assert packaged == SCHEMAS["manifest.schema.json"]
    assert schema.context() == (SPEC / "context.jsonld").read_bytes()
    assert list(schema.RECORD_TYPES) == RECORD_TYPES
    directory = os.path.dirname(schema.__file__)
    copies = {name for name in os.listdir(directory) if name.endswith(".json")}
    assert copies == {path.name for path in (SPEC / "schema").glob("*.json")}
    for name in copies:
        with open(os.path.join(directory, name), "rb") as file:
            assert file.read() == (SPEC / "schema" / name).read_bytes(), name


# Exports that follow the spec


def test_golden_bag_is_valid():
    report = validate([GOLDEN_BAG])

    assert report.failed == []
    assert report.not_made == []
    assert report.result == "valid"
    assert names(report.notes) == {
        "content-destroyed",
        "content-fingerprint",
        "content-external",
        "ocfl-warning",
    }


def is_public(record: dict) -> bool:
    return record["labels"].get("confidentiality") != "restricted"


def history(directory, seed: int):
    """Return the exports of a cell that did random things by the rules."""
    rng = random.Random(seed)
    cell = HonestCell(directory, seed)
    source = cell.source()
    people = [cell.person(source, f"{name}@example.com") for name in "ab"]
    documents, versions, contents, edges, destroyed = [], [], [], [], set()
    later = set()
    """The Versions that an `embedded` Event targets."""
    latest = {True: None, False: None}
    """The last export of a series, by whether the series has a filter."""
    exports = []

    def labels():
        found = {}
        if rng.random() < 0.3:
            found["confidentiality"] = "restricted"
        if rng.random() < 0.3:
            until = cell.clock + rng.randrange(3) * DAY
            found |= cell.retention(f"policy-{rng.randrange(10**9)}", until)
        if rng.random() < 0.2:
            found["x-number"] = rng.choice(
                [-0.0, 1e-7, 0.1, 2**53 - 1, [1.0, {"b": 5e-324}]]
            )
        return found

    def add():
        if not documents or rng.random() < 0.4:
            documents.append(cell.document(source, str(len(documents)), labels()))
        kind = rng.choice(["embedded"] * 3 + ["fingerprint", "referenced"])
        data = rng.choice([b"", b"a", b"b"])
        name = str(len(versions))
        document = rng.choice(documents)
        versions.append(cell.version(document, name, data, labels=labels(), kind=kind))
        contents.append(data)

    def embed():
        for version, data in zip(versions, contents, strict=True):
            id = version["id"]
            if version["content"]["kind"] != "embedded" and id not in later | destroyed:
                cell.embed(rng.choice(people), version, data, labels=labels())
                later.add(id)
                return

    def act():
        if versions:
            cell.event(rng.choice(people), rng.choice(versions), labels())

    def connect():
        if len(versions) > 1:
            pair = rng.sample(range(len(versions)), 2)
            if pair not in edges:
                edges.append(pair)
                cell.edge(*(versions[i] for i in pair))
        if versions:
            cell.decision(rng.choice(versions), rng.choice(people))

    def relabel():
        if versions:
            target = rng.choice(versions + documents)
            if rng.random() < 0.5:
                if is_public({"labels": cell.labels[target["id"]]}):
                    change = {"add": {"confidentiality": "restricted"}}
                else:
                    change = {"remove": ["confidentiality"]}
                cell.relabel(people[0], target, **change, labels=labels())
            elif "hold" in cell.labels[target["id"]]:
                cell.relabel(people[0], target, remove=["hold"], labels=labels())
            else:
                cell.relabel(people[0], target, {"hold": ["LH-1"]}, labels=labels())

    def destroy():
        for version in versions:
            embedded = version["content"]["kind"] == "embedded"
            embedded = embedded or version["id"] in later
            if embedded and version["id"] not in destroyed:
                if not cell.is_held(version):
                    retention = "retention" in cell.labels[version["id"]]
                    cell.destroy(people[1], version, retention, labels())
                    destroyed.add(version["id"])
                    return

    def export():
        filtered = rng.random() < 0.3
        before = latest[filtered] if rng.random() < 0.7 else None
        if rng.random() < 0.2 and before:
            before = rng.choice(before.series)  # A second export after one.
        keep = is_public if filtered else None
        content = before is None or before.manifest["scope"]["content"] == "included"
        latest[filtered] = cell.export(before, keep=keep, content=content)
        exports.append(latest[filtered])

    for _ in range(rng.randrange(8, 56)):
        # The clock can step back.
        cell.clock = max(0, cell.clock + rng.choice([0, 1, HOUR, DAY, -HOUR]))
        rng.choice([add, add, embed, act, connect, relabel, destroy, export])()
    export()
    return exports


@pytest.mark.parametrize("seed", range(40))
def test_exports_that_follow_the_rules_never_fail(seed, tmp_path):
    exports = history(tmp_path, seed)
    rng = random.Random(seed)
    chosen = [exports] + [
        rng.sample(exports, rng.randint(1, len(exports))) for _ in range(3)
    ]
    for some in chosen:
        report = validate([export.path for export in some])
        ids = {export.id for export in some}
        whole = all({one.id for one in export.series} <= ids for export in some)

        assert report.failed == []
        assert report.result == ("valid" if whole else "incomplete")


def test_a_copy_of_an_export_is_one_export(tmp_path):
    shutil.copytree(GOLDEN_BAG, tmp_path / "copy")

    assert validate([GOLDEN_BAG, tmp_path / "copy"]).result == "valid"


def test_a_bag_with_another_empty_directory_is_not_a_copy(tmp_path):
    shutil.copytree(GOLDEN_BAG, tmp_path / "other")
    (tmp_path / "other/data/ocfl/abcd").mkdir()
    both = [GOLDEN_BAG, tmp_path / "other"]

    for chosen in (both, both[::-1]):
        assert names(validate(chosen).failed) >= {"series-links"}


def test_a_bag_with_a_symbolic_link_is_not_a_copy(tmp_path):
    shutil.copytree(GOLDEN_BAG, tmp_path / "other")
    (tmp_path / "other/data/link").symlink_to("manifest.json")

    report = validate([GOLDEN_BAG, tmp_path / "other"])

    assert "series-links" in names(report.failed)


@pytest.mark.parametrize("is_destroyed", [False, True])
def test_content_is_not_blamed_for_a_record_that_cannot_be_read(is_destroyed, tmp_path):
    cell = HonestCell(tmp_path)
    source = cell.source()
    document = cell.document(source, "x")
    cell.version(document, "1", b"1")
    second = cell.version(document, "2", b"2")
    if is_destroyed:
        cell.destroy(cell.person(source, "a"), second)
    bag = cell.export().path
    if is_destroyed:
        # It must not be there, and only the record tells that.
        [directory] = bag.glob("data/ocfl/*/*/*/v2")
        (directory / "content").mkdir()
    path = bag / "data/records/version.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    write(path, "".join("{\n" if second["id"] in line else line for line in lines))
    seal(bag)

    report = validate([bag])

    assert "record-json" in names(report.failed)
    assert not any(name.startswith("ocfl-") for name in names(report.failed))
    skipped = {"ocfl-inventory", "ocfl-versions", "ocfl-state"}
    assert skipped <= names(report.not_made)


def test_an_object_with_more_than_nine_versions(tmp_path):
    cell = HonestCell(tmp_path)
    document = cell.document(cell.source(), "x")
    exports = []
    for number in range(1, 13):
        cell.version(document, str(number), str(number).encode())
        if number in (4, 9, 12):
            cell.clock += DAY
            exports.append(cell.export(exports[-1] if exports else None))

    assert validate([export.path for export in exports]).result == "valid"
    assert validate([cell.export().path]).result == "valid"


@pytest.mark.parametrize("line_end", ["\r\n", "\r"])
def test_tag_files_can_have_other_line_ends(line_end, tmp_path):
    bag = tmp_path / "bag"
    shutil.copytree(GOLDEN_BAG, bag)
    for name in ("bagit.txt", "bag-info.txt", "manifest-sha512.txt"):
        data = (bag / name).read_bytes()
        (bag / name).write_bytes(data.replace(b"\n", line_end.encode()))
    write_tag_manifest(bag, line_end)

    assert validate([bag]).result == "valid"


def write_tag_manifest(bag, line_end: str = "\n") -> None:
    tags = ("bag-info.txt", "bagit.txt", "manifest-sha512.txt")
    lines = (f"{sha512((bag / name).read_bytes())}  {name}" for name in tags)
    write(bag / "tagmanifest-sha512.txt", "".join(line + line_end for line in lines))


@pytest.mark.parametrize("name", ["bagit.txt", "bag-info.txt", "manifest-sha512.txt"])
def test_a_tag_file_cannot_start_with_a_byte_order_mark(name, tmp_path):
    bag = tmp_path / "bag"
    shutil.copytree(GOLDEN_BAG, bag)
    (bag / name).write_bytes(b"\xef\xbb\xbf" + (bag / name).read_bytes())
    write_tag_manifest(bag)

    [finding] = validate([bag]).failed
    assert (finding.name, finding.where) == ("bag-valid", name)
    assert "byte order mark" in finding.message


def test_a_tag_manifest_that_cannot_be_read(tmp_path):
    bag = tmp_path / "bag"
    shutil.copytree(GOLDEN_BAG, bag)
    write(bag / "tagmanifest-sha512.txt", "x\n")

    report = validate([bag])

    assert names(report.failed) == {"bag-valid"}
    assert {"bag-files", "bag-checksum"} <= names(report.not_made)


def test_exports_that_name_each_other(tmp_path):
    """The spec does not say which checks are made on such a loop."""
    cell = HonestCell(tmp_path)
    first = cell.export()
    second = cell.export(first)
    scope = {"range": "incremental", "previous_export_id": second.id}
    change_manifest(first.path, scope=first.manifest["scope"] | scope)
    # The third one leads to the loop and is not in it.
    third = cell.export(second)
    paths = [first.path, second.path, third.path]

    for chosen in (paths, paths[::-1]):
        found = [f for f in validate(chosen).failed if f.name == "series-links"]
        assert {finding.export for finding in found} == set(map(str, paths[:2]))


@pytest.mark.parametrize("keep", [None, lambda record: True])
def test_a_run_that_is_not_whole_says_what_is_missing(keep, tmp_path):
    cell = HonestCell(tmp_path)
    source = cell.source()
    first = cell.export(keep=keep)
    cell.clock += DAY
    cell.document(source, "x")

    report = validate([cell.export(first, keep=keep).path])

    assert report.result == "incomplete"
    missing = {"tree-base", "series-time", "record-id-unique"}
    missing |= {"reference-type", "reference-order"}
    missing.add("filter-parent" if keep else "reference-found")
    assert missing <= names(report.not_made)
    assert all(first.id in skipped.reason for skipped in report.not_made)


@pytest.mark.parametrize("keep", [None, lambda record: True])
def test_a_manifest_can_name_the_last_record_before_the_export(keep, tmp_path):
    cell = HonestCell(tmp_path)
    export = cell.export(keep=keep, actor=cell.person(cell.source(), "a"))

    assert validate([export.path]).result == "valid"


def test_a_cell_can_delete_the_key_and_then_the_bytes(tmp_path):
    cell = HonestCell(tmp_path)
    source = cell.source()
    person = cell.person(source, "a")
    labels = cell.retention("p", DAY)
    version = cell.version(cell.document(source, "x"), "1", labels=labels)
    for method in ("key_deleted", "content_purged"):
        cell.destroy(person, version, retention=True, method=method)

    assert validate([cell.export().path]).result == "valid"


def test_two_rules_make_two_edges(tmp_path):
    cell = HonestCell(tmp_path)
    document = cell.document(cell.source(), "x")
    first, second = (cell.version(document, number) for number in "12")
    edges = [cell.edge(second, first, rule) for rule in ("order", "names")]

    assert edges[0]["id"] != edges[1]["id"]
    assert validate([cell.export().path]).result == "valid"


# The checks that follow the records in their order.
ORDER_CHECKS = {
    *("relabel-target", "embed-target", "tombstone-target", "tombstone-hold"),
    *("tombstone-policy", "tombstone-early", "reference-order"),
}


def remove_the_tree(bag):
    (bag / "data/tree.jsonl").unlink()
    seal(bag)


def write_a_tree_line_over_the_limit(bag):
    write(bag / "data/tree.jsonl", "x" * 5_001)
    seal(bag)


def write_a_tree_line_that_is_not_json(bag):
    write(bag / "data/tree.jsonl", "{\n")
    seal(bag)


def repeat_a_seq(bag):
    change_lines(bag, "records/document.jsonl", lambda lines: lines[0].update(seq=0))


def change_a_salt(bag):
    salt = "0" * 64
    change_lines(bag, "records/person.jsonl", lambda lines: lines[0].update(salt=salt))


def spoil_a_record(bag):
    change_lines(bag, "records/person.jsonl", lambda lines: lines[0].update(x=1))


@pytest.mark.parametrize(
    ("spoil", "failed", "not_made"),
    [
        (remove_the_tree, {"bag-files"}, {"tree-schema", "tree-lines", "tree-root"}),
        (
            write_a_tree_line_over_the_limit,
            set(),
            {"tree-schema", "tree-lines", "tree-root"},
        ),
        (
            write_a_tree_line_that_is_not_json,
            {"tree-schema"},
            {"tree-lines", "tree-root"},
        ),
        (
            repeat_a_seq,
            {"tree-seq", "tree-omitted"},
            {"tree-lines", "tree-root", "tree-time", *ORDER_CHECKS},
        ),
        (change_a_salt, {"tree-root"}, set()),
        (
            spoil_a_record,
            {"record-schema"},
            {
                *("record-cell", "record-time", "record-id-unique", "id-version"),
                *("id-name", "version-pointer", "version-numbers", "edge-ends"),
                *("reference-found", "reference-type", "filter-parent"),
                *("tree-seq", "tree-omitted", "tree-lines", "tree-root"),
                *("tree-time", "relabel-names", "tombstone-time", *ORDER_CHECKS),
                *("content-missing", "content-corrupt", "cell-destroyed"),
            },
        ),
    ],
)
def test_each_check_that_is_not_made_is_reported(spoil, failed, not_made, tmp_path):
    cell = HonestCell(tmp_path)
    source = cell.source()
    document = cell.document(source, "x")
    cell.event(cell.person(source, "a"), cell.version(document, "1"))
    good, bad = (cell.export(content=False).path for _ in range(2))
    spoil(bad)
    limits = Limits(json_bytes=5_000)

    report = validate([bad], limits=limits)
    assert names(report.failed) == failed
    assert names(report.not_made) == not_made

    # With another run of the cell, so are the checks that compare the runs.
    more = {"cell-tree", "cell-checkpoint", "cell-filter-kept"}
    if spoil is spoil_a_record:
        more.add("cell-record")
    for paths in ([good, bad], [bad, good]):
        report = validate(paths, limits=limits)
        assert names(report.not_made) == not_made | more
        assert {one.export for one in report.not_made} == {str(bad)}


def test_the_references_of_a_record_that_cannot_be_read_are_not_checked(tmp_path):
    """No other record names it, so only the record itself is not checked."""
    cell = HonestCell(tmp_path)
    cell.source()
    bag = cell.export().path
    change_lines(bag, "records/source.jsonl", lambda lines: lines[0].update(x=1))

    report = validate([bag])

    assert names(report.failed) == {"record-schema"}
    checks = {"reference-found", "reference-type", "reference-order", "filter-parent"}
    assert checks <= names(report.not_made)


def test_whole_numbers_can_be_written_with_a_fraction(tmp_path):
    """JSON has one kind of number, so 5.0 is the integer 5."""
    cell = HonestCell(tmp_path)
    source = cell.source()
    for number in range(4):
        cell.document(source, str(number))
    first = cell.export(keep=lambda record: record["seq"] < 3)
    cell.clock += DAY
    cell.document(source, "new")
    paths = [first.path, cell.export(first, keep=lambda record: True).path]

    def change(value):
        for name, member in value.items():
            if isinstance(member, dict):
                change(member)
            elif type(member) is int:
                value[name] = float(member)

    for path in paths:
        change_lines(path, "tree.jsonl", lambda lines: [*map(change, lines)])
        manifest = path / "data/manifest.json"
        value = json.loads(manifest.read_bytes())
        change(value)
        assert "5.0" in json_file(value)
        write(manifest, json_file(value))
        seal(path)

    checkpoint = Export(paths[0]).manifest.checkpoint().to_dict()
    checkpoint["size"] = float(checkpoint["size"])
    assert validate(paths, checkpoints=[checkpoint]).result == "valid"


# The notes on the record tree


def test_a_note_on_runs_whose_roots_cannot_be_compared(tmp_path):
    """The cell changes a record between two exports, and a filter hides it."""
    cell = HonestCell(tmp_path)
    source = cell.source()
    for number in range(5):
        cell.document(source, str(number))
    first = cell.export(content=False)
    cell.records[next(reversed(cell.records))]["salt"] = "0" * 64
    cell.clock += DAY
    for number in range(5, 10):
        cell.document(source, str(number))
    # One hash for records 4 to 7, and the first export ends with record 5.
    hidden = cell.export(keep=lambda record: record["seq"] < 4)
    shown = cell.export(keep=lambda record: record["seq"] < 5)

    for paths in ([first.path, hidden.path], [hidden.path, first.path]):
        report = validate(paths)
        assert report.result == "valid"
        [note] = [one for one in report.notes if one.name == "cell-not-compared"]
        assert (note.export, note.where) == (str(hidden.path), "data/manifest.json")
        assert "the first 6 records" in note.message and first.id in note.message

    # The other filter keeps record 4, so the hash of record 5 is there.
    report = validate([first.path, shown.path])
    assert names(report.failed) == {"cell-checkpoint", "cell-tree"}
    assert "cell-not-compared" not in names(report.notes)

    # A run whose own tree is wrong is not compared at all, and the report says so.
    manifest = json.loads((hidden.path / "data/manifest.json").read_bytes())
    tree = manifest["tree"] | {"root": first.manifest["tree"]["root"]}
    change_manifest(hidden.path, tree=tree)
    report = validate([first.path, hidden.path])
    assert names(report.failed) == {"tree-root"}
    assert "cell-checkpoint" in names(report.not_made)
    assert "cell-not-compared" not in names(report.notes)


def test_one_note_for_each_run_that_cannot_be_compared(tmp_path):
    cell = HonestCell(tmp_path)
    source = cell.source()
    exports = []
    for number in range(7):
        cell.document(source, str(number))
        for _ in range(2 if number == 5 else 1):
            exports.append(cell.export(keep=lambda record: record["seq"] < 1))
        cell.clock += DAY

    report = validate([export.path for export in exports])

    assert report.result == "valid"
    assert [one.manifest["tree"]["size"] for one in exports] == [2, 3, 4, 5, 6, 7, 7, 8]
    found = [one for one in report.notes if one.name == "cell-not-compared"]
    assert [one.export for one in found] == [str(one.path) for one in exports[2:]]
    # With 4 records, it has the hash of 2 and 3, so it gives no root for 3 records.
    message = "it does not give the root of the first {} records, to compare it with "
    assert found[0].message == message.format(3) + f"export {exports[1].id}"
    # With 6 records, it has that of 4 and 5 too, so it gives none for 3 or 5.
    one = f"export {exports[3].id}, and none to compare with 1 other export"
    assert found[2].message == message.format(5) + one
    # With 8 records, it has that of 4 to 7, so it gives none for 3, 5, 6 or 7. Two
    # exports have 7.
    many = f"export {exports[5].id}, and none to compare with 4 other exports"
    assert found[-1].message == message.format(7) + many


def test_a_note_on_a_run_of_two_exports(tmp_path):
    """The cell changes a record that only the second export of a run has."""
    cell = HonestCell(tmp_path)
    for number in range(3):
        cell.source(str(number))
    first = cell.export()
    cell.clock += DAY
    for number in range(3, 5):
        cell.source(str(number))
    second = cell.export(first)
    cell.records[next(reversed(cell.records))]["salt"] = "0" * 64
    cell.clock += DAY
    for number in range(5, 8):
        cell.source(str(number))
    # It has the hashes of 0 to 3 and of 4 and 5, so it gives no root for 3 or 5
    # records. Only the one for 5 is that of a whole run.
    hidden = cell.export(keep=lambda record: record["seq"] == 7)

    report = validate([first.path, second.path, hidden.path])

    assert report.result == "valid"
    [note] = [one for one in report.notes if one.name == "cell-not-compared"]
    assert note.export == str(hidden.path)
    end = f"the first 5 records, to compare it with export {second.id}"
    assert note.message.endswith(end)


def test_no_note_if_any_export_of_the_run_gives_the_root(tmp_path):
    cell = HonestCell(tmp_path)
    # There is nothing to compare with an export of no records.
    paths = [cell.export().path]
    for number in range(6):
        cell.source(str(number))
        cell.clock += DAY
        if number == 2:
            paths.append(cell.export().path)
        if number == 3:
            first = cell.export()
    second = cell.export(first)
    # It has one hash for the first 4 records. Only the export before it has the
    # records that give the root for 3.
    lines = (second.path / "data/tree.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["count"] for line in lines] == [4]

    report = validate([*paths, first.path, second.path])

    assert report.result == "valid"
    assert "cell-not-compared" not in names(report.notes)


def test_the_most_that_a_path_and_bag_info_allow(tmp_path):
    cell = HonestCell(tmp_path)
    cell.version(cell.document(cell.source(), "x"), "1", path="é" * 125 + ".text")
    bag = cell.export().path
    info = (bag / "bag-info.txt").read_text(encoding="utf-8")
    # BagIt ignores the case of the labels it defines, and allows long values.
    info = info.replace("Bagging-Date", "BAGGING-date") + "Note: a\n  b\n\tc\n"
    write(bag / "bag-info.txt", info)
    seal(bag)

    assert validate([bag]).result == "valid"


# What the validator refuses


def test_no_export_gives_no_result():
    with pytest.raises(ValueError, match="no export"):
        validate([])
    with pytest.raises(TypeError, match="not a list"):
        validate(str(GOLDEN_BAG))


def change_manifest(bag, **members) -> None:
    path = bag / "data" / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    write(path, json_file(manifest | members))
    seal(bag)


def test_another_spec_version_gives_no_result(tmp_path):
    shutil.copytree(GOLDEN_BAG, tmp_path / "bag")
    change_manifest(tmp_path / "bag", spec_version="0.2", other="member")

    with pytest.raises(UnsupportedVersion, match=r"0\.2"):
        validate([tmp_path / "bag"])


def test_a_limit_is_reported_and_is_not_an_error():
    report = validate([GOLDEN_BAG], limits=Limits(json_bytes=500))

    assert report.failed == []
    assert report.result == "incomplete"
    assert any("500 bytes" in skipped.reason for skipped in report.not_made)


def test_deep_json_reaches_a_limit(tmp_path):
    shutil.copytree(GOLDEN_BAG, tmp_path / "bag")
    write(tmp_path / "bag/data/records/edge.jsonl", "[" * 100_000 + "\n")
    seal(tmp_path / "bag")

    assert "record-schema" in names(validate([tmp_path / "bag"]).not_made)


@pytest.mark.parametrize(
    ("name", "limits"),
    [
        ("bag-info.txt", Limits(info_bytes=100)),
        ("manifest-sha512.txt", Limits(line_length=140)),
    ],
)
def test_a_limit_on_a_tag_file(name, limits):
    report = validate([GOLDEN_BAG], limits=limits)

    assert report.failed == []
    assert any(
        skipped.name == "bag-valid" and name in skipped.reason
        for skipped in report.not_made
    )


def test_a_line_as_long_as_the_limit_is_read():
    text = (GOLDEN_BAG / "manifest-sha512.txt").read_text(encoding="utf-8")
    longest = max(map(len, text.splitlines()))

    assert validate([GOLDEN_BAG], limits=Limits(line_length=longest)).result == "valid"
    report = validate([GOLDEN_BAG], limits=Limits(line_length=longest - 1))
    assert report.result == "incomplete"


def test_a_long_label_is_not_repeated_in_the_report(tmp_path):
    cell = HonestCell(tmp_path)
    source = cell.source()
    labels = cell.retention("p" * 100_000)
    version = cell.version(cell.document(source, "x"), "1", labels=labels)
    tombstone = cell.destroy(cell.person(source, "a"), version, retention=True)
    tombstone["policy"]["reference"] = "other"

    report = validate([cell.export().path])

    assert names(report.failed) == {"tombstone-policy"}
    assert all(len(finding.message) < 200 for finding in report.failed)


def test_hostile_files_do_not_take_long(tmp_path):
    """Each of these took the first version of the validator 10 seconds or more."""
    cell = HonestCell(tmp_path)
    document = cell.document(cell.source(), "x")
    cell.version(document, "1")
    bag = cell.export().path
    with (bag / "bag-info.txt").open("a", encoding="utf-8") as file:
        file.write("Note: x\n" + " a\n" * 340_000)
    deep = [f"v1/content/{number}/" + "a/" * 16_000 + "b" for number in range(8)]
    [path] = bag.glob("data/ocfl/*/*/*/inventory.json")
    inventory = json.loads(path.read_text(encoding="utf-8"))
    inventory["manifest"]["0" * 128] = deep
    write_inventory(path.parent, inventory)
    seal(bag)
    start = time.process_time()

    report = validate([bag])

    assert time.process_time() - start < 5
    assert "ocfl-valid" in names(report.failed)


def test_a_report_lists_a_limited_number_of_failures(tmp_path):
    bag = HonestCell(tmp_path).export().path
    write(bag / "data/records/edge.jsonl", "\n" * (MOST + 5))
    seal(bag)

    report = validate([bag])

    found = [finding for finding in report.failed if finding.name == "record-json"]
    assert len(found) == MOST
    assert found[-1].where == f"data/records/edge.jsonl:{MOST}"
    assert "record-json" in names(report.not_made)


def test_the_same_failure_again_does_not_count_to_the_limit():
    recorder = Recorder()
    for _ in range(2):
        for number in range(MOST):
            recorder.fail("record-json", "export", str(number), "message")
    assert recorder.report([]).not_made == []

    recorder.fail("record-json", "export", "another", "message")
    report = recorder.report([])
    assert len(report.failed) == MOST
    assert names(report.not_made) == {"record-json"}


def test_nothing_outside_the_bag_is_read(tmp_path, monkeypatch):
    bag = tmp_path / "bag"
    shutil.copytree(GOLDEN_BAG, bag)
    secret = tmp_path / "secret.txt"
    write(secret, "secret")
    (bag / "data/link.txt").symlink_to(secret)
    (bag / "data/linked").symlink_to(tmp_path)
    digest = "0" * 128
    with (bag / "manifest-sha512.txt").open("a", encoding="utf-8") as file:
        for name in ("../secret.txt", "data/../../secret.txt", str(secret)):
            file.write(f"{digest}  {name}\n")
        file.write(f"{digest}  data/link.txt\n{digest}  data/linked/secret.txt\n")
    opened = []
    real_open = os.open

    def spy(path, *args, **kwargs):
        opened.append(os.path.realpath(path))
        return real_open(path, *args, **kwargs)

    import builtins
    import io

    real_io = io.open

    def spy_io(path, *args, **kwargs):
        if not isinstance(path, int):
            opened.append(os.path.realpath(path))
        return real_io(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", spy)
        patch.setattr(io, "open", spy_io)
        patch.setattr(builtins, "open", spy_io)
        report = validate([bag])

    assert {"bag-valid", "bag-files"} <= names(report.failed)
    assert any(path.startswith(os.path.realpath(bag)) for path in opened)
    assert os.path.realpath(secret) not in opened


def test_no_connection_is_opened(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("the validator opened a connection")

    monkeypatch.setattr(socket, "socket", refuse)

    assert validate([GOLDEN_BAG]).result == "valid"


# The command


def test_command_accepts_the_golden_bag(capsys):
    assert main(["validate", str(GOLDEN_BAG)]) == 0
    assert capsys.readouterr().out.startswith("Result: valid\n")


def test_command_fails_for_an_invalid_export(tmp_path, capsys):
    shutil.copytree(GOLDEN_BAG, tmp_path / "bag")
    write(tmp_path / "bag/data/notes.txt", "x")

    assert main(["validate", str(tmp_path / "bag")]) == 1
    out = capsys.readouterr().out
    assert out.startswith("Result: invalid\n")
    assert "bag-files" in out
    assert "data/notes.txt" in out


def test_command_prints_ten_findings_or_all(tmp_path, capsys):
    shutil.copytree(GOLDEN_BAG, tmp_path / "bag")
    for number in range(12):
        write(tmp_path / f"bag/data/notes-{number}.txt", "x")

    for options, shown in (([], 10), (["--all"], 12)):
        assert main(["validate", *options, str(tmp_path / "bag")]) == 1
        out = capsys.readouterr().out.split("  bag-files (12)\n")[1]
        assert out.count("data/notes-") == shown
        assert ("    and 2 more. Use --all to see them.\n" in out) == (shown == 10)


def test_command_tells_incomplete_apart(tmp_path, capsys):
    cell = HonestCell(tmp_path)
    cell.source()
    second = cell.export(cell.export())

    assert main(["validate", str(second.path)]) == 3
    assert "the run is not whole" in capsys.readouterr().out


def test_command_prints_the_report_as_json(capsys):
    assert main(["validate", "--json", str(GOLDEN_BAG)]) == 0
    report = json.loads(capsys.readouterr().out)

    assert report["result"] == "valid"
    assert report["failed"] == report["not_made"] == []
    assert report["exports"][0]["range"] == "full"


@pytest.mark.skipif(os.name == "nt", reason="Windows has no such names")
def test_command_escapes_control_characters(tmp_path, capsys):
    shutil.copytree(GOLDEN_BAG, tmp_path / "bag")
    write(tmp_path / "bag/data/\x1b[2J.txt", "x")

    assert main(["validate", str(tmp_path / "bag")]) == 1
    out = capsys.readouterr().out
    assert "\x1b" not in out
    assert "\\x1b[2J.txt" in out


@pytest.mark.parametrize(
    "arguments",
    [
        ["does-not-exist"],
        [__file__],
        [str(GOLDEN_BAG), "--checkpoint", "does-not-exist"],
        [str(GOLDEN_BAG), "--checkpoint", __file__],
    ],
)
def test_command_says_when_there_is_no_result(arguments, capsys):
    assert main(["validate", *arguments]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("mekoria validate: ")


def test_command_gives_no_result_for_another_spec_version(tmp_path, capsys):
    shutil.copytree(GOLDEN_BAG, tmp_path / "bag")
    change_manifest(tmp_path / "bag", spec_version="0.2")

    assert main(["validate", str(tmp_path / "bag")]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("mekoria validate: ")
    assert "0.2" in captured.err
