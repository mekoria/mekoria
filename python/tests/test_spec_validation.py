"""Checks the tables of spec section 8 against the schemas and the rest of the spec."""

import re

import pytest
from spec_support import RECORD_TYPES, SCHEMAS, example
from spec_tables import (
    ANY,
    TEXT,
    named_rows,
    section,
    table_references,
    tables,
    values,
)

# Identifiers that do not name a record.
NOT_REFERENCES = {
    "manifest.export_id",
    "manifest.cell_id",
    "manifest.scope.previous_export_id",
}
CHECKS = {row[0].strip("`"): row[1:] for row in named_rows("Check")}
NOTES = {row[0].strip("`"): row[1:] for row in named_rows("Note")}


def schema_references(node: dict, path: str, file: str) -> set[str]:
    """Return the path of every field that holds a UUID in a part of a schema.

    The path of a field inside an array's items ends in []. file is the schema
    file that the part is in.
    """
    found = set()
    if "$ref" in node:
        target, name = node["$ref"].split("#/$defs/")
        target = target or file
        if (target, name) == ("common.schema.json", "uuid"):
            return {path}
        # The fields every record carries: id and cell_id name no other record.
        if name != "record":
            part = SCHEMAS[target]["$defs"][name]
            found |= schema_references(part, path, target)
    for name, value in node.get("properties", {}).items():
        found |= schema_references(value, f"{path}.{name}", file)
    if "items" in node:
        found |= schema_references(node["items"], f"{path}[]", file)
    for keyword in ("allOf", "anyOf", "oneOf"):
        for value in node.get(keyword, []):
            found |= schema_references(value, path, file)
    return found


def test_section_8_names_each_check_and_note_once():
    names = [row[0] for row in named_rows("Check") + named_rows("Note")]
    assert len(CHECKS) > 30
    assert len(NOTES) > 5
    assert sorted(set(names)) == sorted(names)
    assert all(re.fullmatch(r"`[a-z]+(-[a-z]+)+`", name) for name in names)


def test_section_8_uses_only_check_names_that_its_tables_define():
    used = set(re.findall(r"`([a-z]+(?:-[a-z]+)+)`", section("8")))
    assert used == set(CHECKS) | set(NOTES)


@pytest.mark.parametrize("name", [*CHECKS, *NOTES])
def test_each_check_and_note_links_to_a_section_before_section_8(name):
    links = re.findall(r"\[([\d.]+)\]\(#([^)]+)\)", ({**CHECKS, **NOTES})[name][-1])
    assert links
    assert all(not number.startswith("8") for number, _ in links)


def test_every_link_inside_the_spec_leads_to_a_heading_with_its_number():
    headings = {
        re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-"): title
        for title in re.findall(r"^#+ (.*)$", TEXT, re.M)
    }
    links = re.findall(r"\[([^\]]+)\]\(#([^)]+)\)", TEXT)
    assert len(links) > 100
    for label, anchor in links:
        assert anchor in headings, anchor
        if re.fullmatch(r"[\d.]+", label):
            assert re.match(rf"{re.escape(label)}\.? ", headings[anchor]), label


def test_reference_table_lists_every_field_that_names_a_record():
    expected = set()
    for name in [*RECORD_TYPES, "manifest"]:
        file = f"{name}.schema.json"
        expected |= schema_references(SCHEMAS[file], name, file)
    assert set(table_references()) == expected - NOT_REFERENCES


def test_reference_table_gives_the_types_that_sections_4_and_6_give():
    # The field tables there name the type of a top-level field in the first
    # sentence of its meaning. Fields inside an object are in prose.
    nested = {
        "version.access[].person_id": {"person"},
        "edge.decided_by.person_id": {"person"},
        "edge.evidence[].record_id": ANY,
        "decision.reason.stated_by": {"person"},
        "decision.reason.evidence[].record_id": ANY,
    }
    numbers = {name: f"4.{n}" for n, name in enumerate(RECORD_TYPES, start=1)}
    numbers["manifest"] = "6.2"
    expected = {}
    for path in table_references():
        owner, field = path.split(".", 1)
        if path in nested:
            expected[path] = nested[path]
            continue
        [meaning] = [
            row[3]
            for header, rows in tables(section(numbers[owner]))
            if header[0] == "Field"
            for row in rows
            if row[0] == f"`{field.removesuffix('[]')}`"
        ]
        words = set(re.findall(r"\w+", meaning.split(".")[0]))
        expected[path] = {
            t for t in RECORD_TYPES if {t.capitalize(), t.capitalize() + "s"} & words
        }
    assert table_references() == expected


def test_references_between_the_examples_have_the_types_of_the_table():
    by_id = {example(name)["id"]: name for name in RECORD_TYPES}
    resolved = 0
    for field, types in table_references().items():
        owner, *path = field.split(".")
        if owner == "manifest":
            continue
        for value in values(example(owner), path):
            if value in by_id:  # the example export is filtered
                assert by_id[value] in types, field
                resolved += 1
    assert resolved >= 8


def test_each_content_state_has_one_check_or_note_and_verified_has_none():
    states = {row[0].strip("*") for row in tables(section("6.6"))[0][1]}
    reported = {
        name: {state for state in states if f"*{state}*" in row[0]}
        for name, row in {**CHECKS, **NOTES}.items()
        if name.startswith("content-")
    }
    assert reported == {
        "content-missing": {"missing"},
        "content-corrupt": {"corrupt"},
        "content-destroyed": {"intentionally destroyed"},
        "content-fingerprint": {"fingerprint only"},
        "content-external": {"unverified external"},
        "content-omitted": {"intentionally omitted"},
    }
    assert states - set().union(*reported.values()) == {"verified"}
    assert {name for name in reported if name in CHECKS} == {
        "content-missing",
        "content-corrupt",
    }
