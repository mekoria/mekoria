"""The Pydantic models, against the schemas of the spec and its examples."""

import copy
import inspect
import json
import random
import subprocess
import sys
from collections import ChainMap
from collections.abc import Callable
from functools import cached_property, partial
from itertools import count, takewhile

import pytest
import spec_support
from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from spec_support import RECORD_TYPES, SCHEMAS, UUID_V5, UUID_V7, example, validator
from test_spec_schema import (
    NESTED_OBJECTS,
    event_embedded,
    event_relabeled,
    tombstone_by_retention,
)
from test_values import mutate, places, samples

from mekoria import models
from mekoria.errors import LimitReached, NotIJson
from mekoria.models import (
    Document,
    Edge,
    Embedded,
    Evidence,
    Fingerprint,
    InferredReason,
    Labels,
    PersonDecided,
    Record,
    Referenced,
    RuleDecided,
    StatedReason,
    Version,
    read_record,
    record_from_dict,
)
from mekoria.rules import (
    broken_rules,
    can_be_held,
    can_be_withdrawn,
    id_name,
    references,
    uuid5,
)
from mekoria.values import Limits, canonical, parse

MODELS = {name: getattr(models, name.capitalize()) for name in RECORD_TYPES}
SCHEMA_OF = {name: validator(name) for name in RECORD_TYPES}
HAS_EXTRA_OPTION = all(
    "extra" in inspect.signature(method).parameters
    for method in (BaseModel.model_validate, TypeAdapter.validate_json)
)


def with_its_id(record: dict) -> dict:
    """Return the record with the id that section 3.1 gives it, if it gives one."""
    named = id_name(record)
    return {**record, "id": uuid5(*named)} if named else record


def all_samples() -> list[dict]:
    found = [record for name, record in samples() if name in RECORD_TYPES]
    found += [make() for make, _, _ in NESTED_OBJECTS]
    return [with_its_id(record) for record in found]


def accepts(record: dict) -> bool:
    try:
        record_from_dict(record)
    except ValueError:
        return False
    return True


def follows_the_rules(record: dict) -> bool:
    """Tell whether a record that its schema accepts follows the other rules."""
    try:
        parse(json.dumps(record).encode(), Limits())
    except NotIJson:
        return False
    if record["cell_id"][14] != "7" or list(broken_rules(record)):
        return False
    return all(named != record["id"] for _, named in references(record))


def follows_the_schema(record: dict) -> bool:
    # record.schema.json gives the same answer, and is eight times as slow.
    name = record.get("type")
    return name in RECORD_TYPES and SCHEMA_OF[name].is_valid(record)


def check_agreement(record: dict) -> bool:
    """Compare a model with the schema and the rules, and return what both say."""
    expected = follows_the_schema(record) and follows_the_rules(record)
    assert accepts(record) == expected, record
    if expected:
        assert canonical(record_from_dict(record).to_dict()) == canonical(record)
    return expected


@pytest.mark.parametrize("record_type", RECORD_TYPES)
def test_fields_are_those_of_the_schema(record_type):
    schema = SCHEMAS[f"{record_type}.schema.json"]
    common = SCHEMAS["common.schema.json"]["$defs"]["record"]
    fields = MODELS[record_type].model_fields

    assert fields.keys() == common["properties"].keys() | schema["properties"].keys()
    # Code may leave out the two fields that have one value only.
    required = {name for name, field in fields.items() if field.is_required()}
    assert required | {"type", "spec_version"} == {
        *common["required"],
        *schema["required"],
    }


def test_records_are_written_as_they_were_read():
    for record in all_samples():
        read = record_from_dict(record)

        assert type(read) is MODELS[record["type"]]
        assert canonical(read.to_dict()) == canonical(record)
        assert read_record(read.to_json().encode()) == read
        assert "\n" not in read.to_json()


def json_of(thing: BaseModel) -> str:
    return json.dumps(thing.model_dump(mode="json"), ensure_ascii=False)


def test_the_json_is_what_pydantic_writes():
    """The same values in the same order, which has the custom labels last."""
    labels = {"x-b": [1.5, {"b": None, "a": ""}], "confidentiality": "public"}
    labels["x-a"] = None
    for form in record_forms():
        for record in map(record_from_dict, (form, form | {"labels": labels})):
            assert json.dumps(record.to_dict(), ensure_ascii=False) == json_of(record)
        assert list(record.to_dict()["labels"]) == ["confidentiality", "x-b", "x-a"]


class Quote(Version):
    """A version, as a user of the package could extend it."""

    note: str = Field("", exclude=True)

    @cached_property
    def day(self) -> str:
        return self.occurred_at[:10]


def test_what_is_no_field_of_a_subclass_is_not_written():
    version = record_from_dict(example("version"))
    quote = Quote.model_validate({**example("version"), "note": "call them"})
    assert quote.day == version.occurred_at[:10]

    assert quote.note == "call them"
    assert quote.to_dict() == version.to_dict()
    assert quote.leaf_hash() == version.leaf_hash()


def test_models_agree_with_the_schemas_on_changed_records():
    rng = random.Random(8)
    records = all_samples()
    pool = [container[key] for record in records for container, key in places(record)]
    accepted = 0
    for record in records:
        assert check_agreement(record)
        for _ in range(150):
            changed = mutate(record, pool, rng)
            if rng.randrange(3) == 0:
                changed = mutate(changed, pool, rng)
            if follows_the_schema(changed):
                changed = with_its_id(changed)
            accepted += check_agreement(changed)
    # Both answers came up often enough to compare.
    assert accepted > 500


def record_forms() -> list[dict]:
    """Return a record of each form that the schemas allow, with every field."""
    changes = {"set": {"x-a": None, "hold": ["LH-1"]}, "unset": ["x-b", "retention"]}
    labels = {"confidentiality": "public", "hold": ["LH-1", "LH-2"], "x-a": None}
    stated = [{"record_id": UUID_V5, "description": "It has the same text."}]
    forms = [example(name) for name in RECORD_TYPES]
    forms += [make() for make, _, _ in NESTED_OBJECTS]
    forms += [
        {**example("document"), "labels": labels},
        {**example("version"), "labels": labels},
        {**example("version"), "access": [{"principal_kind": "anyone"}]},
        *(
            {
                **example("version"),
                "access": [{"principal_kind": kind, "principal": "x"} | more],
            }
            for kind, more in (("user", {"person_id": UUID_V5}), ("group", {}))
        ),
        {**event_relabeled(), "changes": changes, "labels": {"x-a": [None]}},
        {
            **example("edge"),
            "relation": "near_duplicate_of",
            "similarity": 0.5,
            "evidence": stated,
            "decided_by": {"kind": "rule", "rule": "a", "rule_version": "1"},
        },
    ]
    return [with_its_id(record) for record in forms]


def test_models_agree_with_the_schemas_on_every_place():
    values = ["", "x", "x\n", "﷐", "0.5", 0, 1, 1.5, -0.5, True, None, [], {}]
    accepted = 0
    for record in record_forms():
        assert check_agreement(record)
        for index in range(len(places(record))):
            original = places(record)[index]
            current = original[0][original[1]]
            others = [*values, [current], [current, current], {"x": current}]
            if isinstance(current, str):
                others += [current + "\n", " " + current]
            for other in [*others, "delete"]:
                changed = copy.deepcopy(record)
                container, key = places(changed)[index]
                if other == "delete":
                    del container[key]
                else:
                    container[key] = other
                if follows_the_schema(changed):
                    changed = with_its_id(changed)
                accepted += check_agreement(changed)
    assert accepted > 500


def version_with(**content) -> dict:
    record = example("version")
    record["content"] = {**record["content"], **content}
    return record


@pytest.mark.parametrize("name", ["a/b", "CON", "a%b", "見" * 86, "e\u0301", "a\n"])
def test_a_version_can_have_a_filename_that_no_content_file_has(name):
    """The record keeps the name that the source gives (section 7.3)."""
    assert check_agreement({**example("version"), "filename": name})


@pytest.mark.parametrize(
    "uri",
    [
        *("https://example.com/a?b=c#d", "urn:x", "s3:%E8%A6%8B", "g+i.t-1:[]!$&'()*"),
        *("", ":", "a:", "1a:b", "a:b c", "a:見", "a:%", "a:%g0", "a:b\n", "a:\\"),
    ],
)
def test_uris_agree_with_the_schema(uri):
    record = example("version")
    record["content"] = {
        "kind": "referenced",
        "uri": uri,
        "version_id": "1",
        "digest": spec_support.DIGEST,
    }
    check_agreement(record)


@pytest.mark.parametrize(
    "time",
    [
        *("2026-11-06T17:00:00Z", "2024-02-29T00:00:00.123456789-23:59"),
        *("2026-02-29T00:00:00Z", "2026-11-06T17:00:60Z", "2026-11-06T24:00:00Z"),
        *("2026-11-06t17:00:00Z", "2026-11-06T17:00:00", "2026-11-06T17:00:00.Z"),
        *("2026-11-06T17:00:00.1234567890Z", "2026-11-06T17:00:00Z\n", "2026-11-06"),
        *("2026-11-06T17:00:00+24:00", "٢026-11-06T17:00:00Z", "0000-01-01T00:00:00Z"),
    ],
)
def test_timestamps_agree_with_the_schema(time):
    check_agreement({**example("document"), "occurred_at": time})


def test_text_is_i_json():
    for text in ("\ud800", "\ufdd0", "\U0001ffff"):
        assert not accepts({**example("version"), "location": text})
        assert not accepts(version_with(path=text))
        for label in (text, [text], {text: 1}):
            assert not accepts({**example("version"), "labels": {"x-a": label}})


def test_custom_labels_are_i_json_values():
    for value in (None, True, 2**53 - 1, 0.5, "", [None], {"": {"a": None}}):
        record = {**example("version"), "labels": {"x-a": value}}
        assert check_agreement(record)
    for value in (2**53, -(2**53), 1e300, float("nan"), float("inf"), [2**53], b"a"):
        with pytest.raises(ValidationError):
            Labels(**{"x-a": value})


def test_custom_labels_cannot_change():
    value = {"a": [1]}
    labels = Labels(confidentiality="internal", **{"x-a": value})
    value["a"].append(2)

    for copied in (
        *(labels.custom, labels.model_extra, labels.to_dict(), labels.model_dump()),
        *(dict(labels), {"x-a": getattr(labels, "x-a")}),
    ):
        assert copied["x-a"] == {"a": [1]}
        copied["x-a"]["a"].append(2)
        copied["not a label"] = 1
    assert labels.to_dict() == {"confidentiality": "internal", "x-a": {"a": [1]}}
    named = {"confidentiality", "retention", "hold", "withdrawn"}
    assert dict(labels).keys() == named | {"x-a"}
    assert not hasattr(labels, "x-b")


@pytest.mark.parametrize("name", ["x-", "x-a!", "x--a", "x-aA", "x-a\n", "X-a", "x_a"])
def test_label_names(name):
    for label in (name, "x-a-_1", "x-1"):
        ok = check_agreement({**example("version"), "labels": {label: 1}})
        changes = {"unset": [label]}
        assert check_agreement({**event_relabeled(), "changes": changes}) == ok
        assert ok == (label != name)


# Written out here, so that the answers do not come from mekoria.rules.
PERSON_DECIDED = {"kind": "person", "person_id": example("person")["id"]}
DELETION = {"kind": "deletion_request"}


@pytest.mark.parametrize(
    ("record", "accepted"),
    [
        ({**example("edge"), "decided_by": PERSON_DECIDED, "id": UUID_V7}, True),
        ({**example("edge"), "decided_by": PERSON_DECIDED, "id": UUID_V5}, True),
        ({**example("edge"), "id": UUID_V7}, False),
        ({**example("edge"), "id": UUID_V5}, False),
        ({**example("source"), "id": UUID_V7}, False),
        ({**example("event"), "id": UUID_V7}, False),
        ({**example("event"), "id": UUID_V5}, True),
        ({**example("tombstone"), "policy": DELETION, "id": UUID_V7}, True),
        ({**example("tombstone"), "policy": DELETION, "id": UUID_V5}, False),
        ({**tombstone_by_retention(), "id": UUID_V7}, True),
        ({**tombstone_by_retention(), "id": UUID_V5}, False),
        # The clock of the cell can step back between the two times.
        (
            {
                **example("tombstone"),
                "occurred_at": "2026-12-01T00:00:00Z",
                "recorded_at": "2026-11-30T00:00:00Z",
            },
            True,
        ),
        # A pointer had these in version 0.1 of the spec.
        (version_with(version="v1"), False),
        (version_with(path="content"), False),
        (version_with(ocfl_object=f"urn:uuid:{example('version')['id']}"), False),
        ({**example("person"), "identifiers": []}, False),
    ],
)
def test_whether_a_record_is_accepted(record, accepted):
    assert check_agreement(record) == accepted


@pytest.mark.parametrize("kind", ["a-b", "a_b", "a1", "1a", "A", "_a", "a.b"])
def test_names_agree_with_the_schema(kind):
    check_agreement(with_its_id({**example("source"), "kind": kind}))
    identifiers = [{"scheme": kind, "value": "a"}]
    check_agreement(with_its_id({**example("person"), "identifiers": identifiers}))


def test_source_breaks_both_rules_for_its_id():
    broken = list(broken_rules({**example("source"), "id": UUID_V7}))
    assert [check for check, _ in broken] == ["id-version", "id-name"]


def fields(thing) -> dict:
    return {name: getattr(thing, name) for name in type(thing).model_fields}


def test_object_inside_a_record_is_checked_again():
    version = record_from_dict(example("version"))
    unchecked = Embedded.model_construct(**{**fields(version.content), "digest": "00"})
    with pytest.raises(ValidationError, match="digest"):
        Version(**{**fields(version), "content": unchecked})
    same = Version(**fields(version))
    assert same == version


def test_a_required_field_that_nobody_checked_is_written_as_null():
    version = record_from_dict(example("version"))
    unchecked = Version.model_construct(**{**fields(version), "document_id": None})
    assert unchecked.to_dict() == {**version.to_dict(), "document_id": None}


def test_copy_is_checked():
    event = record_from_dict({**event_relabeled(), "labels": {"x-a": [1]}})
    assert event.model_copy() == event == event.model_copy(deep=True)
    changed = event.model_copy(update={"action": "created", "changes": None})
    assert "changes" not in changed.to_dict()
    assert changed.to_dict()["labels"] == {"x-a": [1]}
    for update in ({"id": "no"}, {"action": "created"}, {"other": 1}, {"type": "a"}):
        with pytest.raises(ValidationError):
            event.model_copy(update=update)
    labels = event.labels.model_copy(update={"x-b": 1})
    assert labels.to_dict() == {"x-a": [1], "x-b": 1}


def test_json_is_read_as_strictly_by_pydantic():
    good = record_from_dict(example("version"))
    line = good.to_json()
    for text in (line, line.encode(), bytearray(line.encode())):
        assert Version.model_validate_json(text) == good
    assert TypeAdapter(Version).validate_json(line) == good
    for old, new in (
        ('"type":"version",', ""),
        ('"filename":"見積書_v3.xlsx"', '"filename":null'),
    ):
        assert old in line
        with pytest.raises(ValidationError):
            Version.model_validate_json(line.replace(old, new))
        with pytest.raises(ValidationError):
            TypeAdapter(Version).validate_json(line.replace(old, new))
    with pytest.raises(NotIJson):
        Version.model_validate_json(line.replace("{", '{"type":"version",', 1))
    for bad in (" " + line, line + "\r\n", line.replace(",", ",\n", 1)):
        with pytest.raises(ValueError, match="white space|more than one line"):
            Version.model_validate_json(bad)
    for method in (Version.parse_raw, Version.parse_file):
        with pytest.raises(TypeError, match="use model_validate_json"):
            method(line)


def test_options_of_pydantic_do_not_loosen_the_reading_of_json():
    good = record_from_dict(example("version"))
    line = good.to_json()
    options = {"strict": False, "extra": "ignore", "context": None, "by_name": True}
    assert Version.model_validate_json(line, by_alias=True, **options) == good
    with pytest.raises(TypeError, match="context"):
        Version.model_validate_json(line, context={})
    for old, new in (('"type":"version",', ""), ("{", '{"a":1,'), ('"0.2"', "0.2")):
        assert old in line
        with pytest.raises(ValidationError):
            Version.model_validate_json(line.replace(old, new, 1), **options)
    # Pydantic reads a number from a string unless it is strict.
    for similarity, accepted in ((0.5, True), ("0.5", False)):
        edge = {**example("edge"), "relation": "near_duplicate_of"}
        text = json.dumps(with_its_id({**edge, "similarity": similarity}))
        if accepted:
            assert Edge.model_validate_json(text, **options).similarity == 0.5
        else:
            with pytest.raises(ValidationError, match="similarity"):
                Edge.model_validate_json(text, **options)


@pytest.mark.skipif(not HAS_EXTRA_OPTION, reason="this Pydantic has no extra option")
@pytest.mark.parametrize("extra", ["allow", "ignore", "forbid"])
def test_unknown_field_is_refused_with_every_extra_option(extra):
    record = {**example("version"), "labels": {"confidentiality": "public"}}
    made = Version.model_validate(record, extra=extra)
    assert made == record_from_dict(record)
    assert made.labels.custom == {}
    for changed in (
        {**record, "other": 1},
        version_with(other=1),
        {**record, "labels": {"other": 1}},
    ):
        with pytest.raises(ValidationError):
            Version.model_validate(changed, extra=extra)
        with pytest.raises(ValidationError):
            TypeAdapter(Version).validate_json(json.dumps(changed), extra=extra)
    # A custom label is kept or refused, but never left out without an error.
    labels = {"x-a": 1}
    if extra == "allow":
        assert Labels.model_validate(labels, extra=extra).custom == labels
    else:
        with pytest.raises(ValidationError):
            Labels.model_validate(labels, extra=extra)


def test_record_is_made_with_the_class_of_its_type():
    for name in RECORD_TYPES:
        with pytest.raises(ValidationError, match="class of its type"):
            Record(**example(name))
        assert isinstance(record_from_dict(example(name)), Record)


def test_record_is_a_type_hint_for_pydantic():
    class Batch(BaseModel):
        records: list[Record]

    records = [record_from_dict(example(name)) for name in RECORD_TYPES]
    batch = Batch(records=records)
    assert [type(record) for record in batch.records] == list(map(type, records))
    assert batch.records == records

    version = record_from_dict(example("version"))
    unchecked = Version.model_construct(**{**fields(version), "id": "no"})
    bare = Record.model_construct(**fields(version))
    for bad in (unchecked, bare, example("version"), None):
        with pytest.raises(ValidationError):
            Batch(records=[bad])


def test_field_with_the_type_hint_record_is_written_whole():
    class Holder(BaseModel):
        many: list[Record]
        named: dict[str, Record]
        one: Record | None = None
        either: Version | Record

    records = [record_from_dict(record) for record in record_forms()]
    expected = [record.to_dict() for record in records]
    for record, value in zip(records, expected, strict=True):
        holder = Holder(many=records, named={"a": record}, one=record, either=record)
        whole = {"many": expected, "named": {"a": value}, "one": value, "either": value}
        assert holder.model_dump(mode="json") == whole
        assert json.loads(holder.model_dump_json()) == whole
        assert TypeAdapter(Record).dump_python(record, mode="json") == value
        without = holder.model_dump(mode="json", exclude={"one": {"id"}})
        assert without["one"] == {k: v for k, v in value.items() if k != "id"}


def test_unknown_field_is_refused_in_any_mapping():
    record = example("version")
    given = ChainMap(record)
    assert Version.model_validate(given, strict=False) == record_from_dict(record)
    with pytest.raises(ValidationError):
        Version.model_validate(ChainMap({"other": 1}, record), strict=False)
    if HAS_EXTRA_OPTION:
        with pytest.raises(ValidationError):
            given = ChainMap({"other": 1}, record)
            Version.model_validate(given, strict=False, extra="allow")


def test_kind_can_be_left_out_of_an_object_made_in_code():
    digest = spec_support.DIGEST
    content = {
        name: value
        for name, value in example("version")["content"].items()
        if name != "kind"
    }
    made = [
        Embedded(**content),
        Referenced(uri="urn:a", version_id="1", digest=digest),
        Fingerprint(digest=digest),
        RuleDecided(rule="a"),
        PersonDecided(person_id=UUID_V5),
        StatedReason(text="a", stated_by=UUID_V5),
        InferredReason(
            text="a", evidence=[Evidence(description="b")], confidence="low"
        ),
    ]
    assert [thing.to_dict()["kind"] for thing in made] == [
        *("embedded", "referenced", "fingerprint"),
        *("rule", "person", "stated", "inferred"),
    ]


def objects_in(thing):
    """Yield a model's object and the objects inside it."""
    if isinstance(thing, BaseModel):
        yield thing
        for value in fields(thing).values():
            yield from objects_in(value)
    elif isinstance(thing, tuple):
        for value in thing:
            yield from objects_in(value)


def test_arrays_are_lists_or_tuples():
    found = set()
    for record in record_forms():
        for thing in objects_in(record_from_dict(record)):
            given = fields(thing)
            for name, items in given.items():
                if not isinstance(items, tuple):
                    continue
                found.add(f"{type(thing).__name__}.{name}")
                for good in (items, list(items)):
                    made = type(thing)(**{**given, name: good})
                    assert getattr(made, name) == items
                for bad in (set(items), dict.fromkeys(items), iter(items), "a"):
                    with pytest.raises(ValidationError, match="not a list or a tuple"):
                        type(thing)(**{**given, name: bad})
    assert found == {
        *("Version.access", "Edge.evidence", "Event.recipients", "Person.identifiers"),
        *("Labels.hold", "LabelChanges.unset", "InferredReason.evidence"),
    }


def test_equal_records_have_the_same_json():
    event = example("event")
    yes, one, same = (
        record_from_dict({**event, "labels": {"x-a": [value]}})
        for value in (True, 1, 1.0)
    )
    assert yes != one
    assert one == same
    assert len({yes, one, same}) == 2
    assert one != one.to_dict()
    assert one.labels != one


def test_error_does_not_repeat_a_long_name():
    with pytest.raises(ValidationError) as raised:
        Labels.model_validate({"a" * 10_000: 1})
    assert len(str(raised.value)) < 1000


def test_tombstone_can_be_recorded_at_the_time_of_the_destruction():
    record = example("tombstone")
    assert check_agreement({**record, "occurred_at": record["recorded_at"]})


def test_json_has_the_text_itself():
    assert "見積書_v3.xlsx" in record_from_dict(example("version")).to_json()


@pytest.mark.parametrize("labels", [{}, {"x-a": None, "x-b": {"c": None}}])
def test_record_has_its_leaf_hash(labels):
    for form in record_forms():
        record = {**form, "labels": labels}
        assert record_from_dict(record).leaf_hash() == spec_support.leaf_hash(record)


def interrupt(call: Callable[[], object], at: int) -> bool:
    """Make a call, with a KeyboardInterrupt at one of the lines of Python that it runs,
    as Ctrl-C can raise it. Return whether it runs so many lines.

    Python and Pydantic lose an interrupt in a few places of their own, such as the
    callback of a weak reference. The call then goes on. The package loses none.
    """
    module = None

    def trace(frame, event, _):
        nonlocal at, module
        at -= event == "line"
        if at < 0:
            module = frame.f_globals.get("__name__", "")
            raise KeyboardInterrupt
        return trace

    before = sys.gettrace()
    sys.settrace(trace)
    try:
        call()
    except KeyboardInterrupt:
        pass
    else:
        assert not (module or "").startswith("mekoria"), "the interrupt is lost"
    finally:
        sys.settrace(before)
    return module is not None


@pytest.mark.filterwarnings("ignore::pytest.PytestUnraisableExceptionWarning")
@pytest.mark.parametrize(
    "call",
    [
        lambda record: record.to_dict(),
        lambda record: record.to_json(),
        lambda record: record.leaf_hash(),
        lambda record: record == record.model_copy(),
        lambda record: record_from_dict(record.to_dict()),
        lambda record: read_record(record.to_json().encode()),
    ],
    ids=["to_dict", "to_json", "leaf_hash", "equal", "from_dict", "read"],
)
def test_an_interrupt_is_no_other_error(call):
    """Pydantic turns one in a serializer into a ValueError, which blames the record."""
    for form in record_forms():
        record = record_from_dict(form)
        lines = takewhile(partial(interrupt, partial(call, record)), count())
        assert len(list(lines)) > 5


def test_the_first_hash_imports_nothing():
    """After an interrupt in the import of a codec, Python can be without it."""
    code = """if True:
        import sys
        from mekoria.tree import leaf_hash
        before = set(sys.modules)
        leaf_hash({"é": 1.5})
        print(sorted(set(sys.modules) - before))
    """
    command = [sys.executable, "-c", code]
    done = subprocess.run(command, capture_output=True, text=True, timeout=60)
    assert (done.stdout, done.stderr) == ("[]\n", "")


def test_leaf_hash_covers_the_position_and_the_salt():
    record = example("version")
    others = [{"seq": record["seq"] + 1}, {"salt": "0" * 64}]
    made = [record_from_dict(record | other) for other in [{}, *others]]
    assert len({one.leaf_hash() for one in made}) == 3


def document(**fields) -> Document:
    record = example("document")
    names = (
        *("id", "cell_id", "occurred_at", "recorded_at", "seq", "salt"),
        *("source_id", "native_id"),
    )
    return Document(**{name: record[name] for name in names}, labels=Labels(), **fields)


def test_code_may_leave_out_what_has_one_value():
    made = document()

    assert made.to_dict() == {**example("document"), "labels": {}}
    assert list(made.to_dict())[:3] == ["id", "type", "spec_version"]


def test_code_may_give_none_for_an_absent_field():
    labels = Labels(confidentiality=None, retention=None, hold=None)
    assert labels.to_dict() == {}


@pytest.mark.parametrize("name", ["type", "spec_version"])
def test_read_record_needs_every_field(name):
    record = example("document")
    del record[name]
    assert not accepts(record)


@pytest.mark.parametrize(
    "change",
    [
        lambda record: record.update(filename=None),
        lambda record: record["labels"].update(confidentiality=None),
        lambda record: record["labels"]["retention"].update(delete_after=None),
        lambda record: record["access"][0].update(person_id=None),
    ],
)
def test_read_record_refuses_null_for_an_absent_field(change):
    record = copy.deepcopy(example("version"))
    change(record)
    assert not accepts(record)


def test_record_cannot_change():
    record = record_from_dict(example("version"))
    with pytest.raises(ValidationError):
        record.filename = "other.xlsx"
    with pytest.raises(ValidationError):
        record.labels.confidentiality = "public"
    assert isinstance(record.access, tuple)
    assert len({record, record_from_dict(example("version"))}) == 1


@pytest.mark.parametrize(
    ("record", "message"),
    [
        ({**example("document"), "id": UUID_V5}, "version 5 UUID of 'document:"),
        ({**example("document"), "cell_id": UUID_V5}, "cell_id"),
        ({**example("person"), "labels": {"hold": ["LH-1"]}}, "hold label"),
        (
            {**example("edge"), "labels": {"withdrawn": True}},
            "only a relabeled Event can give the label withdrawn",
        ),
        (
            {
                **event_relabeled(),
                "changes": {"set": {"x-a": 1, "x-b": 1}, "unset": ["x-a"]},
            },
            "x-a is in both set and unset",
        ),
        ({**event_embedded(), "id": UUID_V5}, "version 5 UUID of 'event:embedded:"),
        (
            {
                **example("edge"),
                "id": UUID_V7,
                "decided_by": {"kind": "person", "person_id": UUID_V5},
                "subject_id": UUID_V5,
                "object_id": UUID_V5,
            },
            "subject_id and object_id are the same",
        ),
    ],
)
def test_rule_for_one_record_is_kept(record, message):
    assert not check_agreement(record)
    with pytest.raises(ValidationError, match=message):
        record_from_dict(record)


def naming_itself(record: dict, *path: str | int) -> dict:
    """Return the record with its own id at a place in it."""
    record = copy.deepcopy(record)
    place = record
    for step in path[:-1]:
        place = place[step]
    place[path[-1]] = record["id"]
    return record


INFERRED = {
    **example("decision"),
    "reason": {
        "kind": "inferred",
        "text": "x",
        "evidence": [{"description": "x"}, {"record_id": UUID_V5}],
        "confidence": "low",
    },
}
DECIDED_BY_PERSON = {
    **example("edge"),
    "id": UUID_V7,
    "decided_by": {"kind": "person", "person_id": UUID_V5},
}


@pytest.mark.parametrize(
    ("record", "path"),
    [
        (event_relabeled(), ("target_id",)),
        (example("event"), ("target_id",)),
        (example("event"), ("actor_id",)),
        ({**example("event"), "recipients": [UUID_V5, UUID_V7]}, ("recipients", 1)),
        (DECIDED_BY_PERSON, ("subject_id",)),
        (DECIDED_BY_PERSON, ("object_id",)),
        (DECIDED_BY_PERSON, ("decided_by", "person_id")),
        (
            {**DECIDED_BY_PERSON, "evidence": [{"record_id": UUID_V5}]},
            ("evidence", 0, "record_id"),
        ),
        (example("decision"), ("subject_id",)),
        (example("decision"), ("reason", "stated_by")),
        (INFERRED, ("reason", "evidence", 1, "record_id")),
        (example("tombstone"), ("target_id",)),
        (example("tombstone"), ("actor_id",)),
    ],
)
def test_a_record_does_not_name_itself(record, path):
    assert check_agreement(record)
    changed = naming_itself(record, *path)
    assert not check_agreement(changed)
    with pytest.raises(ValidationError, match=f"{path[-1]}|{path[0]}") as error:
        record_from_dict(changed)
    assert "names the record itself" in str(error.value)


def test_a_text_can_be_the_id_of_its_record():
    record = example("decision")
    assert check_agreement({**record, "statement": record["id"]})


@pytest.mark.parametrize("kind", ["user", "group", "domain", "anyone"])
def test_only_an_access_entry_for_a_user_has_a_person(kind):
    entry = {"principal_kind": kind, "person_id": UUID_V5}
    if kind != "anyone":
        entry["principal"] = "x"
    assert check_agreement({**example("version"), "access": [entry]}) == (
        kind == "user"
    )


@pytest.mark.parametrize(
    ("event", "message"),
    [
        ({**event_embedded(), "source_id": UUID_V5}, "has no source_id"),
        ({**event_embedded(), "action": "approved"}, "content only if it is embedded"),
        ({**event_relabeled(), "action": "embedded"}, "changes only if"),
        (
            {k: v for k, v in event_embedded().items() if k != "content"},
            "content only if it is embedded",
        ),
    ],
)
def test_the_action_of_an_event_says_what_it_has(event, message):
    event = with_its_id(event)
    assert not check_agreement(event)
    with pytest.raises(ValidationError, match=message):
        record_from_dict(event)


@pytest.mark.parametrize("value", [True, False, None, 1, 1.0, 0, "true", [], {}])
def test_the_label_withdrawn_is_only_true(value):
    changes = {"set": {"withdrawn": value}}
    accepted = check_agreement({**event_relabeled(), "changes": changes})
    assert accepted == (value is True)
    # Neither value can be in the labels that a record is written with.
    for name in RECORD_TYPES:
        assert not check_agreement({**example(name), "labels": {"withdrawn": value}})


def test_the_label_withdrawn_is_unset_by_its_name():
    event = {**event_relabeled(), "changes": {"unset": ["withdrawn"]}}
    assert check_agreement(event)
    assert record_from_dict(event).changes.unset == ("withdrawn",)


@pytest.mark.parametrize("record_type", RECORD_TYPES)
def test_which_records_can_have_a_hold(record_type):
    record = {**example(record_type), "labels": {"hold": ["LH-1"]}}
    assert can_be_held(record) == (record_type in ("version", "document"))
    assert check_agreement(record) == can_be_held(record)


@pytest.mark.parametrize("record_type", RECORD_TYPES)
def test_which_records_can_be_withdrawn(record_type):
    record = example(record_type)
    assert can_be_withdrawn(record) == (record_type in ("edge", "event", "decision"))


def test_which_events_can_be_withdrawn():
    assert not can_be_withdrawn(event_relabeled())
    assert not can_be_withdrawn(event_embedded())


@pytest.mark.parametrize(
    "line", [b"", b"[]", b"1", b"{}", b'{"type": "note"}', b'{"a": 1, "a": 1}', b"\xff"]
)
def test_read_record_raises_a_value_error(line):
    with pytest.raises(ValueError):
        read_record(line)


def test_read_record_takes_one_line():
    line = json.dumps(example("version")).encode()
    assert read_record(line + b"\n") == read_record(line)
    for bad in (b" " + line, line + b" ", line + b"\r\n", line + b"\n\n", b"\n" + line):
        with pytest.raises(ValueError, match="white space"):
            read_record(bad)
    with pytest.raises(ValueError, match="more than one line"):
        read_record(json.dumps(example("version"), indent=1).encode())
    with pytest.raises(TypeError, match="a line is bytes, not str"):
        read_record(line.decode())


def test_read_record_keeps_to_the_limits():
    line = json.dumps(example("version")).encode()
    with pytest.raises(LimitReached):
        read_record(line, Limits(json_bytes=len(line) - 1))
    assert read_record(line, Limits(json_bytes=len(line)))


@pytest.mark.parametrize("wrap", [lambda one: [one], lambda one: {"a": one}])
@pytest.mark.parametrize("name", ["labels", "changes"])
def test_the_models_take_the_nesting_of_the_default_limits(name, wrap):
    """Also on Windows, where Pydantic takes fewer levels than elsewhere."""
    # The record is a level itself, and so are its labels, and `changes` with `set`.
    above = 2 if name == "labels" else 3
    value: object = 1
    for _ in range(Limits().json_depth - above):
        value = wrap(value)

    def line(value: object) -> bytes:
        labels = {"x-a": value}
        fields = (
            {"labels": labels} if name == "labels" else {"changes": {"set": labels}}
        )
        return json.dumps(event_relabeled() | fields).encode()

    record = read_record(line(value))
    assert canonical(json.loads(record.to_json())) == canonical(json.loads(line(value)))
    with pytest.raises(LimitReached, match="nested over"):
        read_record(line(wrap(value)))
