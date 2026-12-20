"""Checks the tables, the lists and the JSON in sections 3 to 7 of the spec against the
schemas and against the functions that the validator uses for the same rules."""

import itertools
import json
import re

import pytest
from golden_bag import GOLDEN_BAG
from spec_support import (
    DIGEST,
    RECORD_TYPES,
    SCHEMAS,
    example,
    is_content_file,
    validator,
)
from spec_tables import named_rows, section, tables

from mekoria.rules import can_be_withdrawn

COMMON = SCHEMAS["common.schema.json"]["$defs"]
DEFINITIONS = {
    name: value
    for schema in SCHEMAS.values()
    for name, value in schema.get("$defs", {}).items()
}
PROPERTIES = {
    name.removesuffix(".schema.json"): schema.get("properties", {})
    for name, schema in SCHEMAS.items()
}
TYPES = {"uuid": "UUID", "timestamp": "timestamp", "digest": "digest", "text": "text"}
"""The definitions that have a name of their own in the Type column."""


def quoted(text: str) -> list[str]:
    return re.findall(r"`([^`]+)`", text)


def between(text: str, start: str, end: str) -> str:
    """Return the text after one string, up to the next place of another."""
    return text.split(start, 1)[1].split(end, 1)[0]


def fields_of(number: str, *header: str) -> dict[str, dict[str, str]]:
    """Return the first table of a section with these columns after Field: the other
    cells of each field, by their column."""
    header = header or ("Required", "Type", "Meaning")
    found = [rows for cells, rows in tables(section(number)) if cells[1:] == [*header]]
    return {
        row[0].strip("`"): dict(zip(header, row[1:], strict=True)) for row in found[0]
    }


def type_of(schema: dict) -> str:
    """Return what the Type column says of a property."""
    if "$ref" in schema:
        name = schema["$ref"].rpartition("/")[2]
        return TYPES.get(name) or type_of(DEFINITIONS[name])
    if "oneOf" in schema:
        [found] = {type_of(one) for one in schema["oneOf"]}
        return found
    if schema.get("type") == "array":
        items = type_of(schema["items"])
        return "array" if items == "object" else f"array of {items}"
    if "const" in schema or "enum" in schema:
        assert all(isinstance(one, str) for one in schema.get("enum", [""]))
        return "string"
    return schema["type"]


def check_fields(table: dict, schema: dict, conditional: set = frozenset()):
    """Check that a table and a schema have the same fields, with the same types, and
    require the same ones. Without the column, all are required."""
    types = {name: type_of(value) for name, value in schema["properties"].items()}
    assert {name: cells["Type"] for name, cells in table.items()} == types
    needs = {name: cells.get("Required", "yes") for name, cells in table.items()}
    assert set(needs.values()) <= {"yes", "no", "see below"}
    required = {name for name, need in needs.items() if need == "yes"}
    assert required == set(schema["required"])
    assert {name for name, need in needs.items() if need == "see below"} == conditional
    if "spec_version" in table:
        version = schema["properties"]["spec_version"]["const"]
        assert quoted(table["spec_version"]["Meaning"]) == [json.dumps(version)]


@pytest.mark.parametrize("name", RECORD_TYPES)
def test_the_field_table_of_a_record_type(name):
    schema = dict(SCHEMAS[f"{name}.schema.json"])
    # These two are in the table of the fields that every record has.
    own = {
        field: value
        for field, value in schema["properties"].items()
        if field not in ("type", "labels")
    }
    number = f"4.{RECORD_TYPES.index(name) + 1}"
    conditional = {"event": {"changes", "content"}, "edge": {"similarity"}}
    table = fields_of(number)
    check_fields(table, {**schema, "properties": own}, conditional.get(name, set()))


def test_the_other_field_tables():
    table = fields_of("3", "Type", "Meaning")
    assert "All nine are required." in section("3")
    check_fields(table, COMMON["record"])
    types = quoted(table["type"]["Meaning"])
    assert types == COMMON["record"]["properties"]["type"]["enum"] == RECORD_TYPES
    check_fields(fields_of("3.4"), COMMON["labels"]["properties"]["retention"])
    check_fields(fields_of("3.6"), SCHEMAS["checkpoint.schema.json"])
    check_fields(fields_of("6.2"), SCHEMAS["manifest.schema.json"])
    assert "`tree` has three fields, and all are required:" in section("6.2")
    check_fields(fields_of("6.2", "Type", "Meaning"), PROPERTIES["manifest"]["tree"])

    # One of the two fields is enough.
    assert "`changes` has `set`, `unset` or both:" in section("4.5")
    changes = PROPERTIES["event"]["changes"]
    assert changes["anyOf"] == [{"required": ["set"]}, {"required": ["unset"]}]
    both = {**changes, "required": ["set", "unset"]}
    check_fields(fields_of("4.5", "Type", "Meaning"), both)

    lines = SCHEMAS["tree.schema.json"]
    assert list(fields_of("6.4", "Meaning")) == list(lines["properties"])
    assert set(lines["required"]) == set(lines["properties"])


def test_the_values_in_the_field_tables():
    """Each one that a cell or a sentence lists, in the order of the schema."""
    event, edge = fields_of("4.5"), fields_of("4.4")
    tombstone, version = PROPERTIES["tombstone"], DEFINITIONS["access_entry"]
    for text, schema in (
        (event["action"]["Meaning"], PROPERTIES["event"]["action"]),
        (edge["relation"]["Meaning"], PROPERTIES["edge"]["relation"]),
        (fields_of("4.8")["method"]["Meaning"], tombstone["method"]),
        (
            between(fields_of("4.8")["policy"]["Meaning"], "`kind` is", ", with"),
            tombstone["policy"]["properties"]["kind"],
        ),
        (
            between(section("4.3"), "`principal_kind` is", "."),
            version["properties"]["principal_kind"],
        ),
    ):
        assert quoted(text) == schema["enum"]
    # These are in the schema for a person to read: other values are allowed.
    kinds = PROPERTIES["source"]["kind"]
    schemes = PROPERTIES["person"]["identifiers"]["items"]["properties"]["scheme"]
    for text, schema in (
        (fields_of("4.1")["kind"]["Meaning"], kinds),
        (fields_of("4.6")["identifiers"]["Meaning"], schemes),
    ):
        known = quoted(re.search(r"Known \w+: (.*?)\. Other", text)[1])
        assert f"Known values: {', '.join(known)}. Other" in schema["description"]


def test_the_objects_in_the_field_tables():
    """The fields that a cell gives to an object."""
    connector = quoted(fields_of("4.1")["connector"]["Meaning"])
    assert connector == PROPERTIES["source"]["connector"]["required"]
    assert connector == list(PROPERTIES["source"]["connector"]["properties"])
    identifier = PROPERTIES["person"]["identifiers"]["items"]
    shown = quoted(fields_of("4.6")["identifiers"]["Meaning"])[0]
    assert re.findall(r'"(\w+)"', shown) == identifier["required"]
    assert set(identifier["properties"]) == set(identifier["required"])

    shown = quoted(fields_of("4.4")["decided_by"]["Meaning"])
    for text, schema in zip(
        shown, PROPERTIES["edge"]["decided_by"]["oneOf"], strict=True
    ):
        kind, rest = re.fullmatch(r'\{"kind": "(\w+)"(.*)\}', text).groups()
        assert schema["properties"]["kind"] == {"const": kind}
        fields = re.findall(r'"(\w+)"(\??)', rest)
        assert ["kind", *(name for name, _ in fields)] == list(schema["properties"])
        needed = ["kind", *(name for name, optional in fields if not optional)]
        assert needed == schema["required"]


def test_the_reasons_of_a_decision():
    [rows] = [rows for header, rows in tables(section("4.7")) if header[0] == "`kind`"]
    schemas = [DEFINITIONS["stated_reason"], DEFINITIONS["inferred_reason"]]
    for (kind, fields, _), schema in zip(rows, schemas, strict=True):
        assert schema["properties"]["kind"] == {"const": kind.strip("`")}
        names = ["kind", *quoted(fields)]
        assert names == list(schema["properties"]) == schema["required"]
    values = quoted(between(rows[1][2], "`confidence` is", "."))
    assert values == schemas[1]["properties"]["confidence"]["enum"]


def test_the_table_of_the_scope():
    found: dict[str, list[str]] = {}
    name = ""
    for field, value, _ in next(
        rows for header, rows in tables(section("6.3")) if header[1] == "Values"
    ):
        # An empty cell is for the field above.
        name = field.strip("`") or name
        found.setdefault(name, []).append(value.strip("`"))
    schema = PROPERTIES["manifest"]["scope"]["properties"]
    assert found == {
        "range": schema["range"]["enum"],
        "content": schema["content"]["enum"],
        "filter": ["absent", "an object"],
    }
    assert set(schema) == {*found, "previous_export_id"}


# Labels (section 3.4)


def test_the_label_table():
    rows = tables(section("3.4"))[0][1]
    labels = {row[0].strip("`"): row[1] for row in rows}
    schema = COMMON["labels"]["properties"]
    assert set(labels) == {*schema, "x-…"}

    assert quoted(labels["confidentiality"]) == schema["confidentiality"]["enum"]
    assert quoted(labels["withdrawn"]) == ["true"]
    assert schema["withdrawn"] == {
        "description": schema["withdrawn"]["description"],
        "const": True,
    }
    assert labels["retention"].startswith("An object")
    assert labels["hold"].startswith("An array of one or more distinct text values")


def test_which_records_can_be_withdrawn():
    """The row of relabel-target and section 3.4 both say it."""
    [row] = [row for row in named_rows("Check") if row[0] == "`relabel-target`"]
    in_the_list = next(
        " ".join(item.split())
        for item in section("3.4").split("\n- ")
        if "may have the label" in item
    )
    texts = [row[1].split("`withdrawn` label")[1], in_the_list]
    actions = SCHEMAS["event.schema.json"]["properties"]["action"]["enum"]
    for text in texts:
        types = {name for name in RECORD_TYPES if f"{name.capitalize()}" in text}
        assert types == {"edge", "decision", "event"}
        excluded = quoted(text.split("neither")[1])[:2]
        for name, action in itertools.product(RECORD_TYPES, actions):
            allowed = name in types and (name != "event" or action not in excluded)
            assert can_be_withdrawn({"type": name, "action": action}) == allowed


# Pointers (section 4.3) and the Events that are shown (section 4.5)


def test_the_pointer_table():
    [rows] = [rows for header, rows in tables(section("4.3")) if header[0] == "`kind`"]
    schemas = SCHEMAS["version.schema.json"]["$defs"]
    kinds = [one["$ref"].split("/")[-1] for one in schemas["content"]["oneOf"]]
    assert [row[0].strip("`") for row in rows] == kinds
    for (_, fields, _), kind in zip(rows, kinds, strict=True):
        optional = {
            name
            for part in fields.split(", ")
            if part.startswith("optional")
            for name in quoted(part)
        }
        schema = schemas[kind]
        assert {"kind", *quoted(fields)} == set(schema["properties"])
        assert {"kind", *quoted(fields)} - optional == set(schema["required"])


def shown_events() -> list[dict]:
    blocks = re.findall(r"```json\n(.*?)```", section("4.5"), re.S)
    return [json.loads(block.replace("sha512:…", DIGEST)) for block in blocks]


def test_the_events_in_the_spec_are_valid():
    """The spec leaves out the fields that are not the point, and says so."""
    shown = shown_events()
    assert [event["action"] for event in shown] == [
        "relabeled",
        "relabeled",
        "embedded",
    ]
    for event in shown:
        whole = example("event")
        for name in ("recipients", "source_id"):
            del whole[name]
        whole |= event
        assert list(validator("event").iter_errors(whole)) == []
        # Each field that is shown belongs to the action.
        assert set(event) - {"action", "target_id"} in ({"changes"}, {"content"})


# The export (sections 6.5 and 7.3)


def test_the_table_of_bag_info():
    [(header, rows)] = tables(section("6.5"))
    assert header == ["Label", "Required", "Value"]
    labels = {row[0].strip("`"): row[1:] for row in rows}
    version = SCHEMAS["manifest.schema.json"]["properties"]["spec_version"]["const"]
    assert labels["Mekoria-Spec-Version"] == ["yes", f"`{version}`"]

    text = (GOLDEN_BAG / "bag-info.txt").read_text(encoding="utf-8")
    written = dict(line.split(": ", 1) for line in text.splitlines())
    assert list(written) == list(labels)
    assert written["Mekoria-Spec-Version"] == version


def named_characters(text: str) -> set[str]:
    """Return the characters that a rule gives as U+XXXX, also as a range."""
    found = set()
    for first, last in re.findall(r"U\+([0-9A-F]{4})(?: to U\+([0-9A-F]{4}))?", text):
        found |= {chr(n) for n in range(int(first, 16), int(last or first, 16) + 1)}
    return found


def test_the_rules_for_the_name_of_a_content_file():
    """Each character and each name that section 7.3 lists, and no other one."""
    text = " ".join(section("7.3").split())
    rules = text.split("The name MUST be: - ")[1].split(" The definition ")[0]
    length, characters, end, devices = rules.split("; - ")

    assert length == "at most 255 bytes in UTF-8"
    assert is_content_file("a" * 255) and not is_content_file("a" * 256)
    assert is_content_file("あ" * 85) and not is_content_file("あ" * 86)

    below, others = characters.split(", no ", 1)
    assert below == "with no character below U+0020"
    reserved = others.split("none of `")[1].rstrip("`").split()
    assert len(reserved) == 10
    excluded = {chr(n) for n in range(0x20)} | named_characters(others) | set(reserved)
    at_the_end = {"."} | named_characters(end)
    every = [chr(n) for n in range(0x10000) if not 0xD800 <= n < 0xE000]
    assert {c for c in every if not is_content_file(f"a{c}b")} == excluded
    assert {c for c in every if not is_content_file(f"a{c}")} == excluded | at_the_end

    names = [name for name in quoted(devices) if re.fullmatch(r"[A-Z]+\$?", name)]
    assert names == ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$", "COM", "LPT"]
    numbers = [*"123456789", "¹", "²", "³"]
    whole = names[:6] + [f"{name}{n}" for name in names[6:] for n in numbers]
    for name in whole:
        for other in (name, name.lower(), name.title(), f"{name}.txt", f"{name}  .x"):
            assert not is_content_file(other), other
        assert is_content_file(f"{name}a") and is_content_file(f"a{name}")
    assert is_content_file("COM0") and is_content_file("COM")
