"""JSON, digests and timestamps as spec sections 2 and 3 define them."""

import codecs
import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from mekoria.errors import LimitReached, NotIJson

MAX_INTEGER = 2**53 - 1
# A string with no end runs to the end of the text, so the scan stays linear.
_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*+"?|[\[{]|[\]}]', re.S)
_NOT_ALLOWED = re.compile(
    "[\ud800-\udfff﷐-﷯"
    + "".join(
        f"{chr(plane + 0xFFFE)}{chr(plane + 0xFFFF)}"
        for plane in range(0, 0x110000, 0x10000)
    )
    + "]"
)
_ENCODED = re.compile(f"%|{_NOT_ALLOWED.pattern}")
_TIMESTAMP = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})"
    r"(?:\.([0-9]{1,9}))?(?:Z|([+-])([0-9]{2}):([0-9]{2}))"
)


@dataclass(frozen=True)
class Limits:
    """How much of an export the validator and the reader take in (section 8.2).

    The writer writes no record that is over one of these.
    """

    json_bytes: int = 64 * 1024 * 1024
    """The largest JSON text: a whole file, or one line of a JSON Lines file."""
    json_depth: int = 96
    """The deepest nesting of arrays and objects in a JSON text. Pydantic takes at most
    99 levels of a record on Windows, and 255 on most other systems."""
    model_items: int = 100_000
    """The most commas, `[` and `{` outside strings in a JSON text that a model
    reads. Their number is that of its members, its items, and its empty arrays and
    objects. Pydantic makes errors of about 1.5 kB each for the wrong ones. Under
    the defaults, the costliest short line found took 240 MB, and the costliest
    line near json_bytes took 590 MB. The validator does not use this."""
    info_bytes: int = 1024 * 1024
    """The largest `bagit.txt` or `bag-info.txt`."""
    line_length: int = 64 * 1024
    """The longest line of a bag's manifest, in characters."""


def _depth(text: str) -> int:
    deepest = depth = 0
    for token in _TOKEN.finditer(text):
        first = token.group()[0]
        if first in "[{":
            depth += 1
            deepest = max(deepest, depth)
        elif first != '"':
            depth -= 1
    return deepest


def _object(pairs: list[tuple[str, Any]]) -> dict:
    found = dict(pairs)
    if len(found) < len(pairs):
        for name, _ in pairs:
            # The first member with a name takes it out, so the second does not find it.
            if name not in found:
                raise NotIJson(f"an object has two members named {name[:60]!r}")
            del found[name]
    return found


def _integer(literal: str) -> int:
    # The length check keeps int() away from a literal of any size.
    if len(literal) > 17 or abs(int(literal)) > MAX_INTEGER:
        raise NotIJson(f"the number {literal[:30]} is outside ±(2^53 - 1)")
    return int(literal)


def _float(literal: str) -> float:
    value = float(literal)
    digits = re.split("[eE]", literal)[0].lstrip("-").replace(".", "").strip("0")
    if math.isinf(value) or (value == 0 and digits):
        raise NotIJson(f"the number {literal[:30]} is outside the range of a double")
    if len(digits) > 17:
        raise NotIJson(f"the number {literal[:30]} has more digits than a double")
    if abs(value) > MAX_INTEGER:
        raise NotIJson(f"the number {literal[:30]} is outside ±(2^53 - 1)")
    return value


def _constant(literal: str) -> None:
    raise NotIJson(f"{literal} is not a JSON value")


_DECODER = json.JSONDecoder(
    object_pairs_hook=_object,
    parse_int=_integer,
    parse_float=_float,
    parse_constant=_constant,
)


def check_i_json(value: Any) -> None:
    """Raise NotIJson if a JSON value has a string or a number I-JSON forbids."""
    waiting = [value]
    while waiting:
        item = waiting.pop()
        if isinstance(item, str):
            # I-JSON forbids no character of ASCII.
            bad = None if item.isascii() else _NOT_ALLOWED.search(item)
            if bad:
                raise NotIJson(f"a string has U+{ord(bad.group()):04X}")
        elif isinstance(item, int | float):
            # Written so that it is also false for NaN.
            if not abs(item) <= MAX_INTEGER:
                raise NotIJson("a number is outside ±(2^53 - 1)")
        elif isinstance(item, dict):
            waiting.extend(item)
            waiting.extend(item.values())
        elif isinstance(item, list):
            waiting.extend(item)


def encode_text(data: bytes) -> str:
    """Return a text from a source, which gave it as bytes, as a record can have it.

    The text is the UTF-8 of data, and three things in it are encoded, as section 2
    suggests: each `%`, each byte that is not part of valid UTF-8, and each character
    that I-JSON forbids. Each of their bytes becomes `%` and two uppercase hexadecimal
    digits. So two different texts never become one, and whoever replaces each `%XX`
    with its byte has data again.

    If a field of a source can give text that I-JSON forbids, encode every text of
    that field, not only those that have it.
    """
    # A byte that is not UTF-8 is read as a surrogate, and is that byte again below.
    text = data.decode("utf-8", "surrogateescape")
    return _ENCODED.sub(_percent, text)


def _percent(match: re.Match[str]) -> str:
    encoded = match.group().encode("utf-8", "surrogateescape")
    return "".join(f"%{byte:02X}" for byte in encoded)


def check_length(data: bytes, limits: Limits) -> None:
    """Raise LimitReached if a JSON text is too long."""
    if len(data) > limits.json_bytes:
        raise LimitReached(f"a JSON text is over {limits.json_bytes} bytes")


def json_text(data: bytes, limits: Limits) -> str:
    """Return the text of an I-JSON message, or raise NotIJson if it cannot be one and
    LimitReached if it is too long or nested too deep."""
    check_length(data, limits)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise NotIJson(f"it is not UTF-8: byte {error.start}") from None
    if text.startswith("﻿"):
        raise NotIJson("it starts with a byte order mark")
    many = text.count("[") + text.count("{") > limits.json_depth
    if many and _depth(text) > limits.json_depth:
        raise LimitReached(f"a JSON text is nested over {limits.json_depth} deep")
    return text


def parse(data: bytes, limits: Limits) -> Any:
    """Return the value of an I-JSON message, or raise NotIJson or LimitReached."""
    text = json_text(data, limits)
    try:
        value = _DECODER.decode(text)
    except json.JSONDecodeError as error:
        raise NotIJson(f"it is not JSON: {error.msg}, at {error.pos}") from None
    # The decoder has checked the numbers. A string can have a character that I-JSON
    # forbids only if the text has one that is not ASCII, or an escape for one.
    if "\\u" in text or not text.isascii():
        check_i_json(value)
    return value


def _canonical_number(value: int | float) -> str:
    """Write a number as ECMAScript does, which RFC 8785 asks for."""
    value = float(value)
    if not math.isfinite(value):
        raise ValueError(f"JSON has no number {value}")
    if value.is_integer() and abs(value) <= MAX_INTEGER:
        return str(int(value))
    sign = "-" if value < 0 else ""
    # repr gives the shortest digits that read back as the same double.
    mantissa, _, exponent = repr(abs(value)).partition("e")
    whole, _, fraction = mantissa.partition(".")
    digits = (whole + fraction).lstrip("0")
    # The value is 0.DIGITS times ten to the power of point.
    point = len(whole) + int(exponent or 0)
    point -= len(whole + fraction) - len(digits)
    digits = digits.rstrip("0")
    if -6 < point <= 0:
        return f"{sign}0.{'0' * -point}{digits}"
    if len(digits) <= point <= 21:
        return sign + digits.ljust(point, "0")
    if 0 < point <= 21:
        return f"{sign}{digits[:point]}.{digits[point:]}"
    rest = f".{digits[1:]}" if len(digits) > 1 else ""
    return f"{sign}{digits[0]}{rest}e{point - 1:+d}"


# Python imports a codec at its first use, and an interrupt in that import can leave
# the process without the codec. `_canonical` would then always fail for an object.
codecs.lookup("utf-16-be")

_ENCODER = json.JSONEncoder(
    ensure_ascii=False, check_circular=False, sort_keys=True, separators=(",", ":")
)


def canonical(value: Any) -> str:
    """Serialize with the JSON Canonicalization Scheme, RFC 8785.

    A tuple is written as an array, like a list. Raises a TypeError for a value of a
    type that JSON does not have, a ValueError for NaN, the infinities and a name with
    a lone surrogate, and an OverflowError for an integer that is too large for a
    double.
    """
    # Python's encoder is in C, and most records have only what it writes as RFC 8785
    # does.
    return _ENCODER.encode(value) if _is_plain(value) else _canonical(value)


def _is_plain(value: Any) -> bool:
    """Tell whether a value has only what Python's encoder writes as RFC 8785 does.

    It writes a float in another way, and any integer with all its digits. It sorts
    names by their code points, which is the order of RFC 8785 if they are ASCII.
    """
    kind = type(value)
    if kind is dict:
        for name, item in value.items():
            if type(name) is not str or not name.isascii():
                return False
            if type(item) is not str and not _is_plain(item):
                return False
        return True
    if kind is list:
        return all(map(_is_plain, value))
    if kind is int:
        return -MAX_INTEGER <= value <= MAX_INTEGER
    return kind is str or kind is bool or value is None


def _canonical(value: Any) -> str:
    if isinstance(value, dict):
        if not all(isinstance(name, str) for name in value):
            raise TypeError("a name in a JSON object is a str")
        # RFC 8785 sorts names by their UTF-16 code units.
        names = sorted(value, key=lambda name: name.encode("utf-16-be"))
        members = (f"{_canonical(name)}:{_canonical(value[name])}" for name in names)
        return "{" + ",".join(members) + "}"
    if isinstance(value, list | tuple):
        return "[" + ",".join(map(_canonical, value)) + "]"
    if isinstance(value, int | float) and not isinstance(value, bool):
        return _canonical_number(value)
    if value is None or isinstance(value, str | bool):
        return json.dumps(value, ensure_ascii=False)
    # json.dumps takes more, such as the frozendict of Python 3.15, and does not write
    # it as RFC 8785 does.
    raise TypeError(f"JSON has no {type(value).__name__}")


def sha512(data: bytes) -> str:
    """Return the digest of some bytes, as section 3.3 writes it."""
    return "sha512:" + hashlib.sha512(data).hexdigest()


def is_real_date(timestamp: str) -> bool:
    """Tell whether the date of a timestamp exists."""
    year, month, day = (int(part) for part in timestamp[:10].split("-"))
    if month == 2:
        leap = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
        return 1 <= day <= (29 if leap else 28)
    return 1 <= month <= 12 and 1 <= day <= (30 if month in (4, 6, 9, 11) else 31)


_DAYS_TO_1970 = 719_468
"""The number of days from 1 March of the year 0 to 1 January 1970."""


def instant(timestamp: str) -> int:
    """Return the instant a timestamp names, in nanoseconds since 1970 in UTC, as
    `time.time_ns()` gives the time of now. It is negative before 1970.

    The datetime type of Python keeps six of the nine fractional digits.
    """
    match = _TIMESTAMP.fullmatch(timestamp)
    assert match, timestamp
    year, month, day, hour, minute, second = map(int, match.groups()[:6])
    # The number of days since 1 March of the year 0, with March as month 0.
    shifted = year - (month < 3)
    days = shifted * 365 + shifted // 4 - shifted // 100 + shifted // 400
    days += (153 * ((month - 3) % 12) + 2) // 5 + day - 1
    days -= _DAYS_TO_1970
    minutes = (days * 24 + hour) * 60 + minute
    if match[8]:
        offset = int(match[9]) * 60 + int(match[10])
        minutes += offset if match[8] == "-" else -offset
    fraction = int((match[7] or "").ljust(9, "0"))
    return (minutes * 60 + second) * 10**9 + fraction


_UNIX_EPOCH = datetime(1970, 1, 1)


def timestamp(unix_ns: int, offset_minutes: int = 0) -> str:
    """Return the timestamp of a time that is in nanoseconds since 1970 in UTC, as
    `time.time_ns()` and the `st_mtime_ns` of a file give it.

    It is written in UTC with a `Z`, or with the offset given, such as 540 for
    `+09:00`. Section 3.2 asks a writer to keep the offset of the source, if the
    source has one. The fraction has as many digits as it needs, and no
    nanosecond is lost.

    Raises ValueError for a time outside the years 0001 to 9999, and for an
    offset of a day or more. Raises TypeError for a number that is not an int:
    a float cannot hold the nanoseconds of a time of today.
    """
    for value in (unix_ns, offset_minutes):
        if not isinstance(value, int) or isinstance(value, bool):
            raise TypeError(f"{value!r} is a {type(value).__name__}, not an int")
    if abs(offset_minutes) >= 24 * 60:
        raise ValueError(f"the offset of {offset_minutes} minutes is a day or more")
    seconds, fraction = divmod(unix_ns, 10**9)
    try:
        local = _UNIX_EPOCH + timedelta(seconds=seconds, minutes=offset_minutes)
    except OverflowError:
        raise ValueError(f"the time {unix_ns} is outside the years 1 to 9999") from None
    digits = f".{fraction:09d}".rstrip("0") if fraction else ""
    zone = "Z"
    if offset_minutes:
        hours, minutes = divmod(abs(offset_minutes), 60)
        zone = f"{'-' if offset_minutes < 0 else '+'}{hours:02d}:{minutes:02d}"
    return f"{local:%Y-%m-%dT%H:%M:%S}{digits}{zone}"
