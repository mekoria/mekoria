"""Checks the JSON Schema files in spec/schema against the examples in spec/examples."""

import copy
import re
import sys
import uuid

import pytest
from jsonschema import Draft202012Validator
from spec_support import (
    DIGEST,
    RECORD_TYPES,
    REGISTRY,
    SCHEMAS,
    SPEC,
    UUID_V5,
    example,
    leaf_hash,
    validator,
)

COMMON_FIELDS = [
    "id",
    "type",
    "spec_version",
    "cell_id",
    "occurred_at",
    "recorded_at",
    "seq",
    "salt",
    "labels",
]
# Written out here, not read from the schemas, so that a field dropped from a
# schema's "required" list fails a test.
OWN_REQUIRED_FIELDS = {
    "source": ["kind", "account", "connector"],
    "document": ["source_id", "native_id"],
    "version": ["document_id", "native_id", "location", "content"],
    "edge": ["relation", "subject_id", "object_id", "evidence", "decided_by"],
    "event": ["action", "actor_id", "target_id"],
    "person": ["display_name", "identifiers"],
    "decision": ["subject_id", "statement", "reason"],
    "tombstone": ["target_id", "method", "actor_id", "policy"],
}
BASE = "https://mekoria.dev/spec/v0.1/schema/"


def errors(record: dict) -> list[str]:
    """Return the messages from the record's own schema.

    Also check that record.schema.json gives the same verdict.
    """
    found = [e.message for e in validator(record["type"]).iter_errors(record)]
    assert validator("record").is_valid(record) == (not found)
    return found


def changed(record_type: str, **fields) -> dict:
    record = copy.deepcopy(example(record_type))
    record.update(fields)
    return record


def without(record_type: str, field: str) -> dict:
    record = copy.deepcopy(example(record_type))
    del record[field]
    return record


def inside(record: dict, path: list) -> dict | list:
    """Return the object or array at path inside record."""
    found = record
    for step in path:
        found = found[step]
    return found


# One valid record for each nested object that the examples do not contain.
def edge_decided_by_person() -> dict:
    by_person = {"kind": "person", "person_id": UUID_V5}
    return changed("edge", decided_by=by_person)


def version_referenced() -> dict:
    content = {
        "kind": "referenced",
        "uri": "https://git.example.co.jp/sales/quotes.git",
        "version_id": "9fceb02d0ae598e95dc970b74767f19372d61af8",
        "path": "2026/見積書.md",
        "digest": DIGEST,
    }
    return changed("version", content=content)


def version_fingerprint() -> dict:
    return changed("version", content={"kind": "fingerprint", "digest": DIGEST})


def decision_inferred() -> dict:
    reason = {
        "kind": "inferred",
        "text": "The thread asks for a shorter lead time.",
        "evidence": [{"record_id": UUID_V5}],
        "confidence": "medium",
    }
    return changed("decision", reason=reason)


def event_relabeled() -> dict:
    changes = {"set": {"confidentiality": "restricted"}, "unset": ["x-project"]}
    return changed("event", action="relabeled", changes=changes)


def event_embedded() -> dict:
    content = example("version")["content"]
    event = changed("event", action="embedded", content=content)
    del event["source_id"], event["recipients"]
    return event


def tombstone_by_retention() -> dict:
    policy = {"kind": "retention", "reference": "quotes-7y"}
    return changed("tombstone", policy=policy)


# Every nested object, as (a valid record, the path to the object, the fields
# the object requires).
NESTED_OBJECTS = [
    (lambda: example("source"), ["connector"], ["name", "version"]),
    (
        lambda: example("version"),
        ["content"],
        ["kind", "ocfl_object", "version", "path", "digest"],
    ),
    (version_referenced, ["content"], ["kind", "uri", "version_id", "digest"]),
    (version_fingerprint, ["content"], ["kind", "digest"]),
    (lambda: example("version"), ["access", 0], ["principal_kind", "principal"]),
    (lambda: example("version"), ["labels", "retention"], ["policy"]),
    (lambda: example("edge"), ["evidence", 0], ["description"]),
    (lambda: example("edge"), ["decided_by"], ["kind", "rule"]),
    (edge_decided_by_person, ["decided_by"], ["kind", "person_id"]),
    (lambda: example("person"), ["identifiers", 0], ["scheme", "value"]),
    (lambda: example("decision"), ["reason"], ["kind", "text", "stated_by"]),
    (
        decision_inferred,
        ["reason"],
        ["kind", "text", "evidence", "confidence"],
    ),
    (decision_inferred, ["reason", "evidence", 0], ["record_id"]),
    (event_relabeled, ["changes"], []),
    (
        event_embedded,
        ["content"],
        ["kind", "ocfl_object", "version", "path", "digest"],
    ),
    (lambda: example("tombstone"), ["policy"], ["kind"]),
    (tombstone_by_retention, ["policy"], ["kind", "reference"]),
]
NESTED_IDS = [
    f"{make()['type']}.{'.'.join(map(str, path))}[{i}]"
    for i, (make, path, _) in enumerate(NESTED_OBJECTS)
]


@pytest.mark.parametrize("name", sorted(SCHEMAS))
def test_schema_is_valid_json_schema_with_its_filename_as_id(name):
    Draft202012Validator.check_schema(SCHEMAS[name])
    assert SCHEMAS[name]["$id"] == BASE + name


def patterns(node) -> list[str]:
    """Return every regular expression in a schema."""
    if isinstance(node, list):
        return [p for item in node for p in patterns(item)]
    if not isinstance(node, dict):
        return []
    own = [node["pattern"]] if isinstance(node.get("pattern"), str) else []
    own += node.get("patternProperties", {})
    return own + [p for value in node.values() for p in patterns(value)]


def test_patterns_have_no_unicode_escape():
    # Go and PCRE2 do not compile \u in a regular expression. A schema writes
    # the character itself, or its JSON escape.
    found = [p for schema in SCHEMAS.values() for p in patterns(schema)]
    # The path rules are the deepest patterns, in a list inside "not".
    path = SCHEMAS["version.schema.json"]["$defs"]["embedded"]["properties"]["path"]
    assert {rule["pattern"] for rule in path["not"]["anyOf"]} <= set(found)
    assert "^x-" in "".join(found)  # a patternProperties key
    assert [p for p in found if "\\u" in p] == []


def test_every_record_type_has_a_schema_and_an_example():
    others = ["common", "record", "manifest", "tree", "checkpoint"]
    assert sorted(SCHEMAS) == sorted(
        f"{name}.schema.json" for name in [*RECORD_TYPES, *others]
    )
    assert sorted(p.stem for p in (SPEC / "examples").glob("*.json")) == sorted(
        RECORD_TYPES
    )


@pytest.mark.parametrize("record_type", RECORD_TYPES)
def test_example_is_valid(record_type):
    assert errors(example(record_type)) == []


@pytest.mark.parametrize(
    ("record_type", "field"),
    [
        (record_type, field)
        for record_type in RECORD_TYPES
        for field in [*COMMON_FIELDS, *OWN_REQUIRED_FIELDS[record_type]]
    ],
)
def test_required_field_is_required(record_type, field):
    record = without(record_type, field)
    found = [e.message for e in validator(record_type).iter_errors(record)]
    assert f"'{field}' is a required property" in found
    assert not validator("record").is_valid(record)


@pytest.mark.parametrize("record_type", RECORD_TYPES)
def test_unknown_field_is_rejected(record_type):
    found = errors(changed(record_type, hidden="x"))
    assert any("'hidden' was unexpected" in message for message in found)


@pytest.mark.parametrize(("make", "path", "required"), NESTED_OBJECTS, ids=NESTED_IDS)
def test_nested_object_is_valid_then_rejects_an_unknown_field(make, path, required):
    record = make()
    assert errors(record) == []
    inside(record, path)["hidden"] = "x"
    assert errors(record)


@pytest.mark.parametrize(
    ("make", "path", "field"),
    [
        pytest.param(make, path, field, id=f"{name}.{field}")
        for (make, path, required), name in zip(NESTED_OBJECTS, NESTED_IDS, strict=True)
        for field in required
    ],
)
def test_nested_object_requires_its_field(make, path, field):
    record = make()
    del inside(record, path)[field]
    assert errors(record)


@pytest.mark.parametrize("record_type", RECORD_TYPES)
def test_another_types_schema_rejects_the_record(record_type):
    other = RECORD_TYPES[(RECORD_TYPES.index(record_type) + 1) % len(RECORD_TYPES)]
    assert not validator(other).is_valid(example(record_type))


@pytest.mark.parametrize(
    "bad_id",
    [
        "3C751B80-182D-5BF6-9388-5D6B35D3B992",  # uppercase
        "3c751b80-182d-4bf6-9388-5d6b35d3b992",  # version 4
        "3c751b80-182d-5bf6-7388-5d6b35d3b992",  # not the RFC 9562 variant
        "3c751b80182d5bf693885d6b35d3b992",  # no hyphens
    ],
)
def test_id_must_be_a_lowercase_uuid_of_version_5_or_7(bad_id):
    assert errors(changed("document", id=bad_id))


@pytest.mark.parametrize(
    "bad_time",
    [
        "2026-11-04T10:12:00",  # no time zone
        "2026-11-04 10:12:00+09:00",  # space for T
        "2026-11-04",  # date only
        "2026-11-04T10:12:00.Z",  # empty fraction
        "2026-11-04T10:12:00.1234567890Z",  # ten fractional digits
        "2026-13-04T10:12:00Z",  # month 13
        "2026-11-32T10:12:00Z",  # day 32
        "2026-11-04T24:12:00Z",  # hour 24
        "2026-11-04T10:60:00Z",  # minute 60
        "2026-11-04T10:12:60Z",  # second 60
        "2026-11-04T10:12:00+24:00",  # offset hour 24
        "2026-11-04T10:12:00+09:60",  # offset minute 60
        "0000-11-04T10:12:00Z",  # year 0
    ],
)
def test_timestamp_pattern_rejects_a_malformed_or_out_of_range_time(bad_time):
    """The pattern alone must reject these, for validators that ignore format."""
    schema = SCHEMAS["document.schema.json"]
    pattern_only = Draft202012Validator(schema, registry=REGISTRY)
    record = changed("document", occurred_at=bad_time)

    assert not pattern_only.is_valid(record)
    assert errors(record)


def test_format_check_rejects_a_day_the_month_does_not_have():
    assert errors(changed("document", occurred_at="2026-02-30T10:12:00Z"))
    assert errors(changed("document", occurred_at="2027-02-29T10:12:00Z"))


def test_the_first_year_is_0001():
    assert errors(changed("document", occurred_at="0001-01-01T00:00:00Z")) == []
    assert errors(changed("document", occurred_at="0000-12-31T23:59:59Z"))


@pytest.mark.parametrize(
    "good_time",
    [
        "2026-11-04T01:12:00Z",
        "2026-11-04T10:12:00.250+09:00",
        "2026-11-04T10:12:00.123456789-23:59",
        "2028-02-29T23:59:59Z",
    ],
)
def test_timestamp_accepts_utc_offsets_and_fractional_seconds(good_time):
    assert errors(changed("document", occurred_at=good_time)) == []


def with_trailing_newline():
    """Yield valid records with a newline added at the end of one string."""
    for field in ("id", "cell_id", "occurred_at", "recorded_at"):
        yield field, changed("document", **{field: example("document")[field] + "\n"})
    yield "kind", changed("source", kind="onedrive\n")
    yield "salt", changed("event", salt="0" * 64 + "\n")
    yield "unset", changed("event", action="relabeled", changes={"unset": ["hold\n"]})
    yield "label name", changed("document", labels={"x-project\n": "A-104"})
    person = example("person")
    person["identifiers"][0]["scheme"] += "\n"
    yield "scheme", person
    for field in ("ocfl_object", "version", "digest"):
        version = example("version")
        version["content"][field] += "\n"
        yield f"content.{field}", version


@pytest.mark.parametrize(
    "record",
    [pytest.param(record, id=name) for name, record in with_trailing_newline()],
)
def test_trailing_newline_is_rejected(record):
    assert errors(record)


def test_spec_version_must_be_0_1():
    assert errors(changed("document", spec_version="0.2"))


def test_labels_accept_custom_x_labels_and_reject_other_unknown_labels():
    assert errors(changed("document", labels={"x-project": "A-104"})) == []
    assert errors(changed("document", labels={"x-cost_centre-2": 7})) == []
    assert errors(changed("document", labels={"project": "A-104"}))
    assert errors(changed("document", labels={"xproject": "A-104"}))
    assert errors(changed("document", labels={"x-": "A-104"}))
    assert errors(changed("document", labels={"x-Project": "A-104"}))
    assert errors(changed("document", labels={"x--project": "A-104"}))
    assert errors(changed("document", labels={"x-_project": "A-104"}))
    assert errors(changed("document", labels={"confidentiality": "secret"}))


def test_consent_is_a_custom_label_only():
    assert errors(changed("document", labels={"x-consent": "granted"})) == []
    assert errors(changed("document", labels={"consent": "granted"}))


def test_retention_label_names_a_policy_and_may_give_a_delete_after_time():
    def with_retention(retention):
        return errors(changed("version", labels={"retention": retention}))

    assert with_retention({"policy": "quotes-7y"}) == []
    delete_after = "2033-11-06T00:00:00+09:00"
    assert with_retention({"policy": "quotes-7y", "delete_after": delete_after}) == []
    assert with_retention("7y")
    assert with_retention({"delete_after": delete_after})
    assert with_retention({"policy": ""})
    assert with_retention({"policy": "quotes-7y", "delete_after": "2033-11-06"})
    assert with_retention({"policy": "quotes-7y", "years": 7})


def test_hold_label_lists_one_or_more_distinct_references():
    def with_hold(hold):
        return errors(changed("version", labels={"hold": hold}))

    assert with_hold(["LH-12"]) == []
    assert with_hold(["LH-12", "LH-15"]) == []
    assert with_hold([])
    assert with_hold("LH-12")
    assert with_hold([""])
    assert with_hold(["LH-12", "LH-12"])


@pytest.mark.parametrize("record_type", RECORD_TYPES)
def test_hold_label_is_allowed_only_on_a_version_or_a_document(record_type):
    found = errors(changed(record_type, labels={"hold": ["LH-12"]}))

    assert (found == []) == (record_type in ("version", "document"))


def test_version_content_can_be_referenced_or_a_fingerprint():
    assert errors(version_referenced()) == []
    assert errors(version_fingerprint()) == []


@pytest.mark.parametrize(
    "content",
    [
        {"kind": "fingerprint", "digest": "sha256:" + "0" * 64},
        {"kind": "fingerprint", "digest": "0" * 128},  # no algorithm name
        {
            "kind": "referenced",
            "uri": "quotes.git",  # no scheme
            "version_id": "9fceb02",
            "digest": DIGEST,
        },
        {
            "kind": "embedded",
            "ocfl_object": "3c751b80-182d-5bf6-9388-5d6b35d3b992",  # no urn:uuid:
            "version": "v2",
            "path": "a.xlsx",
            "digest": DIGEST,
        },
        {
            "kind": "embedded",
            "ocfl_object": "urn:uuid:3c751b80-182d-5bf6-9388-5d6b35d3b992",
            "version": "2",  # not an OCFL version directory name
            "path": "a.xlsx",
            "digest": DIGEST,
        },
        {
            "kind": "embedded",
            "ocfl_object": "urn:uuid:3c751b80-182d-5bf6-9388-5d6b35d3b992",
            "version": "v",  # no number
            "path": "a.xlsx",
            "digest": DIGEST,
        },
        {"kind": "copied", "digest": DIGEST},
    ],
)
def test_version_content_rejects_a_malformed_pointer(content):
    assert errors(changed("version", content=content))


@pytest.mark.parametrize(
    ("uri", "valid"),
    [
        ("https://files.example.co.jp/%E5%96%B6%E6%A5%AD/a.xlsx?v=3#p1", True),
        ("s3://bucket/a+b(1)!$&'*,;=~._-@[x]", True),
        ("git+ssh://git@git.example.co.jp:22/sales/quotes.git", True),
        ("file:///srv/git/quotes.git", True),
        ("https://files.example.co.jp/営業/a.xlsx", False),
        ("https://example.com/a b", False),
        ("https://example.com/100%", False),
        ("https://example.com/%zz", False),
        ('https://example.com/"a"', False),
        ("https://example.com/a\\b", False),
        ("https://example.com/a\n", False),
        ("1https://example.com/", False),
        ("://example.com/", False),
        (" https://example.com/", False),
        ("https:", False),
        ("", False),
    ],
)
def test_referenced_uri_has_a_scheme_and_only_rfc_3986_characters(uri, valid):
    version = version_referenced()
    version["content"]["uri"] = uri
    assert (errors(version) == []) == valid


def test_the_only_format_in_the_schemas_is_date_time():
    # Whether a validator checks any other format depends on its library.
    def formats(node) -> set[str]:
        if isinstance(node, list):
            return {f for item in node for f in formats(item)}
        if not isinstance(node, dict):
            return set()
        own = {node["format"]} if isinstance(node.get("format"), str) else set()
        return own | {f for value in node.values() for f in formats(value)}

    assert formats(list(SCHEMAS.values())) == {"date-time"}


def embedded(**fields) -> dict:
    """Return the Version example with fields changed in its content pointer."""
    version = example("version")
    assert version["content"]["kind"] == "embedded"
    version["content"].update(fields)
    return version


@pytest.mark.parametrize("name", ["v1", "v2", "v10", "v123456"])
def test_embedded_pointer_takes_an_ocfl_version_from_v1_up(name):
    assert errors(embedded(version=name)) == []


@pytest.mark.parametrize(
    "name", ["v0", "v01", "v002", "V2", "v2a", "v-1", "v 2", "", "xv2", "v0v2"]
)
def test_embedded_pointer_rejects_a_padded_or_malformed_ocfl_version(name):
    assert errors(embedded(version=name))


@pytest.mark.parametrize(
    "path",
    [
        "見積書_v3.xlsx",
        "a",
        ".hidden",
        "a..b",
        "最新版 修正 (2).docx",
        "console.txt",
        "com10.txt",
        "aux1",
        "nul_report.csv",
        "icon.png",  # ends its stem with a device name
        "falcon.txt",
        "COM0.txt",  # Windows reserves COM1 to COM9 only
        "LPT0",
        "CONIN",
        "conout.txt",
        "console$.txt",
        "nul a.txt",  # Windows reserves a name with only spaces before the dot
        " nul.txt",
        "x" * 255,
    ],
)
def test_embedded_pointer_takes_a_portable_file_name(path):
    assert errors(embedded(path=path)) == []


@pytest.mark.parametrize("path", ["", ".", "..", "...", "a/b", "/a", "a/", "/"])
def test_embedded_pointer_rejects_a_path_that_is_not_one_element(path):
    assert errors(embedded(path=path))


@pytest.mark.parametrize(
    "character", list('"*:<>?\\|%') + ["\x00", "\t", "\n", "\x1f", "\x7f"]
)
def test_embedded_pointer_rejects_a_reserved_or_control_character(character):
    assert errors(embedded(path=f"a{character}b.txt"))
    assert errors(embedded(path=f"{character}b.txt"))
    assert errors(embedded(path=f"a{character}"))


@pytest.mark.parametrize("path", ["report.", "report ", "report.txt ", "a. ", " ."])
def test_embedded_pointer_rejects_a_trailing_space_or_dot(path):
    assert errors(embedded(path=path))


def test_embedded_pointer_takes_the_names_that_bagit_python_reads():
    # It splits the lines of a manifest with splitlines, and strips each of them.
    def is_read(name):
        return name.splitlines() == [name] and name.strip() == name

    pointer = SCHEMAS["version.schema.json"]["$defs"]["embedded"]["properties"]
    patterns = [re.compile(form["pattern"]) for form in pointer["path"]["not"]["anyOf"]]
    refused = {"inside": set(), "last": set()}
    for code in range(sys.maxunicode + 1):
        character = chr(code)
        for place, name in (("inside", f"a{character}b"), ("last", f"a{character}")):
            if any(pattern.search(name) for pattern in patterns):
                refused[place].add(character)
            else:
                assert is_read(name), hex(code)
    # No other character is refused.
    reserved = set('"*/:<>?\\|%\x7f\x85\u2028\u2029') | set(map(chr, range(0x20)))
    assert refused["inside"] == reserved
    assert all(character.isspace() for character in refused["last"] - reserved - {"."})


@pytest.mark.parametrize(
    "path",
    ["CON", "con", "Prn", "AUX", "nul", "COM1", "com9", "LPT1", "lpt9"]
    + ["CON.txt", "nul.tar.gz", "Com3.log", "lpt1.x"]
    + ["COM¹", "com²", "COM³.txt", "LPT¹", "lpt².txt", "Lpt³.log"]
    + ["CONIN$", "conin$.txt", "ConOut$", "CONOUT$.log"]
    + ["nul .txt", "Con  .tar.gz", "COM¹ .txt", "conin$ .x"],
)
def test_embedded_pointer_rejects_a_windows_device_name(path):
    assert errors(embedded(path=path))


def test_embedded_pointer_rejects_a_path_longer_than_255_characters():
    assert errors(embedded(path="x" * 256))


def test_access_entry_needs_a_principal_unless_it_is_anyone():
    assert errors(changed("version", access=[{"principal_kind": "anyone"}])) == []
    assert errors(changed("version", access=[{"principal_kind": "user"}]))
    assert errors(
        changed("version", access=[{"principal_kind": "anyone", "principal": "x"}])
    )
    assert errors(
        changed("version", access=[{"principal_kind": "robot", "principal": "x"}])
    )


def test_only_an_access_entry_for_a_user_has_a_person():
    def entry(kind, **more):
        return changed("version", access=[{"principal_kind": kind, **more}])

    assert errors(entry("user", principal="x", person_id=UUID_V5)) == []
    for kind in ("group", "domain"):
        assert errors(entry(kind, principal="x")) == []
        assert errors(entry(kind, principal="x", person_id=UUID_V5))
    assert errors(entry("anyone", person_id=UUID_V5))


def test_source_kind_and_identifier_scheme_are_lowercase_names():
    assert errors(changed("source", kind="sharepoint_2")) == []
    assert errors(changed("source", kind="Onedrive"))
    assert errors(changed("source", kind="oneDrive"))
    assert errors(changed("source", kind="1drive"))
    assert errors(changed("source", kind="one-drive"))
    person = example("person")
    person["identifiers"][0]["scheme"] = "E-mail"
    assert errors(person)


def test_similarity_is_required_for_near_duplicates_and_forbidden_otherwise():
    near = changed("edge", relation="near_duplicate_of")
    assert errors(near)
    near["similarity"] = 0.93
    assert errors(near) == []
    assert errors(changed("edge", relation="near_duplicate_of", similarity=1.2))
    assert errors(changed("edge", relation="near_duplicate_of", similarity=-0.1))
    assert errors(changed("edge", relation="duplicate_of", similarity=1))


def test_edge_can_be_decided_by_a_person_and_needs_evidence():
    assert errors(edge_decided_by_person()) == []
    assert errors(changed("edge", relation="copied_from"))
    assert errors(changed("edge", evidence=[]))
    assert errors(changed("edge", evidence=[{}]))


@pytest.mark.parametrize("record_type", RECORD_TYPES)
def test_record_has_a_seq_which_is_a_whole_number_from_0(record_type):
    for good in (0, 1, 2**53 - 1):
        assert errors(changed(record_type, seq=good)) == []
    for bad in (-1, 1.5, "1", None):
        assert errors(changed(record_type, seq=bad))


@pytest.mark.parametrize("record_type", RECORD_TYPES)
def test_record_has_a_salt_of_64_lowercase_hex_digits(record_type):
    assert errors(changed(record_type, salt="0123456789abcdef" * 4)) == []
    for bad in ("", "0" * 63, "0" * 65, "A" * 64, "g" * 64, 0, None):
        assert errors(changed(record_type, salt=bad))


def test_examples_have_different_positions_and_different_salts():
    for field in ("seq", "salt"):
        assert len({example(name)[field] for name in RECORD_TYPES}) == 8


@pytest.mark.parametrize("record_type", RECORD_TYPES)
def test_no_record_has_the_fields_of_the_hash_chain_that_the_tree_replaced(record_type):
    assert errors(changed(record_type, prev_hash=DIGEST))


def test_leaf_hash_covers_every_field_and_not_how_the_record_is_written_down():
    event = example("event")
    reordered = dict(reversed(event.items()))

    assert list(reordered) != list(event)
    assert leaf_hash(reordered) == leaf_hash(event)
    for name in event:
        assert leaf_hash({**event, name: "0"}) != leaf_hash(event)


def test_event_action_must_be_a_known_action():
    assert errors(changed("event", action="deleted"))


def test_event_recipients_are_distinct():
    assert errors(changed("event", recipients=[UUID_V5, UUID_V5]))


def relabeled(changes: dict) -> list[str]:
    return errors(changed("event", action="relabeled", changes=changes))


def test_relabeled_event_sets_or_unsets_labels():
    assert errors(event_relabeled()) == []
    assert relabeled({"set": {"hold": ["LH-12"]}}) == []
    assert relabeled({"unset": ["confidentiality", "retention", "hold"]}) == []
    assert relabeled({"unset": ["x-consent"]}) == []


def test_changes_are_required_for_relabeled_and_forbidden_otherwise():
    assert errors(changed("event", action="relabeled"))
    changes = {"set": {"confidentiality": "restricted"}}
    assert errors(changed("event", action="sent_external", changes=changes))


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"set": {}},
        {"unset": []},
        {"set": {"confidentiality": "secret"}},
        {"set": {"consent": "granted"}},
        {"set": {"retention": "7y"}},
        {"unset": ["project"]},
        {"unset": ["consent"]},
        {"unset": ["x-"]},
        {"unset": ["x-Project"]},
        {"unset": ["x--project"]},
        {"unset": ["x-_project"]},
        {"unset": ["x-project", "x-project"]},
    ],
)
def test_relabeled_event_rejects_malformed_changes(changes):
    assert relabeled(changes)


def test_embedded_event_has_an_embedded_pointer():
    assert errors(event_embedded()) == []
    for other in (version_referenced(), version_fingerprint()):
        assert errors({**event_embedded(), "content": other["content"]})
    for name in ("content", "actor_id"):
        event = event_embedded()
        del event[name]
        assert errors(event)


def test_only_an_embedded_event_has_content():
    content = example("version")["content"]
    assert errors(changed("event", content=content))
    assert errors({**event_relabeled(), "content": content})


def test_embedded_event_has_no_source_and_no_changes():
    event = event_embedded()
    assert errors({**event, "source_id": UUID_V5})
    assert errors({**event, "changes": event_relabeled()["changes"]})


def test_inferred_reason_takes_a_confidence_level_and_real_evidence():
    assert errors(decision_inferred()) == []

    def with_reason(**fields):
        record = decision_inferred()
        record["reason"].update(fields)
        return errors(record)

    assert with_reason(evidence=[])
    assert with_reason(confidence=0.7)
    assert with_reason(stated_by=UUID_V5)
    assert with_reason(kind="guessed")


def test_tombstone_needs_a_known_method_and_policy_kind():
    assert errors(changed("tombstone", method="deleted"))
    assert errors(changed("tombstone", policy={"kind": "cleanup"}))


def test_only_a_retention_tombstone_must_name_the_policy():
    assert errors(tombstone_by_retention()) == []
    assert errors(changed("tombstone", policy={"kind": "deletion_request"})) == []


def test_person_needs_at_least_one_identifier():
    assert errors(changed("person", identifiers=[]))


def test_examples_follow_the_identifier_rules_of_spec_section_3_1():
    source, document, version = (
        example("source"),
        example("document"),
        example("version"),
    )
    person, event, edge = example("person"), example("event"), example("edge")
    cell = uuid.UUID(source["cell_id"])
    source_id = uuid.UUID(source["id"])
    document_id = uuid.UUID(document["id"])
    identifier = person["identifiers"][0]

    expected = {
        "source": uuid.uuid5(cell, f"source:{source['kind']}:{source['account']}"),
        "document": uuid.uuid5(source_id, f"document:{document['native_id']}"),
        "version": uuid.uuid5(document_id, f"version:{version['native_id']}"),
        "person": uuid.uuid5(
            source_id, f"person:{identifier['scheme']}:{identifier['value']}"
        ),
        "edge": uuid.uuid5(
            cell,
            f"edge:{edge['relation']}:{edge['subject_id']}:{edge['object_id']}"
            f":{edge['decided_by']['rule']}",
        ),
    }

    assert document["source_id"] == source["id"] == event["source_id"]
    assert version["document_id"] == document["id"]
    assert version["content"]["ocfl_object"] == f"urn:uuid:{document['id']}"
    assert edge["subject_id"] == version["id"] == event["target_id"]
    assert {name: example(name)["id"] for name in expected} == {
        name: str(value) for name, value in expected.items()
    }
    assert cell.version == 7
    assert uuid.UUID(example("decision")["id"]).version == 7
    assert uuid.UUID(example("tombstone")["id"]).version == 7
