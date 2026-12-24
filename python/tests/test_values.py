"""The package's own JSON, number, time and schema code, against other sources."""

import copy
import json
import math
import random
import struct
from datetime import datetime, timedelta
from urllib.parse import unquote_to_bytes

import pytest
import rfc8785
from golden_bag import GOLDEN_BAG
from spec_support import RECORD_TYPES, SPEC, UUID_V7, example, validator

from mekoria.errors import LimitReached, NotIJson
from mekoria.validate.schemas import errors
from mekoria.values import (
    Limits,
    canonical,
    encode_text,
    instant,
    is_real_date,
    parse,
)


def read(text: str | bytes):
    return parse(text.encode() if isinstance(text, str) else text, Limits())


# From RFC 8785, section 3.2.2 and appendix B.
@pytest.mark.parametrize(
    ("number", "text"),
    [
        ("333333333.33333329", "333333333.3333333"),
        ("4.50", "4.5"),
        ("2e-3", "0.002"),
        ("0.000000000000000000000000001", "1e-27"),
        ("-0.0", "0"),
        ("5e-324", "5e-324"),
        ("-1.7976931348623157e+308", None),
        ("0.000001", "0.000001"),
        ("0.0000001", "1e-7"),
        ("-0.0000033333333333333333", "-0.0000033333333333333333"),
        ("1.0", "1"),
        ("1e2", "100"),
        ("123.456e-9", "1.23456e-7"),
    ],
)
def test_canonical_numbers(number, text):
    if text is None:  # An integer that I-JSON does not allow.
        with pytest.raises(NotIJson):
            read(number)
    else:
        assert canonical(read(number)) == text


def test_canonical_numbers_agree_with_another_implementation():
    rng = random.Random(3)
    for _ in range(20_000):
        [number] = struct.unpack(">d", rng.randbytes(8))
        if math.isfinite(number):
            assert canonical(number).encode() == rfc8785.dumps(number), repr(number)
    for power in range(-30, 30):
        for digits in ("1", "12", "1234567890123456", "12345678901234567"):
            number = float(f"-{digits}e{power}")
            assert canonical(number).encode() == rfc8785.dumps(number), repr(number)


def test_a_canonical_integer_is_written_as_a_double():
    # No record has one of these, but a caller of leaf_hash can give them.
    assert canonical([2**53 + 1]) == "[9007199254740992]"
    assert canonical([-(2**53) - 1]) == "[-9007199254740992]"
    assert canonical([-(10**30)]) == "[-1e+30]"


def test_canonical_names_are_in_utf_16_order():
    names = ["€", "\r", "דּ", "1", "\U0001f600", "\u0080", "ö"]
    ordered = ["\r", "1", "\u0080", "ö", "€", "\U0001f600", "דּ"]

    assert list(json.loads(canonical(dict.fromkeys(names, 0)))) == ordered


def test_canonical_strings():
    text = '€$\u000f\nA\'B"\\\\"/'

    assert canonical(text) == '"€$\\u000f\\nA\'B\\"\\\\\\\\\\"/"'


def test_a_tuple_is_written_as_an_array():
    assert canonical(({"b": (), "a": (1, "x")},)) == '[{"a":[1,"x"],"b":[]}]'
    assert canonical({"é": (0.5, {"b": (), "a": 1})}) == '{"é":[0.5,{"a":1,"b":[]}]}'


def random_json(rng: random.Random, names: list[str], others: list, depth: int = 0):
    """Return an object, an array, or one of the names or the others."""
    size = rng.randrange(5) if depth < 5 else 0
    if depth and rng.random() < 0.5 or not size:
        return rng.choice(names + others)
    items = [random_json(rng, names, others, depth + 1) for _ in range(size)]
    if rng.random() < 0.4:
        return items
    return {"".join(rng.choices(names, k=2)): item for item in items}


ASCII = ["", "a", "B", "_", "~", '"', "\\", "/", "\x00", "\x1f", "\x7f", "10", "9"]
WHOLE = [0, 1, -7, 2**53 - 1, 1 - 2**53, True, False, None]


@pytest.mark.parametrize(
    ("names", "others"),
    [
        (ASCII, WHOLE),
        (ASCII, [*WHOLE, 1.0, -0.0, 0.1, 1e-7, 123456.789]),
        # Of the last two, UTF-16 has the second one first, and code points the first.
        ([*ASCII, "é", "見積", "\u2028", "\uffe5", "\U0001f600"], WHOLE),
    ],
    ids=["plain", "with fractions", "with other names"],
)
def test_canonical_values_agree_with_another_implementation(names, others):
    rng = random.Random(6)
    for _ in range(3000):
        value = random_json(rng, names, others)
        assert canonical(value).encode() == rfc8785.dumps(value), repr(value)


def test_a_value_inside_itself_has_no_canonical_form():
    endless: list = []
    endless.append({"a": endless})

    with pytest.raises(RecursionError):
        canonical(endless)


@pytest.mark.parametrize(
    "text",
    [
        b"\xff",
        b"\xef\xbb\xbf{}",
        '{"a": 1, "a": 2}',
        '{"a": 1, "\\u0061": 2}',
        '"\\ud800"',
        '"\\uD800"',
        '"\\uffff"',
        '"\\uFFFF"',
        '"﷐"',
        '{"a": [{"b\\ufdd0": 1}]}',
        '{"a": [{"b﷐": 1}]}',
        '{"a": 1, "b": 2, "c": {"d": 3, "e": 4, "d": 3}}',
        "9007199254740992",
        "-9007199254740992",
        "1" * 100_000,
        "1e20",
        "6.02214076e23",
        "0.123456789012345678",
        "1e400",
        "1e-400",
        "NaN",
        "Infinity",
        "{} {}",
        "",
        '"' + "\\" * 99_999,
    ],
)
def test_not_i_json(text):
    with pytest.raises(NotIJson):
        read(text)


def test_the_error_gives_the_name_that_two_members_have():
    with pytest.raises(NotIJson, match="two members named 'b'"):
        read('{"a": 1, "b": 2, "c": 3, "b": 4}')
    # The first one that comes again, if there are several.
    with pytest.raises(NotIJson, match="two members named 'b'"):
        read('{"a": 1, "b": 2, "b": 3, "a": 4, "a": 5}')


def test_i_json():
    text = '{"a": [9007199254740991, -0.5, "\\ud83d\\ude00", null, true]}'

    assert read(text) == {"a": [2**53 - 1, -0.5, "\U0001f600", None, True]}
    assert read("0.12345678901234567") == 0.12345678901234567
    # Zeros at the start and at the end are not significant digits.
    assert read("0.00012345678901234567000") == 0.00012345678901234567
    assert read("0.000e-999") == 0
    # The limit is on the value as a double, and this one is 2^53 - 1.
    assert read("9007199254740991.4") == 2**53 - 1


@pytest.mark.parametrize(
    ("data", "text"),
    [
        ("見積書 100%.txt".encode(), "見積書 100%25.txt"),
        (b"report%80.txt", "report%2580.txt"),
        (b"report\x80.txt", "report%80.txt"),
        ("見積".encode("shift_jis"), "%8C%A9%90%CF"),
        # The three bytes of U+D800, which UTF-8 does not allow.
        (b"\xed\xa0\x80", "%ED%A0%80"),
        ("\ufffe\ufdd0\U0010ffff".encode(), "%EF%BF%BE%EF%B7%90%F4%8F%BF%BF"),
        # The start of a character, and then a whole one.
        (b"\xe3\x81" + "あ".encode(), "%E3%81あ"),
        (b"a\x00\r\n\x7f", "a\x00\r\n\x7f"),
        ("e\u0301 \ufeff\ufffd".encode(), "e\u0301 \ufeff\ufffd"),
        (b"", ""),
    ],
)
def test_the_text_of_a_source(data, text):
    assert encode_text(data) == text


def test_every_text_of_a_source_can_be_decoded_again():
    rng = random.Random(4)
    parts = ["%", "%41", "あ", "\ufffe", "\ufdd0", "\U0001ffff", "\ufffd", "\x00", "a"]
    pieces = [part.encode() for part in parts] + [b"\xed\xb2\x80", b"\xe3\x81", b"\xf4"]
    for _ in range(5000):
        data = b"".join(rng.choices(pieces, k=4)) + rng.randbytes(rng.randrange(4))
        text = encode_text(data)

        assert unquote_to_bytes(text) == data
        assert read(json.dumps(text)) == text


def test_json_limits():
    deep = b"[" * 200 + b"]" * 200
    with pytest.raises(LimitReached):
        parse(deep, Limits(json_depth=199))
    assert parse(deep, Limits(json_depth=200))
    assert parse(json.dumps("[" * 500).encode(), Limits()) == "[" * 500
    with pytest.raises(LimitReached):
        parse(b"      1", Limits(json_bytes=6))


def test_instants_agree_with_datetime():
    rng = random.Random(1)
    first = datetime.fromisoformat("0001-01-02T00:00:00+00:00")
    base = instant("0001-01-02T00:00:00Z")
    for _ in range(3000):
        moment = datetime(1, 1, 3) + timedelta(
            days=rng.randrange(3_652_000), microseconds=rng.randrange(86_400 * 10**6)
        )
        offset = f"{rng.choice('+-')}{rng.randrange(24):02}:{rng.randrange(60):02}"
        text = f"{moment.isoformat(timespec='microseconds')}{offset}"
        expected = (datetime.fromisoformat(text) - first) // timedelta(microseconds=1)
        assert instant(text) - base == expected * 1000, text


def test_instants_have_nanoseconds():
    early, late = "2026-12-01T09:00:00.000000001+09:00", "2026-12-01T00:00:00.1Z"

    assert instant(late) - instant(early) == 10**8 - 1


def test_real_dates():
    assert is_real_date("2024-02-29T00:00:00Z")
    assert is_real_date("2000-02-29T00:00:00Z")
    for date in ("2026-02-29", "1900-02-29", "2026-04-31", "2026-13-01", "2026-01-00"):
        assert not is_real_date(f"{date}T00:00:00Z"), date


def samples() -> list[tuple[str, dict]]:
    found = [(name, example(name)) for name in RECORD_TYPES]
    data = GOLDEN_BAG / "data"
    for name in RECORD_TYPES:
        for line in (data / f"records/{name}.jsonl").read_bytes().splitlines():
            found.append((name, json.loads(line)))
    manifest = json.loads((data / "manifest.json").read_bytes())
    found.append(("manifest", manifest))
    for line in (SPEC / "examples/export/tree.jsonl").read_bytes().splitlines()[:2]:
        found.append(("tree", json.loads(line)))
    checkpoint = {name: manifest["tree"][name] for name in ("size", "root")}
    checkpoint |= {"cell_id": UUID_V7, "created_at": manifest["created_at"]}
    found.append(("checkpoint", {"spec_version": "0.2", **checkpoint}))
    return found


def places(value) -> list[tuple]:
    """Return every object or array in a value, with each of its keys."""
    found = []
    items = value.items() if isinstance(value, dict) else enumerate(value)
    for key, item in items:
        found.append((value, key))
        if isinstance(item, dict | list):
            found += places(item)
    return found


def mutate(value, pool: list, rng: random.Random):
    """Return a copy with one random change."""
    value = copy.deepcopy(value)
    container, key = rng.choice(places(value))
    match rng.randrange(5):
        case 0:
            del container[key]
        case 1:
            other = rng.choice(["", "x", 0, 1.0, -1, None, True, [], {}, 2**53])
            container[key] = other
        case 2:
            container[key] = copy.deepcopy(rng.choice(pool))
        case 3 if isinstance(container, dict):
            name = rng.choice(["x-note", "note", "x-", "kind", "source_id", "filter"])
            container[name] = copy.deepcopy(rng.choice(pool))
        case _ if isinstance(container, list):
            container.append(copy.deepcopy(container[key]))
        case _ if isinstance(container[key], str):
            container[key] += rng.choice([" ", "\n", "0", "\u0000", "/"])
    return value


@pytest.mark.parametrize("value", [True, False, 1, 1.0, "true", None])
def test_only_true_is_the_constant_true(value):
    [event, *_] = [found for _, found in samples() if "changes" in found]
    event = {**event, "changes": {"set": {"withdrawn": value}}}

    assert (errors("event.schema.json", event) == []) == (value is True)


def test_a_number_is_not_a_constant_text():
    event = {**example("event"), "spec_version": 0.2}

    assert errors("event.schema.json", event) == ['spec_version: 0.2 is not "0.2"']


def test_schema_checks_agree_with_jsonschema():
    rng = random.Random(2)
    values = samples()
    pool = [container[key] for _, value in values for container, key in places(value)]
    validators = {name: validator(name) for name, _ in values}
    accepted = 0
    for name, value in values:
        assert errors(f"{name}.schema.json", value) == []
        for _ in range(120):
            changed = mutate(value, pool, rng)
            ours = errors(f"{name}.schema.json", changed)
            assert (not ours) == validators[name].is_valid(changed), (changed, ours)
            accepted += not ours
    # Both answers came up often enough to compare.
    assert accepted > 200
