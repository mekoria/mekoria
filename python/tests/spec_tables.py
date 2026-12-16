"""Reads the tables of spec.md. Shared by the tests that compare it with other files."""

import re

from spec_support import RECORD_TYPES, SPEC

TEXT = (SPEC / "spec.md").read_text(encoding="utf-8")
ANY = set(RECORD_TYPES)


def section(number: str) -> str:
    """Return the text of one numbered section, with its subsections."""
    level = "#" * (number.count(".") + 2)
    start = re.search(rf"^{level} {re.escape(number)}\.? .*$", TEXT, re.M)
    assert start, number
    rest = TEXT[start.end() :]
    end = re.search(rf"^#{{2,{len(level)}}} ", rest, re.M)
    return rest[: end.start()] if end else rest


def tables(text: str) -> list[tuple[list[str], list[list[str]]]]:
    """Return each Markdown table as its header cells and its rows of cells."""
    found = []
    for block in re.findall(r"(?:^\|.*\n)+", text, re.M):
        rows = [
            [cell.strip() for cell in line.strip().strip("|").split("|")]
            for line in block.splitlines()
        ]
        found.append((rows[0], rows[2:]))
    return found


def named_rows(first_header: str) -> list[list[str]]:
    """Return the rows of every table in section 8 with this first header."""
    return [
        row
        for header, rows in tables(section("8"))
        if header[0] == first_header
        for row in rows
    ]


def table_references() -> dict[str, set[str]]:
    """Return the reference table of section 8.3: field path to record types."""
    found = {}
    for fields, names in named_rows("Field"):
        types = (
            ANY
            if names.startswith("Any type")
            else {t for t in RECORD_TYPES if t.capitalize() in names.split(";")[0]}
        )
        owners = re.sub(r"`[^`]*`", "", fields)
        prefixes = [t for t in RECORD_TYPES if t.capitalize() in owners]
        quoted = re.findall(r"`([^`]*)`", fields)
        if quoted[0] == "manifest.json":
            prefixes, quoted = ["manifest"], quoted[1:]
        assert prefixes and quoted, fields
        for prefix in prefixes:
            for field in quoted:
                assert f"{prefix}.{field}" not in found
                found[f"{prefix}.{field}"] = types
    return found


def values(node, path: list[str]) -> list[str]:
    """Return the values that a path such as ["access[]", "person_id"] leads to."""
    if not path:
        return [node]
    name, rest = path[0].removesuffix("[]"), path[1:]
    if name not in node:
        return []
    items = node[name] if path[0].endswith("[]") else [node[name]]
    return [value for item in items for value in values(item, rest)]
