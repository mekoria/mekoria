"""Checks the export schemas, the example export files and the check of the tree."""

import copy
import json
import uuid
from itertools import pairwise

import pytest
from spec_support import (
    DIGEST,
    RECORD_TYPES,
    SCHEMAS,
    SPEC,
    UUID_V5,
    UUID_V7,
    example,
    leaf_hash,
    parent_hash,
    tree_lines,
    tree_nodes,
    tree_problems,
    tree_root,
    validator,
)

EXPORT = SPEC / "examples" / "export"
MANIFEST_REQUIRED = [
    "spec_version",
    "export_id",
    "cell_id",
    "created_at",
    "scope",
    "record_counts",
    "tree",
]
OTHER_DIGEST = "sha512:" + "1" * 128


def manifest(**fields) -> dict:
    found = json.loads((EXPORT / "manifest.json").read_text(encoding="utf-8"))
    found.update(copy.deepcopy(fields))
    return found


def manifest_with(section: str, **fields) -> dict:
    """Return the example manifest with fields changed inside one of its objects."""
    found = manifest()
    found[section].update(fields)
    return found


def example_lines() -> list[dict]:
    text = (EXPORT / "tree.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def valid(name: str, value: dict) -> bool:
    return validator(name).is_valid(value)


def test_example_manifest_is_valid():
    assert list(validator("manifest").iter_errors(manifest())) == []


@pytest.mark.parametrize("field", MANIFEST_REQUIRED)
def test_manifest_requires_its_field(field):
    found = manifest()
    del found[field]
    assert not valid("manifest", found)


def test_manifest_takes_an_optional_actor():
    assert "actor_id" not in manifest()
    assert valid("manifest", manifest(actor_id=UUID_V5))
    assert not valid("manifest", manifest(actor_id="tanaka"))


@pytest.mark.parametrize("field", ["export_id", "cell_id"])
def test_manifest_identifier_must_be_a_uuid(field):
    assert not valid("manifest", manifest(**{field: "export-1"}))


def test_manifest_created_at_must_be_a_timestamp():
    assert not valid("manifest", manifest(created_at="2026-12-15"))


@pytest.mark.parametrize("section", [None, "scope", "record_counts", "tree"])
def test_manifest_rejects_an_unknown_field(section):
    found = manifest()
    (found if section is None else found[section])["hidden"] = 1
    assert not valid("manifest", found)


def test_manifest_spec_version_must_be_0_1():
    assert not valid("manifest", manifest(spec_version="0.2"))


def test_incremental_export_names_the_export_it_builds_on():
    incremental = manifest_with("scope", range="incremental")
    assert not valid("manifest", incremental)
    incremental["scope"]["previous_export_id"] = UUID_V7
    assert valid("manifest", incremental)
    incremental["scope"]["previous_export_id"] = "export-1"
    assert not valid("manifest", incremental)
    assert not valid("manifest", manifest_with("scope", previous_export_id=UUID_V7))


def test_scope_range_and_content_take_exactly_their_two_values():
    scope = SCHEMAS["manifest.schema.json"]["properties"]["scope"]["properties"]
    assert scope["range"]["enum"] == ["full", "incremental"]
    assert scope["content"]["enum"] == ["included", "omitted"]

    unfiltered = manifest()
    del unfiltered["scope"]["filter"]
    unfiltered["scope"]["content"] = "included"
    assert valid("manifest", unfiltered)
    assert not valid("manifest", manifest_with("scope", content="some"))
    assert not valid("manifest", manifest_with("scope", range="partial"))
    for field in ("range", "content"):
        found = manifest()
        del found["scope"][field]
        assert not valid("manifest", found)


def test_filter_is_optional_and_needs_a_description():
    unfiltered = manifest()
    del unfiltered["scope"]["filter"]
    assert valid("manifest", unfiltered)
    assert not valid("manifest", manifest_with("scope", filter={}))
    assert not valid("manifest", manifest_with("scope", filter={"description": ""}))
    extra = {"description": "Sales only.", "labels": ["internal"]}
    assert not valid("manifest", manifest_with("scope", filter=extra))


@pytest.mark.parametrize("record_type", RECORD_TYPES)
def test_record_counts_needs_a_whole_number_for_every_record_type(record_type):
    found = manifest()
    del found["record_counts"][record_type]
    assert not valid("manifest", found)
    assert valid("manifest", manifest_with("record_counts", **{record_type: 0}))
    assert not valid("manifest", manifest_with("record_counts", **{record_type: -1}))
    assert not valid("manifest", manifest_with("record_counts", **{record_type: 1.5}))
    assert not valid("manifest", manifest_with("record_counts", **{record_type: "1"}))


def test_tree_summary_has_a_base_a_size_and_a_root():
    empty = {"base": 0, "size": 0, "root": tree_root([])}
    assert valid("manifest", manifest(tree=empty))
    for field in empty:
        partial = {key: value for key, value in empty.items() if key != field}
        assert not valid("manifest", manifest(tree=partial))
    for wrong in ("abc", None):
        assert not valid("manifest", manifest_with("tree", root=wrong))
    for wrong in (-1, 2.5, "1", None):
        assert not valid("manifest", manifest_with("tree", size=wrong))
        assert not valid("manifest", manifest_with("tree", base=wrong))


def test_only_an_incremental_export_starts_after_position_0():
    assert not valid("manifest", manifest_with("tree", base=3))

    incremental = manifest_with("tree", base=3)
    incremental["scope"].update(range="incremental", previous_export_id=UUID_V7)
    assert valid("manifest", incremental)


def test_filtered_export_holds_records_only():
    assert "filter" in manifest()["scope"]
    assert not valid("manifest", manifest_with("scope", content="included"))


def test_filtered_incremental_export_holds_records_only():
    incremental = manifest_with(
        "scope", range="incremental", previous_export_id=UUID_V7, content="included"
    )
    assert not valid("manifest", incremental)
    incremental["scope"]["content"] = "omitted"
    assert valid("manifest", incremental)


def test_unfiltered_incremental_export_may_include_content():
    incremental = manifest_with(
        "scope", range="incremental", previous_export_id=UUID_V7, content="included"
    )
    del incremental["scope"]["filter"]
    assert valid("manifest", incremental)


LINE = {"start": 4, "count": 2, "hash": DIGEST}


def test_tree_line_has_a_start_a_count_and_a_hash():
    assert valid("tree", LINE)
    assert valid("tree", {**LINE, "start": 0})
    for field in LINE:
        assert not valid("tree", {k: v for k, v in LINE.items() if k != field})


@pytest.mark.parametrize(
    "fields",
    [
        {"start": -1},
        {"start": 1.5},
        {"start": "4"},
        {"count": 0},
        {"count": None},
        {"hash": "abc"},
        {"hash": None},
        {"hash": DIGEST + "\n"},
        {"note": "x"},
    ],
)
def test_tree_line_rejects_a_malformed_line(fields):
    assert not valid("tree", {**LINE, **fields})


CHECKPOINT = {
    "spec_version": "0.1",
    "cell_id": UUID_V7,
    "created_at": "2026-12-15T10:00:00+09:00",
    "size": 15,
    "root": DIGEST,
}


def test_checkpoint_has_exactly_its_five_fields():
    assert valid("checkpoint", CHECKPOINT)
    assert valid("checkpoint", {**CHECKPOINT, "size": 0})
    for field in CHECKPOINT:
        partial = {key: value for key, value in CHECKPOINT.items() if key != field}
        assert not valid("checkpoint", partial)
    for wrong in (
        {"spec_version": "0.2"},
        {"cell_id": "cell-1"},
        {"created_at": "2026-12-15"},
        {"size": -1},
        {"root": "abc"},
        {"note": "x"},
    ):
        assert not valid("checkpoint", {**CHECKPOINT, **wrong})


def test_example_export_describes_the_example_records():
    found = manifest()
    records = [example(name) for name in RECORD_TYPES]

    assert found["cell_id"] == example("source")["cell_id"]
    assert found["record_counts"] == dict.fromkeys(RECORD_TYPES, 1)
    assert all(valid("tree", line) for line in example_lines())
    assert len(example_lines()) == 4
    assert tree_problems(found, example_lines(), records) == []


def test_example_records_are_in_time_order():
    records = sorted(map(example, RECORD_TYPES), key=lambda record: record["seq"])
    # The example records all have the same offset and whole seconds.
    for before, after in pairwise(records):
        assert before["recorded_at"] <= after["recorded_at"]


# The tests below build exports of a made-up cell and run the reader's check of
# spec section 6.4 on them.


def events(count: int) -> list[dict]:
    """Return the records of a cell that has written count Events."""
    found = []
    for number in range(count):
        record = example("event")
        record["id"] = str(uuid.uuid5(uuid.UUID(UUID_V5), f"event:{number}"))
        record |= {"seq": number, "salt": f"{number:064x}"}
        found.append(record)
    return found


def export_of(
    records: list[dict], omit: tuple[int, ...] = (), base: int = 0
) -> tuple[dict, list[dict], list[dict]]:
    """Return the manifest, tree lines and kept records of an honest export.

    records are all those that the cell has written.
    """
    kept = [r for r in records if r["seq"] >= base and r["seq"] not in omit]
    leaves = [leaf_hash(record) for record in records]
    found = manifest()
    found["record_counts"] = dict.fromkeys(RECORD_TYPES, 0) | {"event": len(kept)}
    found["tree"] = {"base": base, "size": len(records), "root": tree_root(leaves)}
    if not omit:
        del found["scope"]["filter"]
    if base:
        found["scope"].update(range="incremental", previous_export_id=UUID_V7)
    assert valid("manifest", found)
    return found, tree_lines(leaves, base, {r["seq"] for r in kept}), kept


def test_the_tree_of_five_records_is_the_one_that_the_spec_draws():
    a, b, c, d, e = leaves = [leaf_hash(record) for record in events(5)]
    left = parent_hash(parent_hash(a, b), parent_hash(c, d))

    assert tree_root(leaves) == parent_hash(left, e)
    assert tree_root(leaves[:1]) == a


def test_the_lines_of_the_small_export_in_the_spec():
    _, lines, _ = export_of(events(5), omit=(0, 1, 3, 4))

    assert [(line["start"], line["count"]) for line in lines] == [
        (0, 2),
        (3, 1),
        (4, 1),
    ]


def test_an_export_with_no_filter_needs_few_lines():
    assert tree_nodes(0, 1000, set(range(1000))) == []
    # One line for each power of two in the binary form of the base.
    assert tree_nodes(13, 20, set(range(13, 20))) == [(0, 8), (8, 4), (12, 1)]
    assert len(tree_nodes(2**12 - 1, 2**12, {2**12 - 1})) == 12


def test_a_proof_of_one_record_has_the_number_of_lines_that_the_spec_gives():
    assert len(tree_nodes(0, 1_000_000, {0})) == 25
    assert len(tree_nodes(0, 1_000_000, {0, 400_000})) <= 17 * 2 + 8


@pytest.mark.parametrize("base", [0, 1, 3, 4, 7])
@pytest.mark.parametrize(
    "omit", [(), (0,), (6,), (1, 2, 3), (1, 3, 5), tuple(range(7))]
)
def test_honest_export_passes_the_check_of_the_tree(base, omit):
    assert tree_problems(*export_of(events(7), omit, base)) == []


def test_the_export_of_an_empty_cell_passes():
    found, lines, kept = export_of([])

    assert found["tree"] == {"base": 0, "size": 0, "root": tree_root([])}
    assert tree_problems(found, lines, kept) == []


def test_swapping_two_records_fails():
    found, lines, kept = export_of(events(7), omit=(1, 3, 5))
    kept[0]["seq"], kept[1]["seq"] = kept[1]["seq"], kept[0]["seq"]

    assert tree_problems(found, lines, kept) == ["the root is not tree.root"]


@pytest.mark.parametrize("field", ["action", "recorded_at", "salt", "labels"])
def test_changing_a_record_fails(field):
    found, lines, kept = export_of(events(7), omit=(5,))
    kept[2][field] = {"x-new": "1"} if field == "labels" else f"{kept[2][field]}0"

    assert tree_problems(found, lines, kept) == ["the root is not tree.root"]


def test_adding_removing_or_changing_a_line_fails():
    found, lines, kept = export_of(events(7), omit=(1, 2, 3))
    wrong_lines = ["the lines are not those of section 6.4"]

    assert [(line["start"], line["count"]) for line in lines] == [(1, 1), (2, 2)]
    assert tree_problems(found, lines[1:], kept) == wrong_lines
    assert tree_problems(found, lines[::-1], kept) == wrong_lines
    assert tree_problems(found, [*lines, lines[-1]], kept) == wrong_lines
    split = [lines[0], {**lines[1], "count": 1}, {**lines[1], "start": 3, "count": 1}]
    assert tree_problems(found, split, kept) == wrong_lines
    changed = [lines[0], {**lines[1], "hash": OTHER_DIGEST}]
    assert tree_problems(found, changed, kept) == ["the root is not tree.root"]


def test_claiming_one_more_record_that_was_left_out_fails():
    found, lines, kept = export_of(events(7), omit=(1, 2, 3))
    found["tree"]["size"] = 8
    lines.append({"start": 7, "count": 1, "hash": DIGEST})

    assert tree_problems(found, lines, kept) == ["the root is not tree.root"]


def test_leaving_out_a_record_in_an_export_with_no_filter_fails():
    found, lines, kept = export_of(events(3), omit=(1,))
    del found["scope"]["filter"]

    assert tree_problems(found, lines, kept) == [
        "an export with no filter lacks a record"
    ]


def test_full_export_that_starts_after_position_0_fails():
    found, lines, kept = export_of(events(5), base=3)
    found["scope"] = {"range": "full", "content": "omitted"}

    assert tree_problems(found, lines, kept) == ["a full export has a tree.base"]


def test_a_record_twice_fails():
    found, lines, kept = export_of(events(4))

    assert tree_problems(found, lines, [*kept, kept[2]]) == [
        "two records have the same seq"
    ]


def test_a_record_at_a_position_that_the_export_does_not_cover_fails():
    found, lines, kept = export_of(events(6), base=2)
    uncovered = ["a seq is not one that the export covers"]

    late = [*kept, {**kept[-1], "seq": 6}]
    assert tree_problems(found, lines, late) == uncovered
    early = [*kept, {**kept[-1], "seq": 1}]
    assert tree_problems(found, lines, early)[0] == uncovered[0]


def test_incremental_export_must_start_where_the_export_before_ended():
    records = events(7)
    first, _, _ = export_of(records[:3])
    honest = export_of(records, base=3)

    assert tree_problems(*honest, previous_manifest=first) == []

    # The same export without its first two records.
    shortened = export_of(records, base=5)
    assert tree_problems(*shortened) == []
    assert tree_problems(*shortened, previous_manifest=first) == [
        "tree.base is not the tree.size of the export before"
    ]


def test_incremental_export_of_a_rewritten_cell_fails():
    records = events(7)
    first, _, _ = export_of(records[:3])
    records[1]["action"] = "approved"
    rewritten = export_of(records, base=3)

    assert tree_problems(*rewritten) == []
    assert tree_problems(*rewritten, previous_manifest=first) == [
        "the root before tree.base is not that of the export before"
    ]


@pytest.mark.parametrize("omit", [(), (2,), (0, 4), (4,), (0, 1, 2, 3, 4)])
@pytest.mark.parametrize("base", [0, 2])
def test_the_files_of_one_export_give_the_next_ones_lines(omit, base):
    """Spec 6.4: no other record or hash is needed to go on with a series."""
    records = events(8)
    _, lines, kept = export_of(records[:5], omit, base)
    known = {(line["start"], line["count"]): line["hash"] for line in lines}
    known |= {(record["seq"], 1): leaf_hash(record) for record in kept}
    for count in (1, 2):
        for start in range(0, 8, 2 * count):
            pair = known.get((start, count)), known.get((start + count, count))
            if all(pair):
                known[start, 2 * count] = parent_hash(*pair)

    _, later, _ = export_of(records, omit, base=5)
    for line in later:
        if line["start"] < 5:
            assert known[line["start"], line["count"]] == line["hash"]


def test_taking_a_record_out_and_giving_its_hash_still_passes():
    """Spec 6.4: the tree does not show which records the writer kept."""
    found, lines, kept = export_of(events(4), omit=(1,))
    [taken] = [record for record in kept if record["seq"] == 2]
    kept.remove(taken)
    lines.append({"start": 2, "count": 1, "hash": leaf_hash(taken)})

    assert tree_problems(found, lines, kept) == []


def test_wrong_root_fails():
    found, lines, kept = export_of(events(4))
    found["tree"]["root"] = OTHER_DIGEST

    assert tree_problems(found, lines, kept) == ["the root is not tree.root"]
