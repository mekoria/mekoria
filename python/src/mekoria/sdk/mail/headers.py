"""What the headers of a message say, read from their bytes.

The ids of the records are made from an address, a Message-ID and the digest of a file,
and a record never changes. So nothing here depends on the version of Python, and
nothing is guessed: what cannot be read raises `Unreadable`. The `email` package changed
what it gives for addresses and for base64 between versions.
"""

import binascii
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass

from mekoria.sdk.mail.charsets import decode
from mekoria.values import encode_text, is_real_date


class Unreadable(ValueError):
    """A part of a message that cannot be read."""


@dataclass(frozen=True)
class Address:
    """An address in a header, with the name that stands beside it."""

    name: str | None
    address: str


_LINE_END = re.compile(rb"\r\n|\r|\n")
_CONTROL = re.compile(rb"[\x00-\x08\x0A-\x1F\x7F]")
_QUOTED_PAIR = re.compile(rb'\\(["\\])')
_WORD = re.compile(rb"=\?([^?\s]+)\?([BbQq])\?([^?\s]*)\?=")
_WORDS = re.compile(rb"%b(?:[ \t]*%b)*" % ((re.sub(rb"[()]", b"", _WORD.pattern),) * 2))
_NOT_BASE64 = re.compile(rb"[^A-Za-z0-9+/=]")
_TOKEN = re.compile(
    rb"""
    (?P<space>[ \t]+)
    | (?P<word>=\?[^?\s]+\?[BbQq]\?[^?\s]*\?=)
    | (?P<quoted>"[^"\\]*(?:\\.[^"\\]*)*")
    | (?P<literal>\[[^\[\]]*\])
    | (?P<atom>[^\ \t()<>\[\]:;@,"]+)
    | (?P<special>[<>:;@,])
    """,
    re.VERBOSE | re.DOTALL,
)
_MESSAGE_ID = re.compile(rb'<((?:"(?:[^"\\]|\\.)*"|[^<>"])*)>', re.DOTALL)
_LONGEST_ID = 998
"""The longest Message-ID header that is read. It is the longest line of RFC 5322, which
has the id on one line. The time to read it can grow with the square of its length."""
_TYPE = re.compile(rb"\s*([^\s/;()]+)\s*/\s*([^\s/;()]+)")
_PARAMETER = re.compile(
    rb"""\s* ([^\s=;]+) \s*=\s*
    (?: "([^"\\]*(?:\\.[^"\\]*)*)" [^;]* | ([^;]*) )""",
    re.VERBOSE | re.DOTALL,
)
"""A text in quotes is not matched with a group for each character, which would need
200 bytes of memory for each."""
_PERCENT = re.compile(rb"%([0-9A-Fa-f]{2})")
_DATE = re.compile(
    rb"""(?:[^,]*,)? \s* (\d{1,2}) \s+ ([A-Za-z]{3}) \s+ (\d{2,4})
    \s+ (\d{1,2}) \s*:\s* (\d{2}) (?:\s*:\s* (\d{2}))? \s+ ([+-]\d{4}|[A-Za-z]+)""",
    re.VERBOSE,
)
MONTHS: Sequence[str] = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
_ZONES = {
    b"UT": 0,
    b"GMT": 0,
    b"EST": -5,
    b"EDT": -4,
    b"CST": -6,
    b"CDT": -5,
    b"MST": -7,
    b"MDT": -6,
    b"PST": -8,
    b"PDT": -7,
}

_Tokens = list[tuple[str, bytes]]


def unfold(value: bytes) -> bytes:
    """Return the value of a header as one line."""
    return _LINE_END.sub(b"", value).strip(b" \t")


def base64_bytes(data: bytes) -> bytes:
    """Undo base64. Every byte that is not in its alphabet is left out, as RFC 2045
    asks.

    Raises Unreadable if there is data after the padding. Python 3.13 changed what its
    own decoder gives for that.
    """
    data = _NOT_BASE64.sub(b"", data)
    text = data.rstrip(b"=")
    if b"=" in text:
        raise Unreadable("there is data after the end of its base64")
    if len(text) % 4 == 1:
        raise Unreadable("its base64 is not complete")
    return binascii.a2b_base64(text + b"=" * (-len(text) % 4))


def _word_bytes(encoding: bytes, text: bytes) -> bytes:
    if encoding in b"Bb":
        return base64_bytes(text)
    if re.search(rb"=(?![0-9A-Fa-f]{2})", text):
        raise Unreadable("an encoded word has a wrong escape")
    text = text.replace(b"_", b" ").replace(b"%", b"%25").replace(b"=", b"%")
    return _percent_bytes(text)


def _decode_words(match: re.Match[bytes]) -> bytes:
    """Return the text of adjacent encoded words in UTF-8, or the words as they are if
    one of them cannot be decoded.

    The bytes of words in one charset are joined first, since some programs split a
    character between two words.
    """
    joined: list[tuple[str, bytes]] = []
    try:
        for word in _WORD.finditer(match.group()):
            charset = word[1].decode("ascii", "replace").partition("*")[0].lower()
            data = _word_bytes(word[2], word[3])
            if joined and joined[-1][0] == charset:
                data = joined.pop()[1] + data
            joined.append((charset, data))
    except Unreadable:
        return match.group()
    texts = [decode(data, charset) for charset, data in joined]
    if None in texts:
        return match.group()
    return "".join(filter(None, texts)).encode("utf-8")


def read_text(value: bytes) -> str:
    """Return the text of a name, with its encoded words decoded."""
    return encode_text(_WORDS.sub(_decode_words, value))


def _after_comment(value: bytes, position: int) -> int:
    """Return where the comment that starts at a position ends. It can have others."""
    depth = 0
    while position < len(value):
        byte = value[position : position + 1]
        depth += (byte == b"(") - (byte == b")")
        position += 2 if byte == b"\\" else 1
        if not depth:
            return position
    raise Unreadable("a comment has no end")


def _tokens(value: bytes) -> _Tokens:
    """Return the tokens of a header. A comment counts as a space."""
    if _CONTROL.search(value):
        raise Unreadable("it has a control character")
    found: _Tokens = []
    position = 0
    while position < len(value):
        if value.startswith(b"(", position):
            position = _after_comment(value, position)
            found.append(("space", b" "))
            continue
        match = _TOKEN.match(value, position)
        if match is None or match.lastgroup is None:
            raise Unreadable("it does not follow the grammar of addresses")
        found.append((match.lastgroup, match.group()))
        position = match.end()
    return found


def _stripped(tokens: _Tokens) -> _Tokens:
    first, last = 0, len(tokens)
    while first < last and tokens[first][0] == "space":
        first += 1
    while last > first and tokens[last - 1][0] == "space":
        last -= 1
    return tokens[first:last]


def _address_text(tokens: _Tokens) -> str:
    """Return the text of an address, as it is written and without spaces around `@`."""
    at = [i for i, (_, text) in enumerate(tokens) if text == b"@"]
    if not at:
        raise Unreadable("it has a name where an address must be")
    local, domain = _stripped(tokens[: at[0]]), _stripped(tokens[at[0] + 1 :])
    if not local or any(kind not in ("atom", "word", "quoted") for kind, _ in local):
        raise Unreadable("an address has no name before the @, or a wrong one")
    if len(domain) != 1 or domain[0][0] not in ("atom", "literal"):
        raise Unreadable("an address has no domain, or a wrong one")
    kind, name = domain[0]
    if kind == "atom" and not all(name.split(b".")):
        raise Unreadable("the domain of an address has an empty part")
    return encode_text(b"".join(text for _, text in local) + b"@" + name)


def _name_text(tokens: _Tokens) -> str | None:
    parts = []
    for kind, text in tokens:
        if kind == "space":
            text = b" "
        elif kind == "quoted":
            text = _QUOTED_PAIR.sub(rb"\1", text[1:-1])
        parts.append(text)
    name = read_text(b"".join(parts))
    return name if name.strip() else None


def _address(tokens: _Tokens) -> Address:
    texts = [text for _, text in tokens]
    if b"<" not in texts:
        return Address(None, _address_text(tokens))
    start = texts.index(b"<")
    if texts[-1] != b">":
        raise Unreadable("there is something after an address in < >")
    address = _address_text(tokens[start + 1 : -1])
    name = _stripped(tokens[:start])
    if b"@" in texts[:start] and _address_text(name).lower() != address.lower():
        # With a missing comma, the first one would be lost.
        raise Unreadable("it has two addresses without a comma")
    return Address(_name_text(name), address)


def read_addresses(value: bytes) -> tuple[Address, ...]:
    """Return the addresses of a header such as From, also those in a group.

    Raises Unreadable if one of them cannot be read, or if a group names nobody.
    """
    found, names_all = read_recipients(value)
    if not names_all:
        raise Unreadable("it has a group that names nobody")
    return found


def read_recipients(value: bytes) -> tuple[tuple[Address, ...], bool]:
    """Return the addresses of a header such as To, also those in a group, and whether
    they are all. They are not if a group has no address, such as
    `undisclosed-recipients:;`, which says that the header does not name someone.

    Raises Unreadable if one of them cannot be read: whom a message was sent to is
    known in full or not at all.
    """
    found: list[Address] = []
    waiting: _Tokens = []
    in_group = False
    before_group = 0
    names_all = True

    def end_one() -> None:
        tokens = _stripped(waiting)
        waiting.clear()
        if tokens:
            found.append(_address(tokens))

    for kind, text in _tokens(value):
        if text == b",":
            end_one()
        elif text == b":":
            # What stands before it is the name of the group.
            if in_group or not waiting or any(text == b"<" for _, text in waiting):
                raise Unreadable("it has a : in the wrong place")
            waiting.clear()
            in_group = True
            before_group = len(found)
        elif text == b";":
            if not in_group:
                raise Unreadable("it has a ; in the wrong place")
            end_one()
            names_all = names_all and len(found) > before_group
            in_group = False
        else:
            waiting.append((kind, text))
    if in_group:
        raise Unreadable("a group has no end")
    end_one()
    return tuple(found), names_all


def read_message_id(value: bytes) -> str | None:
    """Return the first text in < > that is not in a comment, or None.

    Raises Unreadable if a comment has no end, or if the header is too long.
    """
    if len(value) > _LONGEST_ID:
        raise Unreadable(f"it is over {_LONGEST_ID} bytes long")
    position = 0
    while position < len(value):
        if value.startswith(b"(", position):
            position = _after_comment(value, position)
        elif match := _MESSAGE_ID.match(value, position):
            return encode_text(match.group()) if match[1].strip() else None
        else:
            position += 1
    return None


def read_date(value: bytes) -> str | None:
    """Return the timestamp of a date as RFC 5322 writes it, also in its old forms, or
    None if it has no zone that is known or if there is no such time.

    RFC 5322 reads a zone that it does not know, such as `JST`, as UTC. The time would
    then be wrong by nine hours.
    """
    match = _DATE.fullmatch(_without_comments(value).strip())
    if match is None:
        return None
    day, month_name, year_text, hour, minute, second_text, zone = match.groups()
    year, second = int(year_text), int(second_text or 0)
    if len(year_text) < 4:
        year += 2000 if len(year_text) == 2 and year < 50 else 1900
    name = month_name.decode("ascii").capitalize()
    if name not in MONTHS or not 1900 <= year <= 9999:
        return None
    if int(hour) > 23 or int(minute) > 59 or second > 60:
        return None
    if zone[:1] in (b"+", b"-"):
        if int(zone[1:3]) > 23 or int(zone[3:]) > 59:
            return None
        text = zone.decode("ascii")
        offset = "Z" if zone[1:] == b"0000" else f"{text[:3]}:{text[3:]}"
    elif zone.upper() in _ZONES:
        hours = _ZONES[zone.upper()]
        offset = f"-{-hours:02d}:00" if hours else "Z"
    else:
        return None
    date = f"{year:04d}-{MONTHS.index(name) + 1:02d}-{int(day):02d}"
    if not is_real_date(date):
        return None
    # A leap second is written as 60, which a timestamp cannot have.
    return f"{date}T{int(hour):02d}:{int(minute):02d}:{min(second, 59):02d}{offset}"


def _without_comments(value: bytes) -> bytes:
    found = []
    position = 0
    while (start := value.find(b"(", position)) >= 0:
        found.append(value[position:start] + b" ")
        try:
            position = _after_comment(value, start)
        except Unreadable:
            position = len(value)
    return b"".join(found) + value[position:]


def read_token(value: bytes) -> str:
    """Return the first token of a header such as Content-Disposition, in lower case."""
    token = re.split(rb"[;\s(]", value.lstrip(), maxsplit=1)[0]
    return token.decode("ascii", "replace").lower()


def read_type(value: bytes) -> str:
    """Return the type in a Content-Type, such as `text/plain`, in lower case, or an
    empty text if it has none. RFC 2045 lets a program put comments and spaces in it."""
    match = _TYPE.match(_without_comments(value))
    return b"/".join(match.groups()).decode("ascii", "replace").lower() if match else ""


def read_parameters(value: bytes) -> dict[str, bytes]:
    """Return the parameters of a header such as Content-Disposition, by their names in
    lower case. The first of two with one name counts.

    A value without quotes ends at the `;`, so it can have spaces. In a value with
    quotes, a backslash counts only before `"` and `\\`: it can also be a part of a
    path of Windows, or of a character in Shift_JIS.
    """
    found: dict[str, bytes] = {}
    end = value.find(b";")
    while end >= 0:
        match = _PARAMETER.match(value, end + 1)
        if match is not None:
            name = match[1].decode("ascii", "replace").lower()
            quoted, plain = match[2], match[3]
            text = plain.strip() if quoted is None else _QUOTED_PAIR.sub(rb"\1", quoted)
            found.setdefault(name, text)
        end = value.find(b";", end + 1 if match is None else match.end())
    return found


def _percent_bytes(value: bytes) -> bytes:
    return _PERCENT.sub(lambda match: bytes((int(match[1], 16),)), value)


def _segments(
    parameters: Mapping[str, bytes], name: str
) -> Iterator[tuple[bool, bytes]]:
    """Yield the pieces of a parameter that RFC 2231 lets a program split, and whether
    each one has `%XX` in it."""
    number = 0
    while True:
        for key, is_encoded in (
            (f"{name}*{number}*", True),
            (f"{name}*{number}", False),
        ):
            if key in parameters:
                yield is_encoded, parameters[key]
                break
        else:
            return
        number += 1


def _extended(parameters: Mapping[str, bytes], name: str) -> str | None:
    """Return a parameter that is written as RFC 2231 says, or None."""
    whole = parameters.get(f"{name}*")
    pieces = [(True, whole)] if whole else list(_segments(parameters, name))
    if not pieces:
        return None
    charset = b""
    is_encoded, first = pieces[0]
    if is_encoded and first.count(b"'") >= 2:
        charset, _, first = first.split(b"'", 2)
        pieces[0] = (True, first)
    data = b"".join(
        _percent_bytes(text) if is_encoded else text for is_encoded, text in pieces
    )
    if not charset:
        return read_text(data)
    text = decode(data, charset.decode("ascii", "replace"))
    return encode_text(data if text is None else text.encode("utf-8"))


def read_filename(
    disposition: Mapping[str, bytes], content_type: Mapping[str, bytes]
) -> str | None:
    """Return the name of a file from the parameters of Content-Disposition, or else
    from those of Content-Type. An empty name counts as none."""
    for parameters, name in ((disposition, "filename"), (content_type, "name")):
        for text in (
            _extended(parameters, name),
            read_text(parameters.get(name, b"")),
        ):
            if text and text.strip():
                return text
    return None
