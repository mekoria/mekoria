"""Checks the export schemas, the example export files and the chain check."""

import copy
import json
import uuid

import pytest
from spec_support import (
    DIGEST,
    RECORD_TYPES,
    SCHEMAS,
    SPEC,
    UUID_V5,
    UUID_V7,
    body_digest,
    chain_hash,
    chain_problems,
    example,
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
    "chain",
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


def chain_lines() -> list[dict]:
    text = (EXPORT / "chain.jsonl").read_text(encoding="utf-8")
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


@pytest.mark.parametrize("section", [None, "scope", "record_counts", "chain"])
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


def test_chain_summary_has_a_base_a_head_and_two_counts():
    empty = {"base": None, "head": None, "length": 0, "omitted": 0}
    assert valid("manifest", manifest(chain=empty))
    for field in empty:
        partial = {key: value for key, value in empty.items() if key != field}
        assert not valid("manifest", manifest(chain=partial))
    assert not valid("manifest", manifest_with("chain", head="abc"))
    assert not valid("manifest", manifest_with("chain", length=-1))
    assert not valid("manifest", manifest_with("chain", omitted=-1))
    assert not valid("manifest", manifest_with("chain", length=2.5))


def test_only_an_incremental_export_has_a_chain_base():
    later = {"base": DIGEST, "head": OTHER_DIGEST, "length": 5, "omitted": 3}
    assert not valid("manifest", manifest(chain=later))

    incremental = manifest(chain=later)
    incremental["scope"].update(range="incremental", previous_export_id=UUID_V7)
    assert valid("manifest", incremental)
    incremental["chain"]["base"] = "abc"
    assert not valid("manifest", incremental)


def test_only_a_filtered_export_omits_chained_records():
    assert valid("manifest", manifest_with("chain", length=5, omitted=3))

    unfiltered = manifest_with("chain", length=5, omitted=3)
    del unfiltered["scope"]["filter"]
    assert not valid("manifest", unfiltered)
    unfiltered["chain"]["omitted"] = 0
    assert valid("manifest", unfiltered)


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


def test_chain_entry_is_a_chain_hash_or_the_body_digest_of_an_omitted_record():
    assert valid("chain", {"hash": DIGEST})
    assert valid("chain", {"omitted": DIGEST})


@pytest.mark.parametrize(
    "entry",
    [
        {},
        {"hash": "abc"},
        {"hash": None},
        {"hash": DIGEST, "note": "x"},
        {"omitted": 3},
        {"omitted": "abc"},
        {"omitted": DIGEST, "hash": DIGEST},
        {"omitted": DIGEST, "note": "x"},
        {"omitted": DIGEST + "\n"},
    ],
)
def test_chain_entry_rejects_a_malformed_line(entry):
    assert not valid("chain", entry)


def test_example_export_describes_the_example_records():
    found = manifest()
    chained = [example("event"), example("tombstone")]

    assert found["cell_id"] == example("source")["cell_id"]
    assert found["record_counts"] == dict.fromkeys(RECORD_TYPES, 1)
    assert all(valid("chain", line) for line in chain_lines())
    assert chain_lines() == [{"hash": chain_hash(record)} for record in chained]
    assert found["chain"]["head"] == chain_hash(example("tombstone"))
    assert chain_problems(found, chain_lines(), chained) == []


# The tests below build exports of a made-up chain and run the reader's check
# of spec section 6.4 on them.


def events(count: int, previous: str | None = None) -> list[dict]:
    """Return count Events that follow one another in the chain."""
    found = []
    for number in range(count):
        record = example("event")
        record["id"] = str(uuid.uuid5(uuid.UUID(UUID_V5), f"event:{previous}:{number}"))
        record["prev_hash"] = previous
        found.append(record)
        previous = chain_hash(record)
    return found


def export_of(
    records: list[dict], omit: tuple[int, ...] = (), base: str | None = None
) -> tuple[dict, list[dict], list[dict]]:
    """Return the manifest, chain lines and kept records of an honest export."""
    kept = [record for number, record in enumerate(records) if number not in omit]
    lines = [
        {"omitted": body_digest(record)}
        if number in omit
        else {"hash": chain_hash(record)}
        for number, record in enumerate(records)
    ]
    found = manifest()
    found["record_counts"].update(event=len(kept), tombstone=0)
    found["chain"] = {
        "base": base,
        "head": chain_hash(records[-1]) if records else base,
        "length": len(records),
        "omitted": len(omit),
    }
    if not omit:
        del found["scope"]["filter"]
    if base is not None:
        found["scope"].update(range="incremental", previous_export_id=UUID_V7)
    assert valid("manifest", found)
    return found, lines, kept


@pytest.mark.parametrize(
    ("count", "omit"),
    [(0, ()), (1, ()), (7, ()), (7, (0,)), (7, (6,)), (7, (1, 2, 3)), (7, (1, 3, 5))],
)
def test_honest_export_passes_the_chain_check(count, omit):
    assert chain_problems(*export_of(events(count), omit)) == []


def test_honest_incremental_export_passes_with_or_without_new_records():
    first = events(3)
    base = chain_hash(first[-1])

    assert chain_problems(*export_of(events(4, previous=base), base=base)) == []
    assert chain_problems(*export_of([], base=base)) == []


def test_reordering_the_kept_records_around_omitted_ones_fails():
    found, lines, kept = export_of(events(7), omit=(1, 3, 5))
    reordered = [lines[0], lines[3], lines[4], lines[1], lines[2], lines[5], lines[6]]

    assert sorted(map(str, reordered)) == sorted(map(str, lines))
    assert chain_problems(found, reordered, kept)


def test_forged_records_before_an_omitted_record_fail():
    found, lines, kept = export_of(events(7), omit=(5,))
    forged = events(5)
    for record in forged:
        record["action"] = "approved"
    forged = events_relinked(forged)
    forged_lines = [{"hash": chain_hash(record)} for record in forged] + lines[5:]

    assert chain_problems(found, forged_lines, forged + kept[5:])


def events_relinked(records: list[dict]) -> list[dict]:
    """Return the records with each prev_hash set to the chain hash before it."""
    previous = None
    for record in records:
        record["prev_hash"] = previous
        previous = chain_hash(record)
    return records


def test_adding_removing_or_changing_an_omitted_line_fails():
    found, lines, kept = export_of(events(7), omit=(1, 2, 3))

    phantom = [*lines[:2], {"omitted": DIGEST}, *lines[2:]]
    assert chain_problems(found, phantom, kept)
    assert chain_problems(found, [*lines[:2], *lines[3:]], kept)
    changed_line = [*lines[:2], {"omitted": DIGEST}, *lines[3:]]
    assert chain_problems(found, changed_line, kept)


def test_changing_the_counts_to_match_a_phantom_omitted_line_still_fails():
    found, lines, kept = export_of(events(7), omit=(1, 2, 3))
    phantom = [*lines[:2], {"omitted": DIGEST}, *lines[2:]]
    found["chain"].update(length=8, omitted=4)

    assert chain_problems(found, phantom, kept)


def test_omitted_line_in_an_export_with_no_filter_fails():
    found, lines, kept = export_of(events(3), omit=(1,))
    del found["scope"]["filter"]

    assert "an export with no filter has omitted lines" in chain_problems(
        found, lines, kept
    )


def test_full_export_that_starts_after_the_beginning_of_the_chain_fails():
    first = events(3)
    base = chain_hash(first[-1])
    found, lines, kept = export_of(events(2, previous=base), base=base)
    found["scope"] = {"range": "full", "content": "omitted"}

    assert "a full export has a chain.base" in chain_problems(found, lines, kept)


def test_record_problems_fail_the_chain_check():
    found, lines, kept = export_of(events(4))

    assert chain_problems(found, lines, [*kept, kept[2]])  # a record twice
    assert chain_problems(found, lines, kept[:3])  # a line with no record
    assert chain_problems(found, lines[:3], kept)  # a record on no line
    edited = copy.deepcopy(kept)
    edited[1]["action"] = "approved"
    assert chain_problems(found, lines, edited)  # a record changed afterwards
    assert chain_problems(found, [lines[1], lines[0], *lines[2:]], kept)  # swapped


def test_chained_record_on_no_line_fails_on_that_check_alone():
    found, lines, kept = export_of(events(4))
    stray = events(1, previous=OTHER_DIGEST)

    assert chain_problems(found, lines, kept + stray) == [
        "1 chained records are on no line"
    ]


def test_wrong_length_fails_on_that_check_alone():
    found, lines, kept = export_of(events(4))
    found["chain"]["length"] += 1
    found["record_counts"]["event"] += 1

    assert chain_problems(found, lines, kept) == [
        "the number of lines is not chain.length"
    ]


def test_wrong_omitted_count_fails_on_that_check_alone():
    found, lines, kept = export_of(events(4), omit=(1,))
    found["chain"]["omitted"] += 1
    found["record_counts"]["event"] -= 1

    assert chain_problems(found, lines, kept) == [
        "the number of omitted lines is not chain.omitted"
    ]


def test_wrong_record_count_fails_on_that_check_alone():
    found, lines, kept = export_of(events(4))
    found["record_counts"]["tombstone"] += 1

    assert chain_problems(found, lines, kept) == [
        "the record counts disagree with the chain summary"
    ]


def test_incremental_export_must_start_at_the_head_of_the_export_before():
    first, _, _ = export_of(events(3))
    base = first["chain"]["head"]
    later = events(4, previous=base)
    honest = export_of(later, base=base)

    assert chain_problems(*honest, previous_manifest=first) == []

    # The same export with its first two records dropped and base moved on.
    moved_base = chain_hash(later[1])
    shortened = export_of(later[2:], base=moved_base)
    assert chain_problems(*shortened) == []
    assert chain_problems(*shortened, previous_manifest=first) == [
        "chain.base is not the chain.head of the export before"
    ]

    # An export that claims to start at the beginning of the chain.
    restarted = export_of(events(2))
    restarted[0]["scope"].update(range="incremental", previous_export_id=UUID_V7)
    assert chain_problems(*restarted) == []
    assert chain_problems(*restarted, previous_manifest=first) == [
        "chain.base is not the chain.head of the export before"
    ]


def test_taking_a_record_out_and_giving_its_body_digest_still_passes():
    """Spec 6.4: the chain does not show which records the writer kept."""
    found, lines, kept = export_of(events(4), omit=(1,))
    lines[2] = {"omitted": body_digest(kept[1])}
    found["chain"]["omitted"] += 1
    found["record_counts"]["event"] -= 1

    assert chain_problems(found, lines, [kept[0], kept[2]]) == []


def test_wrong_head_fails_the_chain_check():
    found, lines, kept = export_of(events(4))
    found["chain"]["head"] = OTHER_DIGEST

    assert chain_problems(found, lines, kept) == [
        "the last chain hash is not chain.head"
    ]
