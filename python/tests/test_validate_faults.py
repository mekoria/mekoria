"""One fault at a time, and the checks that must find it.

Each fault starts from exports that are valid, which test_the_scene_is_valid
shows. A test fails if another check reports the fault too, or instead.
"""

import copy
import json
import re
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from bag_writer import json_file, json_line, seal, sha512, write, write_inventory
from fault_places import PLACES
from honest_cell import DAY, HonestCell, timestamp
from spec_support import DIGEST, RECORD_TYPES, leaf_hash, tree_lines, tree_root

from mekoria.validate import CHECKS, Limits, validate

FAULTS = []
OCFL_CHECKS = {name for name in CHECKS if name.startswith("ocfl-")}


def fault(*checks: str):
    """Register a function that makes exports with a fault."""

    def register(function):
        FAULTS.append(pytest.param(function, set(checks), id=function.__name__))
        return function

    return register


def scene(directory: Path) -> SimpleNamespace:
    """Two Documents with a Version each, and a series of two exports to come."""
    cell = HonestCell(directory)
    source = cell.source()
    tanaka = cell.person(source, "tanaka@example.com")
    sato = cell.person(source, "sato@example.com")
    quote = cell.document(source, "quote")
    prices = cell.document(source, "prices")
    policy = cell.retention("lists-30d", 5 * DAY)
    quote_1 = cell.version(quote, "1", b"quote 1")
    prices_1 = cell.version(prices, "1", b"prices 1", labels=policy)
    cell.event(tanaka, quote_1)
    return SimpleNamespace(**{k: v for k, v in locals().items() if k != "directory"})


def later(s: SimpleNamespace) -> None:
    """Add a day's records: a Version, an Edge, a Decision and an Event."""
    s.cell.clock += DAY
    s.quote_2 = s.cell.version(s.quote, "2", b"quote 2")
    s.edge = s.cell.edge(s.quote_2, s.quote_1)
    s.decision = s.cell.decision(s.quote_2, s.sato)
    s.sent = s.cell.event(s.sato, s.quote_2)


def series(s: SimpleNamespace, change=lambda: None) -> list[Path]:
    """Write two exports. change runs before the second one."""
    first = s.cell.export(actor=s.tanaka)
    later(s)
    change()
    return [first.path, s.cell.export(first).path]


def change_json(export: Path, name: str, change) -> None:
    path = export / name
    value = json.loads(path.read_text(encoding="utf-8"))
    change(value)
    write(path, json_file(value))
    seal(export)


def change_manifest(export: Path, change) -> None:
    change_json(export, "data/manifest.json", change)


def change_lines(export: Path, name: str, change) -> None:
    """Change the list of values in a JSON Lines file of data/."""
    path = export / "data" / name
    lines = [json.loads(line) for line in path.read_bytes().splitlines()]
    change(lines)
    write(path, "".join(map(json_line, lines)))
    seal(export)


def change_file(export: Path, name: str, change) -> None:
    path = export / name
    write(path, change(path.read_bytes()))
    seal(export)


def records_of(export: Path) -> list[dict]:
    """Return the records in the files of an export, in the order of seq."""
    files = (export / f"data/records/{name}.jsonl" for name in RECORD_TYPES)
    found = [json.loads(line) for file in files for line in file.open("rb")]
    return sorted(found, key=lambda record: record["seq"])


def drop(export: Path, *records: dict) -> None:
    """Remove records from the files of an export, and from its counts."""
    for record in records:

        def change(lines, id=record["id"]):
            lines[:] = [line for line in lines if line["id"] != id]

        def count(manifest, name=record["type"]):
            manifest["record_counts"][name] -= 1

        change_lines(export, f"records/{record['type']}.jsonl", change)
        change_manifest(export, count)


def leave_out(s: SimpleNamespace, export: Path, *records: dict) -> None:
    """Make an export the one whose filter leaves out these records too."""
    drop(export, *records)
    tree = json.loads((export / "data/manifest.json").read_bytes())["tree"]
    leaves = [leaf_hash(one) for one in s.cell.records.values()][: tree["size"]]
    held = {record["seq"] for record in records_of(export)}

    def change(lines):
        lines[:] = tree_lines(leaves, tree["base"], held)

    change_lines(export, "tree.jsonl", change)


def object_of(export: Path, document: dict) -> Path:
    name = document["id"]
    return export / "data/ocfl" / name[:4] / name[4:8] / name


def change_inventories(export: Path, document: dict, change) -> None:
    """Change the inventory of an object, and the copies in its versions."""
    directory = object_of(export, document)
    for path in sorted(directory.rglob("inventory.json")):
        inventory = json.loads(path.read_text(encoding="utf-8"))
        change(inventory)
        write_inventory(path.parent, inventory)
    seal(export)


def test_the_scene_is_valid(tmp_path):
    report = validate(series(scene(tmp_path)))

    assert report.failed == []
    assert report.result == "valid"


# The bag


@fault("bag-valid", "bag-files")
def no_bag_declaration(s):
    paths = series(s)
    (paths[0] / "bagit.txt").unlink()
    return paths


@fault("bag-valid", "bag-files")
def no_payload_manifest(s):
    paths = series(s)
    (paths[0] / "manifest-sha512.txt").unlink()
    return paths


@fault("bag-valid")
def payload_file_in_no_manifest(s):
    paths = series(s)
    path = paths[0] / "manifest-sha512.txt"
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    kept = [line for line in lines if not line.endswith("  data/tree.jsonl\n")]
    assert len(kept) == len(lines) - 1
    write(path, "".join(kept))
    names = ("bag-info.txt", "bagit.txt", "manifest-sha512.txt")
    write_tag_manifest(paths[0], names)
    return paths


def write_tag_manifest(export: Path, names) -> None:
    text = "".join(f"{sha512((export / n).read_bytes())}  {n}\n" for n in names)
    write(export / "tagmanifest-sha512.txt", text)


@fault("bag-checksum")
def changed_tag_file(s):
    paths = series(s)
    with (paths[0] / "bag-info.txt").open("a", encoding="utf-8") as file:
        file.write("Contact-Name: 田中\n")
    return paths


@fault("bag-checksum", "content-corrupt", "ocfl-valid")
def changed_content(s):
    paths = series(s)
    write(object_of(paths[0], s.quote) / "v1/content/見積書.txt", b"QUOTE 1")
    return paths


@fault("bag-files")
def tag_manifest_leaves_out_bag_info(s):
    paths = series(s)
    write_tag_manifest(paths[0], ("bagit.txt", "manifest-sha512.txt"))
    return paths


@fault("bag-files")
def other_file_in_data(s):
    paths = series(s)
    write(paths[0] / "data/notes.txt", "x")
    seal(paths[0])
    return paths


@fault("bag-files")
def fetch_file(s):
    paths = series(s)
    write(paths[0] / "fetch.txt", "")
    return paths


@fault("bag-files")
def symbolic_link(s):
    paths = series(s)
    (paths[0] / "data/records/link.jsonl").symlink_to("version.jsonl")
    return paths


@fault("bag-context")
def context_with_other_line_ends(s):
    paths = series(s)
    change_file(
        paths[0], "data/context.jsonld", lambda data: data.replace(b"\n", b"\r\n")
    )
    return paths


@fault("bag-info")
def bag_info_disagrees(s):
    paths = series(s)
    change_file(
        paths[0], "bag-info.txt", lambda data: data.replace(b"Scope: full", b"Scope: x")
    )
    return paths


@fault("bag-info")
def bag_info_repeats_a_label(s):
    paths = series(s)
    line = b"Mekoria-Spec-Version: 0.2\n"
    change_file(paths[0], "bag-info.txt", lambda data: data + line)
    return paths


@fault("bag-info")
def bag_info_with_a_value_on_two_lines(s):
    """The line break is part of the value (RFC 8493, section 2.2.2)."""
    path = s.cell.export(keep=lambda record: True).path
    change_file(
        path,
        "bag-info.txt",
        lambda data: data.replace(b"full, filtered", b"full,\n filtered"),
    )
    return [path]


@fault("bag-info")
def bag_info_label_in_lowercase(s):
    paths = series(s)
    change_file(
        paths[0],
        "bag-info.txt",
        lambda data: data.replace(b"Mekoria-Cell-Id", b"mekoria-cell-id"),
    )
    return paths


def change_tag_file(export: Path, name: str, old: str, new: str) -> None:
    """Change a tag file that seal would write again."""
    path = export / name
    text = path.read_text(encoding="utf-8")
    assert text.count(old) == 1
    write(path, text.replace(old, new))
    write_tag_manifest(export, ("bag-info.txt", "bagit.txt", "manifest-sha512.txt"))


@fault("bag-valid")
def payload_oxum_is_wrong(s):
    paths = series(s)
    change_tag_file(paths[0], "bag-info.txt", "Payload-Oxum: ", "Payload-Oxum: 1")
    return paths


@fault("bag-files")
def other_file_with_a_percent_sign(s):
    """BagIt writes % as %25 in a manifest, so only the file itself is wrong."""
    paths = series(s)
    write(paths[0] / "data/50%.txt", "x")
    seal(paths[0])
    change_tag_file(paths[0], "manifest-sha512.txt", "data/50%", "data/50%25")
    return paths


@fault("bag-valid")
def tag_manifest_lists_itself(s):
    paths = series(s)
    with (paths[0] / "tagmanifest-sha512.txt").open("a", encoding="utf-8") as file:
        file.write(f"{'0' * 128}  tagmanifest-sha512.txt\n")
    return paths


# The manifest and the records


@fault("manifest-schema")
def manifest_with_another_member(s):
    path = s.cell.export().path
    change_manifest(path, lambda manifest: manifest.update(note="x"))
    return [path]


@fault("manifest-schema")
def manifest_time_that_does_not_exist(s):
    path = s.cell.export().path
    wrong = "2026-11-31T09:00:00+09:00"
    change_manifest(path, lambda manifest: manifest.update(created_at=wrong))
    return [path]


@fault("manifest-schema")
def manifest_repeats_a_name(s):
    path = s.cell.export().path
    change_file(
        path,
        "data/manifest.json",
        lambda data: data.replace(b"{", b'{"spec_version": "0.2",', 1),
    )
    return [path]


@fault("record-json")
def byte_order_mark(s):
    paths = series(s)
    change_file(
        paths[0], "data/records/source.jsonl", lambda data: b"\xef\xbb\xbf" + data
    )
    return paths


@fault("record-json")
def no_line_feed_at_the_end(s):
    paths = series(s)
    change_file(paths[0], "data/records/source.jsonl", lambda data: data[:-1])
    return paths


@fault("record-json")
def blank_line(s):
    paths = series(s)
    change_file(paths[0], "data/records/source.jsonl", lambda data: data + b"\n")
    return paths


@fault("record-json")
def carriage_return(s):
    paths = series(s)
    change_file(
        paths[0],
        "data/records/source.jsonl",
        lambda data: data.replace(b"\n", b"\r\n"),
    )
    return paths


@fault("record-schema")
def record_without_a_member(s):
    paths = series(s)
    change_lines(paths[1], "records/decision.jsonl", lambda r: r[0].pop("statement"))
    return paths


@fault("record-schema")
def record_time_that_does_not_exist(s):
    paths = series(s)
    wrong = "2026-02-29T09:00:00+09:00"
    change_lines(
        paths[1],
        "records/decision.jsonl",
        lambda records: records[0].update(occurred_at=wrong),
    )
    return paths


@fault("record-count")
def count_is_wrong(s):
    paths = series(s)

    def change(manifest):
        manifest["record_counts"]["decision"] += 1

    change_manifest(paths[1], change)
    return paths


@fault("record-cell")
def record_of_another_cell(s):
    other = s.cell.uuid7()
    return series(s, lambda: s.decision.update(cell_id=other))


def write_again(s, record: dict) -> None:
    """Write a record at the next position."""
    s.cell.records["again"] = record | {"seq": len(s.cell.records)}


@fault("record-id-unique")
def record_twice_in_an_export(s):
    return series(s, lambda: write_again(s, s.decision))


@fault("record-id-unique", "tree-seq", "record-count")
def record_line_twice_in_a_file(s):
    paths = series(s)
    change_lines(paths[1], "records/decision.jsonl", lambda r: r.append(r[0]))
    return paths


@fault("record-id-unique")
def record_again_in_a_later_export(s):
    return series(s, lambda: write_again(s, s.tanaka))


@fault("id-version")
def cell_id_of_version_5(s):
    cell = HonestCell(s.cell.directory)
    cell.id = s.quote["id"]
    cell.source()
    return [cell.export().path]


@fault("id-version")
def event_from_a_source_with_version_7(s):
    s.cell.write(
        "event",
        s.cell.uuid7(),
        action="approved",
        actor_id=s.tanaka["id"],
        target_id=s.quote["id"],
        source_id=s.source["id"],
    )
    return [s.cell.export().path]


@fault("id-version")
def tombstone_for_a_deletion_request_with_version_5(s):
    s.cell.write(
        "tombstone",
        # The name of no record, because id-name does not apply.
        s.cell.uuid5(s.cell.id, "tombstone:REQ-1"),
        target_id=s.quote_1["id"],
        method="key_deleted",
        actor_id=s.tanaka["id"],
        policy={"kind": "deletion_request", "reference": "REQ-1"},
    )
    return [s.cell.export(content=False).path]


@fault("id-name")
def document_with_the_name_of_another(s):
    s.cell.write(
        "document",
        s.cell.uuid5(s.source["id"], "document:other"),
        source_id=s.source["id"],
        native_id="contract",
    )
    return [s.cell.export().path]


@fault("record-schema")
def pointer_with_an_ocfl_version(s):
    """A pointer had one in version 0.1 of the spec."""
    s.quote_1["content"]["version"] = "v1"
    return [s.cell.export(content=False).path]


@fault("record-schema")
def record_written_with_the_label_withdrawn(s):
    """Only a relabeled Event can set it (section 3.4)."""
    s.cell.decision(s.quote_1, s.sato)["labels"] = {"withdrawn": True}
    return [s.cell.export().path]


@fault("edge-ends")
def edge_to_itself(s):
    s.cell.edge(s.quote_1, s.quote_1)
    return [s.cell.export().path]


@fault("record-cell", "id-version")
def record_with_a_cell_id_of_version_5(s):
    return series(s, lambda: s.decision.update(cell_id=s.quote["id"]))


@fault("id-name")
def person_named_by_the_second_identifier(s):
    s.cell.write(
        "person",
        s.cell.uuid5(s.source["id"], "person:email:b@example.com"),
        display_name="伊藤",
        identifiers=[
            {"scheme": "email", "value": "a@example.com"},
            {"scheme": "email", "value": "b@example.com"},
        ],
        source_id=s.source["id"],
    )
    return [s.cell.export().path]


# References


@fault("reference-found")
def actor_that_does_not_exist(s):
    s.cell.event({"id": s.cell.uuid7()}, s.quote_1)
    return [s.cell.export().path]


@fault("reference-found", "reference-order")
def event_names_a_later_version(s):
    version_id = s.cell.uuid5(s.quote["id"], "version:2")
    s.cell.event(s.tanaka, {"id": version_id})
    return series(s)


@fault("reference-found")
def event_in_a_later_export_names_nothing(s):
    first = s.cell.export()
    s.cell.clock += DAY
    s.cell.event({"id": s.cell.uuid7()}, s.quote_1)
    return [first.path, s.cell.export(first).path]


def series_whose_first_actor_comes_later(s: SimpleNamespace, keep=None) -> list[Path]:
    """The manifest of the first export names a Person of the second one."""
    late = s.cell.uuid5(s.source["id"], "person:email:late@example.com")
    first = s.cell.export(keep=keep, actor={"id": late})
    s.cell.clock += DAY
    assert s.cell.person(s.source, "late@example.com")["id"] == late
    return [first.path, s.cell.export(first, keep=keep).path]


@fault("reference-found", "reference-order")
def manifest_names_a_later_person(s):
    return series_whose_first_actor_comes_later(s)


@fault("reference-order")
def manifest_of_a_filtered_export_names_a_later_person(s):
    return series_whose_first_actor_comes_later(s, keep=lambda record: True)


@fault("reference-type")
def actor_is_a_document(s):
    s.cell.event(s.quote, s.quote_1)
    return [s.cell.export().path]


@fault("reference-type")
def event_approves_a_person(s):
    s.cell.event(s.tanaka, s.sato)
    return [s.cell.export().path]


def write_an_event_before_its_actor(s: SimpleNamespace) -> None:
    actor = s.cell.person(s.source, "suzuki@example.com")
    s.sent = s.cell.event(actor, s.quote_1)
    s.cell.records[actor["id"]] = s.cell.records.pop(actor["id"])
    s.cell.renumber()


@fault("reference-order")
def event_before_its_actor(s):
    write_an_event_before_its_actor(s)
    return [s.cell.export().path]


@fault("reference-order")
def event_before_its_actor_in_a_filtered_export(s):
    write_an_event_before_its_actor(s)
    return [s.cell.export(keep=lambda record: record["type"] != "document").path]


@fault("reference-order")
def decision_cites_itself(s):
    s.decision = s.cell.decision(s.quote_1, s.sato)
    evidence = [{"record_id": s.decision["id"]}]
    reason = {"kind": "inferred", "text": "x", "evidence": evidence}
    s.decision["reason"] = reason | {"confidence": "low"}
    return [s.cell.export().path]


@fault("filter-parent")
def filter_leaves_out_a_document(s):
    path = s.cell.export(keep=lambda record: True).path
    leave_out(s, path, s.prices)
    return [path]


@fault("filter-parent", "reference-order")
def document_in_a_later_export_than_its_version(s):
    s.cell.is_orphan = lambda record, held: False
    document = s.cell.records.pop(s.prices["id"])
    s.cell.renumber()
    first = s.cell.export(keep=lambda record: True)
    s.cell.clock += DAY
    document["recorded_at"] = timestamp(s.cell.clock)
    s.cell.records[document["id"]] = document
    s.cell.renumber()
    return [first.path, s.cell.export(first, keep=lambda record: True).path]


# The record tree


def filtered(s, *positions: int) -> Path:
    """Export the cell with a filter that leaves out these positions."""
    return s.cell.export(keep=lambda record: record["seq"] not in positions).path


def export_from(s, first, base: int) -> Path:
    """Write the next export of a series as if the first one had another size."""
    other = copy.copy(first)
    other.manifest = copy.deepcopy(first.manifest)
    other.manifest["tree"]["size"] = base
    return s.cell.export(other).path


@fault("tree-schema")
def tree_line_with_another_member(s):
    path = filtered(s, 2, 7)
    change_lines(path, "tree.jsonl", lambda lines: lines[1].update(note="x"))
    return [path]


@fault("tree-seq")
def two_records_with_one_seq(s):
    later(s)
    s.sent["seq"] = s.decision["seq"]
    return [s.cell.export(keep=lambda record: True).path]


@fault("tree-seq", "tree-omitted")
def seq_after_the_last_position(s):
    later(s)
    s.sent["seq"] += 1
    return [s.cell.export().path]


@fault("tree-seq", "tree-omitted")
def seq_before_the_base(s):
    first = s.cell.export(content=False)
    later(s)
    s.quote_2["seq"] = 0
    return [first.path, s.cell.export(first, content=False).path]


@fault("tree-omitted")
def record_is_missing(s):
    later(s)
    path = s.cell.export().path
    drop(path, s.decision)
    return [path]


@fault("tree-omitted")
def record_left_out_with_no_filter(s):
    later(s)
    path = filtered(s, s.sent["seq"])
    change_manifest(path, lambda manifest: manifest["scope"].pop("filter"))
    change_file(
        path,
        "bag-info.txt",
        lambda data: data.replace(b"full, filtered", b"full"),
    )
    return [path]


@fault("tree-lines")
def tree_line_is_missing(s):
    path = filtered(s, 2, 7)
    change_lines(path, "tree.jsonl", lambda lines: lines.pop())
    return [path]


@fault("tree-lines")
def tree_line_for_a_record_in_the_export(s):
    path = s.cell.export().path
    line = {"start": 7, "count": 1, "hash": leaf_hash(records_of(path)[7])}
    change_lines(path, "tree.jsonl", lambda lines: lines.append(line))
    return [path]


@fault("tree-lines")
def two_tree_lines_in_place_of_their_parent(s):
    later(s)
    path = filtered(s, 2, 10, 11)

    def change(lines):
        lines[1:] = [
            {"start": record["seq"], "count": 1, "hash": leaf_hash(record)}
            for record in (s.decision, s.sent)
        ]

    change_lines(path, "tree.jsonl", change)
    return [path]


@fault("tree-lines")
def tree_lines_in_another_order(s):
    path = filtered(s, 2, 7)
    change_lines(path, "tree.jsonl", lambda lines: lines.reverse())
    return [path]


@fault("tree-root")
def record_changed(s):
    path = s.cell.export().path
    change_lines(
        path, "records/person.jsonl", lambda r: r[0].update(display_name="田中")
    )
    return [path]


@fault("tree-root")
def tree_line_with_another_hash(s):
    path = filtered(s, 2, 7)
    change_lines(path, "tree.jsonl", lambda lines: lines[0].update(hash=DIGEST))
    return [path]


@fault("tree-root")
def root_is_another(s):
    path = s.cell.export().path
    change_manifest(path, lambda manifest: manifest["tree"].update(root=DIGEST))
    return [path]


@fault("tree-base", "tree-seq", "manifest-schema")
def full_export_with_a_base(s):
    path = s.cell.export().path
    change_manifest(path, lambda manifest: manifest["tree"].update(base=1))
    return [path]


@fault("tree-base", "tree-seq")
def base_is_higher_than_the_size(s):
    paths = series(s)
    change_manifest(paths[1], lambda manifest: manifest["tree"].update(base=99))
    return paths


@fault("tree-base")
def base_is_higher_than_the_size_of_an_export_alone(s):
    """It holds no record and is given without the one before it."""
    path = s.cell.export(s.cell.export()).path
    change_manifest(path, lambda manifest: manifest["tree"].update(base=99))
    return [path]


@fault("tree-base")
def later_export_starts_too_late(s):
    first = s.cell.export()
    s.cell.clock += DAY
    for _ in range(2):
        s.cell.event(s.sato, s.quote_1)
    return [first.path, export_from(s, first, 9)]


@fault("tree-base", "tree-seq", "record-id-unique")
def later_export_starts_too_early(s):
    first = s.cell.export()
    s.cell.clock += DAY
    s.cell.event(s.sato, s.quote_1)
    return [first.path, export_from(s, first, 7)]


@fault("tree-base")
def cell_changed_a_record_after_the_first_export(s):
    """Neither export is wrong alone."""
    return series(s, lambda: s.tanaka.update(display_name="田中"))


# Labels and Tombstones


@fault("relabel-names")
def label_set_and_unset(s):
    s.cell.relabel(s.sato, s.quote, {"x-team": "営業"}, ["x-team"])
    return [s.cell.export().path]


@fault("relabel-target")
def relabel_gives_a_person_a_hold(s):
    s.cell.relabel(s.sato, s.tanaka, {"hold": ["LH-1"]})
    return [s.cell.export().path]


@fault("relabel-target")
def relabel_withdraws_a_version(s):
    s.cell.relabel(s.sato, s.quote_1, {"withdrawn": True})
    return [s.cell.export().path]


@fault("relabel-target")
def relabel_withdraws_a_relabeled_event(s):
    """A claim that it made is taken back with another relabeled Event."""
    event = s.cell.relabel(s.sato, s.quote_1, {"x-team": "営業"})
    s.again = s.cell.relabel(s.sato, event, {"withdrawn": True})
    return [s.cell.export().path]


@fault("relabel-target")
def relabel_withdraws_an_embedded_event(s):
    s.again = s.cell.relabel(s.sato, embed(s), {"withdrawn": True})
    return [s.cell.export().path]


@fault("relabel-target")
def relabel_withdraws_a_record_of_an_earlier_export(s):
    return series(s, lambda: s.cell.relabel(s.sato, s.quote_1, {"withdrawn": True}))


@fault("reference-order")
def relabel_targets_itself(s):
    s.relabeled = s.cell.relabel(s.sato, s.quote_1, {"x-team": "営業"})
    s.relabeled["target_id"] = s.relabeled["id"]
    return [s.cell.export().path]


@fault("reference-order")
def relabel_targets_a_later_record(s):
    wanted = HonestCell(s.cell.directory)
    wanted.random.setstate(s.cell.random.getstate())
    wanted.uuid7(), wanted.random.getrandbits(256)
    target = wanted.uuid7()
    s.cell.labels[target] = {}
    s.cell.relabel(s.sato, {"id": target}, {"x-team": "営業"})
    event = s.cell.event(s.sato, s.quote_1)
    assert event["id"] == target
    return [s.cell.export().path]


# Later embedding


def embed(s: SimpleNamespace, version: dict | None = None) -> dict:
    """Write a third Version of the quote as a fingerprint, and embed it."""
    if version is None:
        version = s.draft = s.cell.version(
            s.quote, "draft", b"draft", kind="fingerprint"
        )
    s.embedded = s.cell.embed(s.sato, version, b"draft")
    return s.embedded


@fault("reference-order")
def embedded_event_before_its_target(s):
    embed(s)
    s.cell.records[s.draft["id"]] = s.cell.records.pop(s.draft["id"])
    s.cell.renumber()
    return [s.cell.export().path]


@fault("embed-target", "tombstone-target")
def embedded_event_after_a_tombstone(s):
    s.draft = s.cell.version(s.quote, "draft", b"draft", kind="fingerprint")
    s.cell.destroy(s.sato, s.draft)
    embed(s, s.draft)
    return [s.cell.export().path]


@fault("embed-target", "tombstone-target")
def embedded_event_in_a_later_export_than_a_tombstone(s):
    s.draft = s.cell.version(s.quote, "draft", b"draft", kind="referenced")
    s.cell.destroy(s.sato, s.draft)
    return series(s, lambda: embed(s, s.draft))


@fault("embed-target")
def embedded_event_for_a_version_that_was_embedded(s):
    s.embedded = s.cell.embed(s.sato, s.quote_1, b"quote 1")
    return [s.cell.export(content=False).path]


@fault("embed-target", "id-name")
def two_embedded_events_for_one_version(s):
    """The first by seq gives the pointer, and the order of the lines does not."""
    embed(s)
    other = s.cell.records["again"] = copy.deepcopy(s.embedded)
    other["id"] = s.cell.uuid5(s.cell.id, "event:embedded:again")
    s.again = other
    s.cell.renumber()
    s.cell.labels["again"] = s.cell.labels[other["id"]] = {}
    path = s.cell.export(content=False).path
    change_lines(path, "records/event.jsonl", lambda events: events.reverse())
    return [path]


@fault("id-name", "id-version")
def embedded_event_with_version_7(s):
    embed(s)["id"] = s.cell.uuid7()
    return [s.cell.export(content=False).path]


@fault("version-pointer")
def embedded_event_with_another_digest(s):
    s.draft = s.cell.version(s.quote, "draft", b"another", kind="fingerprint")
    return series(s, lambda: embed(s, s.draft))


@fault("reference-found")
def embedded_event_names_nothing(s):
    embed(s, {"id": s.cell.uuid5(s.quote["id"], "version:other")})
    return [s.cell.export(content=False).path]


@fault("reference-type")
def embedded_event_for_a_document(s):
    embed(s, s.quote)
    return [s.cell.export(content=False).path]


@fault("filter-parent")
def filter_leaves_out_the_target_of_an_embedded_event(s):
    embed(s)
    path = s.cell.export(keep=lambda record: True).path
    leave_out(s, path, s.draft)
    return [path]


@fault("ocfl-valid", "content-missing")
def content_embedded_later_is_gone(s):
    s.draft = s.cell.version(s.quote, "draft", b"draft", kind="fingerprint")
    paths = series(s, lambda: embed(s, s.draft))
    (object_of(paths[1], s.quote) / "v3/content/見積書.txt").unlink()
    seal(paths[1])
    return paths


@fault("ocfl-inventory")
def inventory_with_the_time_of_a_version_embedded_later(s):
    """The time must be that of the Event."""
    s.draft = s.cell.version(s.quote, "draft", b"draft", kind="fingerprint")
    paths = series(s, lambda: embed(s, s.draft))
    time = s.draft["recorded_at"]
    change_inventories(
        paths[1], s.quote, lambda value: value["versions"]["v3"].update(created=time)
    )
    return paths


@fault("ocfl-inventory")
def later_inventory_with_the_time_of_a_version_embedded_later(s):
    """The export with the Event is right, and nothing is reported on it."""
    embed(s)
    s.embedded["recorded_at"] = timestamp(s.cell.clock + 1)
    paths = series(s)
    time = s.draft["recorded_at"]
    change_inventories(
        paths[1], s.quote, lambda value: value["versions"]["v2"].update(created=time)
    )
    return paths


@fault("ocfl-versions")
def later_inventory_with_the_id_of_an_embedded_event(s):
    """A reader finds the file with the first export, which is right."""
    embed(s)
    paths = series(s)
    change_inventories(
        paths[1],
        s.quote,
        lambda value: value["versions"]["v2"].update(message=s.embedded["id"]),
    )
    return paths


@fault("ocfl-versions", "content-missing")
def inventory_with_another_message_and_a_run_without_the_version(s):
    """The Event gives the id of its Version, and no inventory has it."""
    s.draft = s.cell.version(s.quote, "draft", b"draft", kind="fingerprint")
    path = series(s, lambda: embed(s, s.draft))[1]
    change_inventories(
        path,
        s.quote,
        lambda value: value["versions"]["v3"].update(message=s.embedded["id"]),
    )
    return [path]


@fault("ocfl-versions", "content-missing")
def inventory_with_the_id_of_an_embedded_event(s):
    """The message must be the id of the Version: a reader finds the file by it."""
    embed(s)
    path = s.cell.export().path
    change_inventories(
        path,
        s.quote,
        lambda value: value["versions"]["v2"].update(message=s.embedded["id"]),
    )
    return [path]


@fault("reference-order")
def tombstone_before_its_target(s):
    draft = s.cell.version(s.quote, "draft", b"draft")
    s.cell.destroy(s.sato, draft)
    s.cell.records[draft["id"]] = s.cell.records.pop(draft["id"])
    s.cell.renumber()
    return [s.cell.export().path]


@fault("tombstone-target")
def tombstone_for_a_fingerprint(s):
    s.cell.destroy(s.sato, s.cell.version(s.quote, "2", b"", kind="fingerprint"))
    return [s.cell.export().path]


@fault("tombstone-target")
def tombstone_for_a_file_in_the_source_system(s):
    s.cell.destroy(s.sato, s.cell.version(s.quote, "2", b"", kind="referenced"))
    return [s.cell.export().path]


@fault("tombstone-target")
def two_tombstones_with_one_method(s):
    s.first = s.cell.destroy(s.sato, s.quote_1)
    s.second = s.cell.destroy(s.sato, s.quote_1)
    return [s.cell.export().path]


@fault("tombstone-target")
def two_tombstones_with_one_method_for_a_version_left_out(s):
    two_tombstones_with_one_method(s)
    kinds = ("version", "document")
    return [s.cell.export(keep=lambda record: record["type"] not in kinds).path]


@fault("tombstone-target")
def second_tombstone_with_one_method_in_a_later_export(s):
    s.first = s.cell.destroy(s.sato, s.quote_1)
    return series(s, lambda: setattr(s, "second", s.cell.destroy(s.sato, s.quote_1)))


@fault("tombstone-hold")
def content_destroyed_under_a_hold(s):
    s.cell.relabel(s.sato, s.quote, {"hold": ["LH-1"]})
    s.cell.is_held = lambda version: False
    s.cell.destroy(s.sato, s.quote_1)
    return [s.cell.export().path]


@fault("tombstone-hold")
def content_destroyed_under_a_hold_and_another_label(s):
    """The second relabeled Event does not take away the hold of the first."""
    s.cell.relabel(s.sato, s.quote_1, {"hold": ["LH-1"]})
    s.cell.relabel(s.sato, s.quote_1, {"x-a": 1})
    s.cell.is_held = lambda version: False
    s.cell.destroy(s.sato, s.quote_1)
    return [s.cell.export().path]


@fault("tombstone-hold")
def policy_destroyed_content_under_a_hold(s):
    """The retention is over, and the hold goes on."""
    s.cell.relabel(s.sato, s.prices_1, {"hold": ["LH-1"]})
    s.cell.is_held = lambda version: False
    s.cell.destroy(s.sato, s.prices_1, retention=True)
    return [s.cell.export().path]


@fault("tombstone-hold")
def policy_destroyed_content_under_a_hold_of_its_document(s):
    s.cell.relabel(s.sato, s.prices, {"hold": ["LH-1"]})
    s.cell.is_held = lambda version: False
    s.cell.destroy(s.sato, s.prices_1, retention=True)
    return [s.cell.export().path]


@fault("tombstone-policy")
def tombstone_names_another_policy(s):
    s.cell.clock = 6 * DAY
    tombstone = s.cell.destroy(s.sato, s.prices_1, retention=True)
    tombstone["policy"]["reference"] = "other"
    return [s.cell.export().path]


@fault("tombstone-policy")
def tombstone_for_a_version_with_no_policy(s):
    s.cell.clock = 6 * DAY
    s.cell.destroy(s.sato, s.prices_1, retention=True)
    s.cell.labels[s.quote_1["id"]] = {"retention": {"policy": "other"}}
    s.cell.destroy(s.sato, s.quote_1, retention=True)
    return [s.cell.export().path]


@fault("tombstone-early")
def content_destroyed_too_early(s):
    s.cell.until.clear()
    s.cell.destroy(s.sato, s.prices_1, retention=True)
    return [s.cell.export().path]


@fault("tombstone-early")
def content_destroyed_too_early_and_recorded_in_time(s):
    until = s.cell.clock = s.cell.until["lists-30d"]
    tombstone = s.cell.destroy(s.sato, s.prices_1, retention=True)
    assert tombstone["occurred_at"] == tombstone["recorded_at"] == timestamp(until)
    tombstone["occurred_at"] = timestamp(until - 1)
    return [s.cell.export().path]


@fault("tombstone-early")
def content_destroyed_a_nanosecond_before_a_time_in_another_zone(s):
    """Neither the two texts nor the whole seconds show that it was too early."""
    retention = s.prices_1["labels"]["retention"]
    retention["delete_after"] = "2026-11-05T15:00:00.000000001-09:00"
    tombstone = s.cell.destroy(s.sato, s.prices_1, retention=True)
    assert tombstone["occurred_at"] == "2026-11-06T09:00:00+09:00"
    return [s.cell.export().path]


# The series


@fault("series-links")
def two_exports_with_one_id(s):
    first = s.cell.export()
    copied = first.path.with_name("copy")
    shutil.copytree(first.path, copied)
    change_file(copied, "bag-info.txt", lambda data: data + b"Contact-Name: x\n")
    return [first.path, copied]


@fault("series-cell", "tree-base")
def export_of_another_cell(s):
    first = s.cell.export(content=False)
    other = HonestCell(s.cell.directory, seed=1)
    other.clock = 2 * DAY
    for number in range(len(s.cell.records) + 1):
        other.source(f"other {number}")
    return [first.path, other.export(first, content=False).path]


@fault("series-scope")
def content_left_out_later(s):
    first = s.cell.export()
    later(s)
    return [first.path, s.cell.export(first, content=False).path]


@fault("series-scope")
def filter_in_a_later_export_only(s):
    first = s.cell.export()
    later(s)
    return [first.path, s.cell.export(first, keep=lambda record: True).path]


# The content


@fault("ocfl-valid", "content-missing")
def content_file_is_gone(s):
    paths = series(s)
    shutil.rmtree(object_of(paths[0], s.prices) / "v1/content")
    seal(paths[0])
    return paths


@fault("ocfl-valid")
def wrong_inventory_digest(s):
    paths = series(s)
    path = object_of(paths[0], s.prices) / "v1/inventory.json.sha512"
    write(path, f"{'0' * 128}  inventory.json\n")
    seal(paths[0])
    return paths


@fault("ocfl-layout")
def other_layout_file(s):
    paths = series(s)
    name = "data/ocfl/ocfl_layout.json"
    change_json(paths[0], name, lambda layout: layout.update(extension="other"))
    return paths


@fault("ocfl-layout", "content-missing")
def object_in_the_wrong_place(s):
    paths = series(s)
    directory = object_of(paths[0], s.prices)
    moved = paths[0] / "data/ocfl/0000/0000" / directory.name
    moved.parent.mkdir(parents=True)
    directory.rename(moved)
    directory.parent.rmdir()
    if not any(directory.parent.parent.iterdir()):
        directory.parent.parent.rmdir()
    seal(paths[0])
    return paths


@fault("ocfl-layout")
def version_directory_again(s):
    paths = series(s)
    first, second = (object_of(path, s.quote) for path in paths)
    shutil.copytree(first / "v1", second / "v1")
    seal(paths[1])
    return paths


@fault("ocfl-inventory")
def inventory_with_fixity(s):
    paths = series(s)
    change_inventories(paths[0], s.prices, lambda value: value.update(fixity={}))
    return paths


@fault("ocfl-versions", "content-missing")
def inventory_with_another_message(s):
    paths = series(s)
    change_inventories(
        paths[0], s.prices, lambda value: value["versions"]["v1"].update(message="x")
    )
    return paths


def exchange(inventory: dict, *names: str) -> None:
    """Exchange two messages of an inventory."""
    one, other = (inventory["versions"][name] for name in names)
    one["message"], other["message"] = other["message"], one["message"]


@fault("ocfl-versions", "content-corrupt")
def inventory_with_two_messages_in_the_wrong_order(s):
    """Each names a Version of the Document, so a reader finds the other file."""
    later(s)
    path = s.cell.export().path
    change_inventories(path, s.quote, lambda value: exchange(value, "v1", "v2"))
    return [path]


@fault("ocfl-versions", "ocfl-inventory", "ocfl-state")
def object_with_its_versions_in_the_wrong_order(s):
    """Each has its own message and bytes, so a reader finds the right files."""
    later(s)
    other = copy.deepcopy(s.cell)
    one, two = (other.records[version["id"]] for version in (s.quote_1, s.quote_2))
    one["seq"], two["seq"] = two["seq"], one["seq"]
    return with_the_quote_of(s, other)


@fault("ocfl-versions", "content-missing")
def two_versions_with_one_message(s):
    later(s)
    path = s.cell.export().path
    change_inventories(
        path,
        s.quote,
        lambda value: value["versions"]["v2"].update(message=s.quote_1["id"]),
    )
    return [path]


def rename(inventory: dict, version: str, name: str) -> None:
    """Give the file of an OCFL version another name in an inventory."""
    [digest] = inventory["versions"][version]["state"]
    inventory["versions"][version]["state"][digest] = [name]
    inventory["manifest"][digest] = [f"{version}/content/{name}"]


def with_a_file_called(s, name: str) -> list[Path]:
    """Give the content file of a Version another name in its object."""
    path = s.cell.export().path
    change_inventories(path, s.prices, lambda value: rename(value, "v1", name))
    [file] = (object_of(path, s.prices) / "v1/content").iterdir()
    file.rename(file.with_name(name))
    seal(path)
    return [path]


@fault("ocfl-state")
def content_file_with_another_name_than_the_filename(s):
    """The name must be the filename or content (section 7.3)."""
    return with_a_file_called(s, "other.txt")


@fault("ocfl-state")
def content_file_with_a_filename_that_is_not_allowed(s):
    """BagIt writes % as %25 in a manifest, so only the name itself is wrong."""
    s.prices_1["filename"] = "50%.txt"
    [path] = with_a_file_called(s, "50%.txt")
    change_tag_file(path, "manifest-sha512.txt", "/50%", "/50%25")
    return [path]


@fault("ocfl-inventory")
def inventory_with_a_time_written_in_another_way(s):
    """It is the same time, and not the same characters (section 7.2)."""
    time = s.quote_1["recorded_at"].replace("+09:00", ".0+09:00")
    path = s.cell.export().path
    change_inventories(
        path, s.quote, lambda value: value["versions"]["v1"].update(created=time)
    )
    return [path]


@fault("ocfl-inventory")
def inventory_with_an_escape(s):
    paths = series(s)
    directory = object_of(paths[0], s.prices)
    for path in directory.rglob("inventory.json"):
        text = json.dumps(json.loads(path.read_text(encoding="utf-8")), indent=2)
        assert "\\u898b" in text
        write(path, text)
        digest = sha512(text.encode())
        write(path.with_name("inventory.json.sha512"), f"{digest}  inventory.json\n")
    seal(paths[0])
    return paths


def without_inventory_of(s, paths: list[Path], number: int, name: str) -> list[Path]:
    """Remove the inventory of a version of the quote from one of the exports."""
    for file in ("inventory.json", "inventory.json.sha512"):
        (object_of(paths[number], s.quote) / name / file).unlink()
    seal(paths[number])
    return paths


def with_inventory_of(s, path: Path, name: str) -> None:
    """Add the inventory of a version of the quote, as it was at that version."""
    directory = object_of(path, s.quote)
    inventory = json.loads((directory / "inventory.json").read_text(encoding="utf-8"))
    count = int(name[1:])
    versions = dict(list(inventory["versions"].items())[:count])
    manifest = {
        digest: [path for path in paths if path.split("/")[0] in versions]
        for digest, paths in inventory["manifest"].items()
    }
    manifest = {digest: paths for digest, paths in manifest.items() if paths}
    inventory |= {"head": name, "manifest": manifest, "versions": versions}
    write_inventory(directory / name, inventory)
    seal(path)


@fault("ocfl-inventory")
def last_version_without_its_inventory(s):
    later(s)
    return without_inventory_of(s, [s.cell.export().path], 0, "v2")


@fault("ocfl-inventory")
def last_version_of_an_earlier_export_without_its_inventory(s):
    """The export after it adds a version, so v1 is not the last of the series."""
    return without_inventory_of(s, series(s), 0, "v1")


@fault("ocfl-inventory", "ocfl-valid")
def empty_version_without_its_inventory(s):
    """A bag does not keep the directory, which then has no file."""
    s.cell.destroy(s.sato, s.quote_1)
    later(s)
    paths = without_inventory_of(s, [s.cell.export().path], 0, "v1")
    (object_of(paths[0], s.quote) / "v1").rmdir()
    return paths


@fault("ocfl-inventory")
def two_versions_without_their_inventories(s):
    return without_inventory_of(s, without_inventory_of(s, series(s), 0, "v1"), 1, "v2")


@fault("ocfl-inventory", "ocfl-valid")
def last_version_without_the_digest_of_its_inventory(s):
    later(s)
    path = s.cell.export().path
    (object_of(path, s.quote) / "v2/inventory.json.sha512").unlink()
    seal(path)
    return [path]


@fault("ocfl-inventory")
def inventory_in_a_version_before_the_last(s):
    later(s)
    path = s.cell.export().path
    with_inventory_of(s, path, "v1")
    return [path]


@fault("ocfl-inventory", "ocfl-valid")
def digest_of_an_inventory_in_a_version_before_the_last(s):
    """rocfl 1.7.0 accepts this one."""
    [path] = inventory_in_a_version_before_the_last(s)
    (object_of(path, s.quote) / "v1/inventory.json").unlink()
    seal(path)
    return [path]


@fault("ocfl-inventory")
def inventory_in_a_version_before_the_last_of_an_earlier_export(s):
    later(s)
    first = s.cell.export()
    s.cell.clock += DAY
    s.quote_3 = s.cell.version(s.quote, "3", b"quote 3")
    second = s.cell.export(first)
    with_inventory_of(s, first.path, "v1")
    return [first.path, second.path]


@fault("ocfl-inventory")
def inventory_in_a_version_before_the_last_of_a_later_export(s):
    first = s.cell.export()
    later(s)
    s.quote_3 = s.cell.version(s.quote, "3", b"quote 3")
    second = s.cell.export(first)
    with_inventory_of(s, second.path, "v2")
    return [first.path, second.path]


@fault("ocfl-versions", "ocfl-layout", "content-missing")
def object_is_gone(s):
    paths = series(s)
    directory = object_of(paths[0], s.prices)
    shutil.rmtree(directory)
    directory.parent.rmdir()
    if not any(directory.parent.parent.iterdir()):
        directory.parent.parent.rmdir()
    seal(paths[0])
    return paths


def with_the_quote_of(s, other: HonestCell) -> list[Path]:
    """Export the cell, with the object of the quote that another cell exports."""
    path = s.cell.export().path
    other.directory = s.cell.directory / "other"
    shutil.rmtree(object_of(path, s.quote))
    shutil.copytree(object_of(other.export().path, s.quote), object_of(path, s.quote))
    seal(path)
    return [path]


@fault("ocfl-state")
def destroyed_content_is_still_there(s):
    with_no_tombstone = copy.deepcopy(s.cell)
    s.cell.destroy(s.sato, s.quote_1)
    return with_the_quote_of(s, with_no_tombstone)


@fault("ocfl-state", "ocfl-inventory")
def destroyed_content_before_the_last_version_is_still_there(s):
    """The Tombstone makes v1 empty, and an empty version has an inventory."""
    later(s)
    return destroyed_content_is_still_there(s)


@fault("ocfl-state", "ocfl-inventory", "content-missing")
def version_before_the_last_is_empty_with_no_tombstone(s):
    """Its inventory must not be there, because the version must be filled."""
    later(s)
    with_a_tombstone = copy.deepcopy(s.cell)
    with_a_tombstone.destroy(s.sato, s.quote_1)
    return with_the_quote_of(s, with_a_tombstone)


def without_records_of(s, path: Path, *versions: dict) -> None:
    """Put a Source in the place of each Version record, and leave their content.

    path is a full export. The tree is that of the records it then has.
    """
    drop(path, *versions)
    sources = [
        {name: value for name, value in version.items() if name in s.source}
        | {
            "id": s.cell.uuid5(s.cell.id, f"source:fs:{version['id']}"),
            "type": "source",
            "kind": "fs",
            "account": version["id"],
            "connector": s.source["connector"],
        }
        for version in versions
    ]
    change_lines(path, "records/source.jsonl", lambda r: r.extend(sources))
    root = tree_root([leaf_hash(record) for record in records_of(path)])

    def change(manifest):
        manifest["record_counts"]["source"] += len(sources)
        manifest["tree"]["root"] = root

    change_manifest(path, change)


@fault("ocfl-versions", "ocfl-layout")
def last_version_without_its_record(s):
    """Nothing says that v2, which is then the last with a record, needs a file."""
    later(s)
    last = s.cell.version(s.quote, "3", b"quote 3")
    path = s.cell.export().path
    without_records_of(s, path, last)
    return [path]


@fault("ocfl-versions", "ocfl-layout", "ocfl-inventory", "ocfl-valid")
def wrong_inventories_before_a_version_without_its_record(s):
    """v1 is not the last with a record, and v4 is, but it is empty."""
    versions = [s.cell.version(s.quote, str(n), b"quote %d" % n) for n in range(2, 6)]
    s.cell.destroy(s.sato, versions[2])
    path = s.cell.export().path
    with_inventory_of(s, path, "v1")
    without_inventory_of(s, [path], 0, "v4")
    (object_of(path, s.quote) / "v4").rmdir()
    without_records_of(s, path, versions[3])
    return [path]


@fault("ocfl-versions", "ocfl-layout", "ocfl-state")
def version_without_its_record_before_another(s):
    """The records give the number v2 to the Version that the object has as v3."""
    s.quote_2 = s.cell.version(s.quote, "2", b"quote 2")
    s.quote_3 = s.cell.version(s.quote, "3", b"quote 3")
    path = s.cell.export().path
    without_records_of(s, path, s.quote_2)
    return [path]


@fault("ocfl-valid", "content-missing")
def content_gone_before_its_tombstone(s):
    """A Tombstone in a later export does not excuse this (section 6.6)."""
    first = s.cell.export()
    shutil.rmtree(object_of(first.path, s.quote) / "v1/content")
    seal(first.path)
    s.cell.clock += DAY
    s.cell.destroy(s.sato, s.quote_1)
    return [first.path, s.cell.export(first).path]


@fault("ocfl-layout")
def object_again_with_no_new_version(s):
    paths = series(s)
    first, second = (object_of(path, s.prices) for path in paths)
    second.mkdir(parents=True)
    for name in ("0=ocfl_object_1.1", "inventory.json", "inventory.json.sha512"):
        shutil.copy(first / name, second / name)
    seal(paths[1])
    return paths


def without_object_file(s, name: str) -> list[Path]:
    """Leave a file out of the object that gained v2 in the second export."""
    paths = series(s)
    (object_of(paths[1], s.quote) / name).unlink()
    seal(paths[1])
    return paths


@fault("ocfl-layout")
def later_export_without_the_object_declaration(s):
    return without_object_file(s, "0=ocfl_object_1.1")


@fault("ocfl-layout", "ocfl-valid")
def later_export_without_the_inventory_digest(s):
    return without_object_file(s, "inventory.json.sha512")


@fault("ocfl-layout", "ocfl-valid", "ocfl-versions", "content-missing")
def later_export_without_the_inventory(s):
    return without_object_file(s, "inventory.json")


def with_object_file(s, name: str, text: str) -> list[Path]:
    """Change a file of the first export that the second has its own copy of."""
    paths = series(s)
    write(object_of(paths[0], s.quote) / name, text)
    seal(paths[0])
    return paths


@fault("ocfl-layout")
def earlier_export_with_another_object_declaration(s):
    return with_object_file(s, "0=ocfl_object_1.1", "ocfl_object_1.0\n")


@fault("ocfl-layout")
def earlier_export_with_a_wrong_inventory_digest(s):
    text = f"{'0' * 128}  inventory.json\n"
    return with_object_file(s, "inventory.json.sha512", text)


@fault("ocfl-layout")
def earlier_export_with_a_malformed_inventory_digest(s):
    return with_object_file(s, "inventory.json.sha512", "x\n")


@fault("ocfl-layout")
def earlier_export_with_the_inventory_of_the_later_one(s):
    paths = series(s)
    for name in ("inventory.json", "inventory.json.sha512"):
        first, second = (object_of(path, s.quote) / name for path in paths)
        shutil.copyfile(second, first)
    seal(paths[0])
    return paths


@fault("ocfl-layout", "content-missing")
def earlier_export_with_an_inventory_before_its_last_version(s):
    later(s)
    first = s.cell.export()
    s.cell.clock += DAY
    s.quote_3 = s.cell.version(s.quote, "3", b"quote 3")
    second = s.cell.export(first)
    directory = object_of(first.path, s.quote)
    with_inventory_of(s, first.path, "v1")
    for name in ("inventory.json", "inventory.json.sha512"):
        (directory / "v1" / name).replace(directory / name)
    seal(first.path)
    return [first.path, second.path]


@fault("ocfl-inventory")
def earlier_export_with_an_inventory_in_other_bytes(s):
    paths = series(s)
    directory = object_of(paths[0], s.quote)
    inventory = json.loads((directory / "inventory.json").read_text(encoding="utf-8"))
    text = json.dumps(inventory, ensure_ascii=False, indent=1)
    write(directory / "inventory.json", text)
    digest = sha512(text.encode())
    write(directory / "inventory.json.sha512", f"{digest}  inventory.json\n")
    seal(paths[0])
    return paths


@fault("ocfl-layout")
def earlier_export_with_an_empty_directory_of_a_later_version(s):
    paths = series(s)
    (object_of(paths[0], s.quote) / "v2/content").mkdir(parents=True)
    return paths


@fault("ocfl-layout")
def later_export_with_an_empty_directory_of_an_earlier_version(s):
    s.cell.destroy(s.sato, s.quote_1)
    paths = series(s)
    (object_of(paths[1], s.quote) / "v1/content").mkdir(parents=True)
    return paths


def three_exports(s) -> list[Path]:
    """The quote has a version in each export, and the one of the second is empty."""
    exports = [s.cell.export()]
    s.cell.clock += DAY
    s.quote_2 = s.cell.version(s.quote, "2", b"quote 2")
    s.cell.destroy(s.sato, s.quote_2)
    exports.append(s.cell.export(exports[0]))
    s.cell.clock += DAY
    s.quote_3 = s.cell.version(s.quote, "3", b"quote 3")
    exports.append(s.cell.export(exports[1]))
    return [export.path for export in exports]


def rename_content(inventory: dict) -> None:
    rename(inventory, "v1", "renamed")


@fault("ocfl-valid", "ocfl-state")
def later_inventory_that_renames_earlier_content(s):
    """The earlier export is right, and nothing is reported on it."""
    paths = series(s)
    change_inventories(paths[1], s.quote, rename_content)
    return paths


@fault("ocfl-valid", "ocfl-state", "ocfl-inventory")
def later_inventory_with_another_name_in_an_earlier_state(s):
    """Its manifest has the right content path."""
    paths = series(s)

    def change(inventory):
        [digest] = inventory["versions"]["v1"]["state"]
        inventory["versions"]["v1"]["state"][digest] = ["renamed"]

    change_inventories(paths[1], s.quote, change)
    return paths


@fault("ocfl-valid", "ocfl-inventory")
def later_inventory_with_another_earlier_content_path(s):
    """Its state of v1 is right, and its manifest lists a file that is not there."""
    paths = series(s)

    def change(inventory):
        [digest] = inventory["versions"]["v1"]["state"]
        inventory["manifest"][digest].append("v1/content/other")

    change_inventories(paths[1], s.quote, change)
    return paths


@fault("ocfl-valid", "ocfl-inventory")
def later_inventory_without_the_earlier_content_path(s):
    """Both versions have the same bytes, and it lists those of v2 alone."""
    first = s.cell.export()
    s.cell.clock += DAY
    s.quote_2 = s.cell.version(s.quote, "2", b"quote 1")
    second = s.cell.export(first)

    def change(inventory):
        [digest] = inventory["manifest"]
        inventory["manifest"][digest] = ["v2/content/見積書.txt"]

    change_inventories(second.path, s.quote, change)
    return [first.path, second.path]


@fault("ocfl-inventory")
def second_of_three_inventories_with_another_time(s):
    """The third one copies the fault, which is reported on the second."""
    paths = three_exports(s)

    def change(inventory):
        inventory["versions"]["v1"]["created"] = s.quote_3["recorded_at"]

    for path in paths[1:]:
        change_inventories(path, s.quote, change)
    return paths


@fault("ocfl-valid", "ocfl-layout")
def later_export_with_an_empty_directory_in_earlier_content(s):
    paths = series(s)
    (object_of(paths[1], s.quote) / "v1/content/empty").mkdir(parents=True)
    return paths


@fault("ocfl-inventory")
def two_inventories_with_different_wrong_times(s):
    """Neither copied the other, so each export has a failure."""
    paths = series(s)
    for path, time in zip(paths, (timestamp(0), timestamp(1)), strict=True):
        change_inventories(
            path,
            s.quote,
            lambda own, time=time: own["versions"]["v1"].update(created=time),
        )
    return paths


@fault("ocfl-valid", "ocfl-state", "ocfl-inventory", "content-missing")
def two_inventories_that_rename_content_differently(s):
    paths = series(s)
    for path, name in zip(paths, ("one", "two"), strict=True):
        change_inventories(
            path, s.quote, lambda own, name=name: rename(own, "v1", name)
        )
    return paths


@fault("ocfl-valid", "ocfl-inventory")
def two_inventories_that_list_different_missing_files(s):
    """Their versions are right, and only their manifests differ."""
    paths = series(s)
    for path, name in zip(paths, ("one", "two"), strict=True):

        def change(inventory, name=name):
            [digest] = inventory["versions"]["v1"]["state"]
            inventory["manifest"][digest].append(f"v1/content/{name}")

        change_inventories(path, s.quote, change)
    return paths


@fault("ocfl-valid", "ocfl-versions", "ocfl-layout", "content-missing")
def last_of_three_inventories_is_the_first_one(s):
    paths = three_exports(s)
    for name in ("inventory.json", "inventory.json.sha512"):
        first, last = (object_of(paths[n], s.quote) / name for n in (0, 2))
        shutil.copyfile(first, last)
    seal(paths[2])
    return paths


@fault("ocfl-valid", "ocfl-inventory")
def inventory_of_a_version_lists_an_earlier_file(s):
    """The root inventory of the same export is right."""
    paths = three_exports(s)
    directory = object_of(paths[1], s.quote) / "v2"
    inventory = json.loads((directory / "inventory.json").read_text(encoding="utf-8"))
    [digest] = inventory["versions"]["v1"]["state"]
    inventory["manifest"][digest].append("v1/content/other")
    write_inventory(directory, inventory)
    seal(paths[1])
    return paths


@fault("ocfl-valid", "ocfl-state")
def last_of_three_inventories_renames_content(s):
    paths = three_exports(s)
    change_inventories(paths[2], s.quote, rename_content)
    return paths


@fault("ocfl-valid", "ocfl-state")
def second_of_three_inventories_renames_content(s):
    """The third one copies the fault, which is reported on the second."""
    paths = three_exports(s)
    for path in paths[1:]:
        change_inventories(path, s.quote, rename_content)
    return paths


@fault("ocfl-inventory")
def later_inventory_with_another_time_of_an_earlier_version(s):
    paths = series(s)

    def change(inventory):
        inventory["versions"]["v1"]["created"] = s.quote_2["recorded_at"]

    change_inventories(paths[1], s.quote, change)
    return paths


@fault("ocfl-valid", "ocfl-inventory")
def later_inventory_with_another_id(s):
    paths = series(s)
    change_inventories(paths[1], s.quote, lambda own: own.update(id="urn:example:1"))
    return paths


@fault("ocfl-valid", "ocfl-inventory")
def second_of_three_exports_without_its_version_directory(s):
    paths = three_exports(s)
    shutil.rmtree(object_of(paths[1], s.quote) / "v2")
    seal(paths[1])
    return paths


@fault("ocfl-valid", "ocfl-layout")
def later_export_with_an_object_above_an_earlier_one(s):
    paths = series(s)
    directory = object_of(paths[0], s.prices).relative_to(paths[0]).parent
    (paths[1] / directory).mkdir(parents=True)
    write(paths[1] / directory / "0=ocfl_object_1.1", "ocfl_object_1.1\n")
    seal(paths[1])
    return paths


@fault("ocfl-valid", "ocfl-layout")
def earlier_export_with_an_object_above_a_later_one(s):
    """Both exports have the directory, and the first makes it an object."""
    paths = series(s)
    directory = object_of(paths[0], s.quote).parent
    write(directory / "0=ocfl_object_1.1", "ocfl_object_1.1\n")
    seal(paths[0])
    return paths


@fault("ocfl-valid", "ocfl-layout")
def earlier_export_with_two_object_declarations(s):
    return with_object_file(s, "0=ocfl_object_1.0", "ocfl_object_1.0\n")


def with_extra_file(s, name: str) -> list[Path]:
    path = s.cell.export().path
    write(object_of(path, s.quote) / name, "x")
    seal(path)
    return [path]


@fault("ocfl-layout")
def object_with_a_log_called_content(s):
    return with_extra_file(s, "logs/content/x.bin")


@fault("ocfl-layout")
def object_with_a_log_called_inventory(s):
    return with_extra_file(s, "logs/inventory.json")


@fault("ocfl-layout")
def object_with_an_extension(s):
    return with_extra_file(s, "extensions/content/x.bin")


@fault("ocfl-layout")
def earlier_export_with_another_root_declaration(s):
    paths = series(s)
    write(paths[0] / "data/ocfl/0=ocfl_1.1", "ocfl_1.0\n")
    seal(paths[0])
    return paths


@fault("ocfl-valid", "ocfl-layout")
def later_export_with_two_object_declarations(s):
    paths = series(s)
    write(object_of(paths[1], s.quote) / "0=ocfl_object_1.0", "ocfl_object_1.0\n")
    seal(paths[1])
    return paths


@fault("ocfl-valid", "content-missing")
def content_gone_from_an_object_that_grew_later(s):
    paths = series(s)
    shutil.rmtree(object_of(paths[0], s.quote) / "v1/content")
    seal(paths[0])
    return paths


@fault("ocfl-inventory")
def inventory_with_another_time(s):
    paths = series(s)
    time = timestamp(0)
    change_inventories(
        paths[0], s.prices, lambda value: value["versions"]["v1"].update(created=time)
    )
    return paths


@fault("ocfl-inventory")
def earlier_inventory_with_another_message(s):
    s.cell.destroy(s.sato, s.quote_1)
    later(s)
    path = s.cell.export().path
    directory = object_of(path, s.quote) / "v1"
    inventory = json.loads((directory / "inventory.json").read_text(encoding="utf-8"))
    inventory["versions"]["v1"]["message"] = s.quote_2["id"]
    write_inventory(directory, inventory)
    seal(path)
    return [path]


@fault("ocfl-state")
def content_directory_for_destroyed_content(s):
    s.cell.destroy(s.sato, s.quote_1)
    path = s.cell.export().path
    (object_of(path, s.quote) / "v1/content").mkdir()
    return [path]


# Other runs of the cell


@fault("cell-record", "cell-tree", "cell-checkpoint")
def record_differs_between_runs(s):
    first = s.cell.export()
    s.cell.clock += DAY
    s.quote["occurred_at"] = timestamp(0)
    return [first.path, s.cell.export().path]


@fault("cell-tree", "cell-checkpoint")
def filtered_run_has_another_hash_for_a_record(s):
    first = s.cell.export()
    s.cell.clock += DAY
    s.sato["display_name"] = "佐藤"
    return [first.path, filtered(s, 2)]


@fault("cell-tree", "cell-checkpoint")
def filtered_run_has_another_hash_for_two_records(s):
    """The other run has a record at each position that the line covers."""
    later(s)
    first = s.cell.export()
    s.cell.clock += DAY
    s.sent["action"] = "received"
    return [first.path, filtered(s, 10, 11)]


@fault("cell-tree")
def filtered_run_given_first_has_another_hash(s):
    """Its line for records 8 to 11 covers both sides of the other run's size, so
    the two roots cannot be compared."""
    s.cell.event(s.sato, s.quote_1)
    whole = s.cell.export()
    later(s)
    s.tanaka["display_name"] = "田中"
    return [filtered(s, *range(12)), whole.path]


@fault("cell-record", "cell-tree", "cell-checkpoint")
def record_before_the_last_is_gone_from_a_later_run(s):
    """The records after it have other positions."""
    s.decision = s.cell.decision(s.quote_1, s.sato)
    s.sent = s.cell.event(s.sato, s.quote_1)
    first = s.cell.export()
    del s.cell.records[s.decision["id"]]
    s.cell.renumber()
    s.cell.clock += DAY
    return [first.path, s.cell.export().path]


@fault("cell-tree", "cell-checkpoint")
def tree_forks(s):
    other = copy.deepcopy(s.cell)
    other.random.seed(1)
    paths = []
    for cell, person in ((s.cell, s.tanaka), (other, s.sato)):
        cell.clock += DAY
        cell.event(person, s.quote_1)
        paths.append(cell.export().path)
    return paths


@fault("cell-filter-kept")
def filter_hides_a_relabel(s):
    event = s.cell.relabel(s.sato, s.quote, {"confidentiality": "restricted"})
    whole = s.cell.export()
    path = s.cell.export(keep=lambda record: True).path
    leave_out(s, path, event)
    return [whole.path, path]


def filter_hides(s, record: dict, content: bool) -> list[Path]:
    whole = s.cell.export()
    path = s.cell.export(keep=lambda record: True, content=content).path
    leave_out(s, path, record)
    return [whole.path, path]


@fault("cell-filter-kept")
def filter_hides_a_tombstone(s):
    return filter_hides(s, s.cell.destroy(s.sato, s.quote_1), content=False)


@fault("cell-filter-kept", "content-missing", "ocfl-state")
def filter_hides_a_tombstone_in_an_export_with_content(s):
    return filter_hides(s, s.cell.destroy(s.sato, s.quote_1), content=True)


@fault("cell-filter-kept")
def filter_hides_an_embedded_event(s):
    return filter_hides(s, embed(s), content=False)


@fault("cell-filter-kept", "ocfl-versions", "ocfl-layout")
def filter_hides_an_embedded_event_in_an_export_with_content(s):
    return filter_hides(s, embed(s), content=True)


@fault("record-id-unique")
def later_event_with_the_id_of_an_earlier_one(s):
    """The two runs agree on the tree."""
    first = s.cell.export()
    s.cell.clock += DAY
    event = s.cell.event(s.sato, s.quote_1)
    event["id"] = records_of(first.path)[7]["id"]
    return [first.path, s.cell.export().path]


@pytest.mark.parametrize(("function", "checks"), FAULTS)
def test_fault_fails_its_checks(function, checks, tmp_path):
    s = scene(tmp_path)
    paths = function(s)
    report = validate(paths)

    assert {finding.name for finding in report.failed} == checks, report.failed
    assert report.result == "invalid"
    assert places(s, paths, report) == PLACES[function.__name__]


def places(s: SimpleNamespace, paths: list[Path], report) -> list[str]:
    """Return each failure's check, the number of its export, and its place there.

    A record is named as in the scene, or else by its type.
    """
    names = {record["id"]: record["type"] for record in s.cell.records.values()}
    for name, value in vars(s).items():
        if isinstance(value, dict) and "id" in value:
            names[value["id"]] = name
    exports = [str(path) for path in paths]
    found = set()
    for finding in report.failed:
        # An object in its right place is given as the name of its Document.
        where = re.sub(r"(\w{4})/(\w{4})/(\1\2-[\w-]{27})", r"\3", finding.where)
        where = re.sub("[0-9a-f-]{36}", lambda id: names.get(id[0], "other"), where)
        found.add(f"{finding.name} {exports.index(finding.export)} {where}")
    return sorted(found)


FAULTS_OF_THE_EXPORT = [
    one for one in FAULTS if not all(name.startswith("bag-") for name in one.values[1])
]
"""Without those of the bag alone: to seal it again repairs what its checks look for."""


@pytest.mark.parametrize(("function", "checks"), FAULTS_OF_THE_EXPORT)
def test_no_check_is_silent_without_a_manifest(function, checks, tmp_path):
    """Section 8.1: a check that is not made is reported, with the reason."""
    paths = function(scene(tmp_path))
    for path in paths:
        change_file(path, "data/manifest.json", lambda data: data + b" " * 200_000)

    report = validate(paths, limits=Limits(json_bytes=100_000))

    said = {one.name for one in [*report.failed, *report.not_made]}
    assert {name for name in checks if not name.startswith("bag-")} <= said


def cut_a_record(path: Path) -> None:
    change_file(path, "data/records/person.jsonl", lambda data: data + b"{\n")


def repeat_a_record(path: Path) -> None:
    """Repeat the last Person. A few of the exports have none, and stay as they are."""

    def repeat(data: bytes) -> bytes:
        return b"".join([data, *data.splitlines(keepends=True)[-1:]])

    change_file(path, "data/records/person.jsonl", repeat)


@pytest.mark.parametrize("spoil", [cut_a_record, repeat_a_record])
@pytest.mark.parametrize(("function", "checks"), FAULTS_OF_THE_EXPORT)
def test_no_check_is_silent_after_a_second_fault(function, checks, spoil, tmp_path):
    """Section 8.1, for the checks that need every record, or each one once. The second
    fault is in the first export, and then in the last one instead."""
    paths = function(scene(tmp_path))
    for number in {0, len(paths) - 1}:
        copy = tmp_path / f"copy{number}"
        shutil.copytree(paths[number], copy, symlinks=True)
        spoil(copy)

        report = validate([*paths[:number], copy, *paths[number + 1 :]])

        said = {one.name for one in [*report.failed, *report.not_made]}
        assert {name for name in checks if not name.startswith("bag-")} <= said


def test_a_hold_is_not_checked_on_a_document_that_is_not_given(tmp_path):
    """Its Version is, so the other checks of the Tombstone are made."""
    s = scene(tmp_path)
    _, path = series(s, lambda: s.cell.destroy(s.sato, s.quote_2))

    report = validate([path])

    assert report.failed == []
    skipped = {one.name for one in report.not_made}
    assert {name for name in skipped if name.startswith("tombstone-")} == {
        "tombstone-hold"
    }


def test_the_first_of_two_embedded_events_gives_the_pointer(tmp_path):
    """The content is compared with its digest, and not with that of the second."""
    s = scene(tmp_path)
    embed(s)
    s.cell.event(s.sato, s.draft, action="embedded")
    path = s.cell.export().path
    other = {"kind": "embedded", "digest": DIGEST}
    change_lines(path, "records/event.jsonl", lambda e: e[-1].update(content=other))

    report = validate([path])

    assert "embed-target" in {one.name for one in report.failed}
    said = {one.name for one in [*report.failed, *report.not_made]}
    assert not said & {"content-missing", "content-corrupt"}


def test_checks_not_made_on_an_embedded_event_for_another_type(tmp_path):
    report = validate(embedded_event_for_a_document(scene(tmp_path)))

    skipped = {one.name for one in report.not_made if "reference-type" in one.reason}
    assert {"embed-target", "version-pointer"} <= skipped


def test_the_order_is_not_checked_if_two_exports_have_one_seq(tmp_path):
    """Neither export is in a wrong order alone."""
    paths = later_export_starts_too_early(scene(tmp_path))

    skipped = [one for one in validate(paths).not_made if one.name == "reference-order"]

    assert {(one.export, one.reason) for one in skipped} == {
        (str(path), "it needs tree-seq") for path in paths
    }


def test_checks_not_made_on_a_tombstone_for_another_type(tmp_path):
    s = scene(tmp_path)
    tombstone = s.cell.destroy(s.sato, s.quote_1)
    tombstone["target_id"] = s.quote["id"]

    report = validate([s.cell.export().path])

    assert "reference-type" in {one.name for one in report.failed}
    skipped = {one.name for one in report.not_made if "reference-type" in one.reason}
    assert {name for name in CHECKS if name.startswith("tombstone-")} == skipped


def test_checks_not_made_on_an_object_under_another_one(tmp_path):
    """They are reported on the export that has the object, with its Document."""
    s = scene(tmp_path)
    paths = later_export_with_an_object_above_an_earlier_one(s)

    skipped = [one for one in validate(paths).not_made if s.prices["id"] in one.reason]

    assert {one.export for one in skipped} == {str(paths[0])}
    assert {one.name for one in skipped} == OCFL_CHECKS


def test_checks_not_made_on_content_that_a_part_of_the_run_has(tmp_path):
    paths = content_left_out_later(scene(tmp_path))

    report = validate(paths)

    assert {one.reason for one in report.not_made} == {"it needs series-scope"}
    for path in paths:
        skipped = {one.name for one in report.not_made if one.export == str(path)}
        assert skipped == OCFL_CHECKS


def test_inventories_are_compared_if_a_record_cannot_be_read(tmp_path):
    """Which of them must be there is not known then."""
    s = scene(tmp_path)
    [path] = earlier_inventory_with_another_message(s)
    change_file(path, "data/records/person.jsonl", lambda data: b"{\n" + data)

    report = validate([path])

    found = [one for one in report.failed if one.name == "ocfl-inventory"]
    assert [one.where.rpartition("/v")[2] for one in found] == ["1/inventory.json"]
    assert "as it was at v1" in found[0].message
    assert "ocfl-inventory" in {one.name for one in report.not_made}


def test_findings_of_a_record_are_in_the_order_of_the_checks(tmp_path):
    s = scene(tmp_path)
    export = s.cell.export()
    id, cell_id = (
        value[:14] + version + value[15:]
        for value, version in ((s.source["id"], "7"), (s.cell.id, "5"))
    )
    change_lines(
        export.path,
        "records/source.jsonl",
        lambda r: r[0].update(id=id, cell_id=cell_id),
    )

    found = [one for one in validate([export.path]).failed if one.where == id]

    assert [(one.name, one.message[:11]) for one in found] == [
        ("record-cell", "its cell_id"),
        ("id-version", "its id is n"),
        ("id-version", "its cell_id"),
        ("id-name", "its id is n"),
    ]


def test_runs_are_not_compared_with_one_whose_tree_is_wrong(tmp_path):
    whole, path = filter_hides_a_relabel(scene(tmp_path))
    change_manifest(whole, lambda manifest: manifest["tree"].update(root=DIGEST))

    report = validate([whole, path])

    assert [finding.name for finding in report.failed] == ["tree-root"]
    assert {one.name for one in report.not_made if one.name.startswith("cell-")} == {
        *("cell-tree", "cell-checkpoint", "cell-filter-kept"),
    }


def test_every_check_has_a_fault():
    # test_checkpoints.py has the faults of this one.
    found = {"tree-checkpoint"}.union(*(param.values[1] for param in FAULTS))

    assert set(CHECKS) - found == set()
