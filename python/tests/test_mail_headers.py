"""The text of headers, from which the ids of the mail connector are made.

A failure on one version of Python alone means that the ids of a cell change when Python
does: then change the code and not the expected value.
"""

import base64
import hashlib

import pytest

from mekoria.sdk.mail import charsets, headers
from mekoria.sdk.mail.charsets import decode
from mekoria.sdk.mail.headers import (
    Unreadable,
    base64_bytes,
    read_addresses,
    read_date,
    read_filename,
    read_message_id,
    read_parameters,
    read_recipients,
    read_text,
    read_token,
    read_type,
    unfold,
)


def word(text: str, charset: str = "utf-8", codec: str | None = None) -> str:
    data = base64.b64encode(text.encode(codec or charset)).decode()
    return f"=?{charset}?B?{data}?="


# Charsets


@pytest.mark.parametrize("text", ["㈱山田商事", "見積書①.xlsx", "№12", "髙橋", "～－"])
@pytest.mark.parametrize("charset", ["Shift_JIS", "windows-31j", "x-sjis", "CP932"])
def test_shift_jis_is_read_as_windows_writes_it(text, charset):
    assert decode(text.encode("cp932"), charset) == text


def test_the_other_two_japanese_charsets_have_the_characters_of_windows():
    # Row 13 cell 1 is ①, and row 13 cell 74 is ㈱.
    assert decode(b"\x1b$B\x2d\x21\x2d\x6a\x1b(B.pdf", "iso-2022-jp") == "①㈱.pdf"
    assert decode(b"\xad\xa1\xad\xea.pdf", "EUC-JP") == "①㈱.pdf"
    # Row 1 cell 33, which Python's own codecs read as U+301C.
    assert decode(b"\x1b$B\x21\x41\x1b(B", "ISO-2022-JP") == "～"


def test_every_other_character_of_jis_is_the_one_that_python_gives():
    differ = {}
    for row in range(0x21, 0x7F):
        for cell in range(0x21, 0x7F):
            pair = bytes((row, cell))
            text = decode(b"\x1b$B" + pair + b"\x1b(B", "iso-2022-jp")
            assert text == decode(bytes(byte | 0x80 for byte in pair), "euc-jp")
            try:
                python = (b"\x1b$B" + pair + b"\x1b(B").decode("iso2022_jp")
            except UnicodeDecodeError:
                continue
            if python != text:
                differ[python] = text
    assert differ == dict(zip("〜‖−¢£¬", "～∥－￠￡￢", strict=True))


def test_the_half_width_and_the_roman_characters():
    assert decode(b"\x1b(I\x31\x1b(J\\~\x1b(B\\~", "iso-2022-jp") == "ｱ¥‾\\~"
    assert decode(b"\x8e\xb1", "euc-jp") == "ｱ"


@pytest.mark.parametrize(
    ("data", "charset"),
    [
        (b"\x1b$B\x21", "iso-2022-jp"),
        (b"\x1b$B\xa1\xa1", "iso-2022-jp"),
        (b"\x1b(I\x60", "iso-2022-jp"),
        (b"\x1b$(D\x30\x21", "iso-2022-jp"),
        (b"\x1b", "iso-2022-jp"),
        (b"\x0e1\x0f", "iso-2022-jp"),
        (b"\xe9", "iso-2022-jp"),
        (b"\xa4", "euc-jp"),
        (b"\x8e\xe0", "euc-jp"),
        (b"\x8f\xb0\xa1", "euc-jp"),
        (b"\xff", "utf-8"),
        (b"\x81", "windows-1252"),
        # Codecs of Python that are no charsets of mail.
        (b"x", "unicode_escape"),
        (b"x", "idna"),
        (b"eA==", "base64"),
        (b"x", ""),
    ],
)
def test_bytes_that_are_no_text_of_a_known_charset(data, charset):
    assert decode(data, charset) is None


def test_the_codecs_of_python_do_not_change():
    found = hashlib.sha256()
    for codec in sorted(set(charsets._CODECS.values())):
        for number in range(0x10000):
            try:
                text = number.to_bytes(2).decode(codec)
            except UnicodeDecodeError:
                found.update(b"\1")
            else:
                found.update(text.encode("utf-8") + b"\0")
    assert found.hexdigest() == (
        "e0ff39a23922c645af31cb79692789bd1825c2010283eeb00fe9c4ab0cc7a349"
    )


# Encoded words


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        (word("見積書①.xlsx", "ISO-2022-JP", "utf-8"), None),
        (word("見積書①.xlsx", "Shift_JIS", "cp932"), "見積書①.xlsx"),
        ("=?utf-8?q?caf=C3=A9_1=25?=", "café 1%25"),
        ("=?iso-8859-1?Q?caf=E9?=", "café"),
        ("=?UTF-8*ja?Q?a?=", "a"),
        # White space between two words is dropped, and that beside other text is not.
        (f"{word('見積')} {word('書')}", "見積書"),
        (f"a {word('b')}  c", "a b  c"),
        (f"({word('b')}).pdf", "(b).pdf"),
        # A character that is split between two words.
        ("=?utf-8?B?6KaL56k=?= =?utf-8?B?jQ==?=", "見積"),
        ("=?utf-8?B?6KaL56k=?= =?utf-8?Q?=8D?=", "見積"),
        # Two charsets, side by side.
        ("=?utf-8?Q?=C3=A9?= =?iso-8859-1?Q?=E9?=", "éé"),
        # These stay as they are, all of the words beside each other.
        ("=?x-unknown?Q?a?=", None),
        ("=?utf-8?Q?=FF?= =?utf-8?Q?a?=", None),
        ("=?utf-8?Q?=F?=", None),
        ("=?utf-8?B?QUJD=QUJD?=", None),
        ("=?utf-8?B?QUJDR?=", None),
        ("=?utf-8?Q?a b?=", None),
        ("a%b", "a%25b"),
    ],
)
def test_encoded_words(raw, text):
    expected = raw.replace("%", "%25") if text is None else text
    assert read_text(raw.encode()) == expected


def test_bytes_that_are_not_utf_8_are_kept_in_the_text():
    assert read_text("見積".encode("cp932")) == "%8C%A9%90%CF"
    assert read_text("見積".encode()) == "見積"


# Base64


@pytest.mark.parametrize(
    ("data", "result"),
    [
        (b"QUJD", b"ABC"),
        (b"QU\r\n J-D*", b"ABC"),
        (b"QUI=\r\n", b"AB"),
        (b"QUI", b"AB"),
        (b"QQ===", b"A"),
        (b"QQ==\r\n-- \r\n", b"A"),
        (b"", b""),
        (b"====", b""),
    ],
)
def test_base64(data, result):
    assert base64_bytes(data) == result


@pytest.mark.parametrize("data", [b"QUJD\r\nRA==\r\nREVG", b"Q", b"QUJDR"])
def test_base64_that_is_damaged_is_not_read(data):
    # Python 3.12 reads the first one as `ABCD`, and Python 3.13 as `ABCD\x04DT`.
    with pytest.raises(Unreadable, match="its base64"):
        base64_bytes(data)


# Addresses


def addresses(value: str) -> list[tuple[str | None, str]]:
    raw = value.encode("utf-8", "surrogateescape")
    return [(one.name, one.address) for one in read_addresses(raw)]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("a@b.example", [(None, "a@b.example")]),
        ("<a@b.example>", [(None, "a@b.example")]),
        ("A B <a@b.example>", [("A B", "a@b.example")]),
        (
            '"B, A" <a@b.example>, c@d.example',
            [("B, A", "a@b.example"), (None, "c@d.example")],
        ),
        (r'"A \"x\" \\ C:\dir" <a@b.example>', [('A "x" \\ C:\\dir', "a@b.example")]),
        ("J. R. Smith <a@b.example>", [("J. R. Smith", "a@b.example")]),
        ("a@b.example (A B (c) \\) d)", [(None, "a@b.example")]),
        ("A(x)B <(y)a@b.example>", [("A B", "a@b.example")]),
        ("a @ b.example", [(None, "a@b.example")]),
        (f"{word('田中 花子')} <a@b.example>", [("田中 花子", "a@b.example")]),
        (f'"{word("田中")}" <a@b.example>', [("田中", "a@b.example")]),
        ("=?utf-8?Q?Yamada,_Taro?= <a@b.example>", [("Yamada, Taro", "a@b.example")]),
        ("田中 <a@b.example>", [("田中", "a@b.example")]),
        ('"" <a@b.example>', [(None, "a@b.example")]),
        ("=?utf-8?Q??= <a@b.example>", [(None, "a@b.example")]),
        # Nothing in an address is decoded or changed.
        ("Yamada@Example.COM", [(None, "Yamada@Example.COM")]),
        ('"a b"@c.example', [(None, '"a b"@c.example')]),
        ("=?utf-8?Q?a?=@b.example", [(None, "=?utf-8?Q?a?=@b.example")]),
        ("50%off@b.example", [(None, "50%25off@b.example")]),
        ("山田@例え.example", [(None, "山田@例え.example")]),
        ("a@[192.0.2.1]", [(None, "a@[192.0.2.1]")]),
        # The addresses that docomo gave out until 2009 do not follow RFC 5322.
        ("ab..cd.@docomo.ne.jp", [(None, "ab..cd.@docomo.ne.jp")]),
        # Empty elements, and groups.
        (
            ", a@b.example,, ,c@d.example,",
            [(None, "a@b.example"), (None, "c@d.example")],
        ),
        ("", []),
        ("(x) ,", []),
        (
            "Team: a@b.example, C <c@d.example>;, e@f.example",
            [
                (None, "a@b.example"),
                ("C", "c@d.example"),
                (None, "e@f.example"),
            ],
        ),
        # The same address twice, as some programs write it.
        ("A@b.example <a@b.example>", [("A@b.example", "a@b.example")]),
    ],
)
def test_addresses(value, expected):
    assert addresses(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        # One of the two would be lost.
        "a@in.example <b@out.example>",
        "a@b.example c@d.example",
        "a@b.example; c@d.example",
        "<a@b.example> <c@d.example>",
        "<a@b.example> C",
        "<a@b.example C",
        "yamada",
        "Yamada <>",
        "Yamada <yamada>",
        "@b.example",
        "a@",
        "a b@c.example",
        "a@b@c.example",
        "a@b..example",
        "a@b.example.",
        "a@b.example c",
        "<@x.example:a@b.example>",
        "a@b.example (never ends",
        '"never ends <a@b.example>',
        "Team: a@b.example",
        "<a@b.example>: c@d.example;",
        ":;",
        "undisclosed-recipients:;",
        "a@b.example, Team: ,(x);, c@d.example",
        "A: B: a@b.example;",
        "a@b.example\0",
        "\x1b$B;3ED\x1b(B <a@b.example>",
    ],
)
def test_whom_a_message_went_to_is_read_in_full_or_not_at_all(value):
    with pytest.raises(Unreadable):
        addresses(value)


@pytest.mark.parametrize(
    ("value", "expected", "names_all"),
    [
        (b"", [], True),
        (b"a@b.example, Team: c@d.example;", ["a@b.example", "c@d.example"], True),
        (b"undisclosed-recipients:;", [], False),
        (b"a@b.example, x: (y) ,;, c@d.example", ["a@b.example", "c@d.example"], False),
        (b"x:;, Team: c@d.example;", ["c@d.example"], False),
    ],
)
def test_whether_a_header_names_everyone(value, expected, names_all):
    found, is_full = read_recipients(value)
    assert [one.address for one in found] == expected
    assert is_full is names_all


def test_a_folded_header_is_one_line():
    value = unfold(b" A B\r\n <a@b.example>,\r\n\tc@d.example\r\n")
    assert [one.address for one in read_addresses(value)] == [
        "a@b.example",
        "c@d.example",
    ]


# Message-IDs


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("<1@a.example>", "<1@a.example>"),
        ("(x <0@b>) <1@a.example> <2@a.example>", "<1@a.example>"),
        ("x<A%b=?@Example>y", "<A%25b=?@Example>"),
        ('<"a>b c"@d>', '<"a>b c"@d>'),
        ("< 1@a >", "< 1@a >"),
        ("<1(x)@a>", "<1(x)@a>"),
        ("<<1@a>>", "<1@a>"),
        ("1@a.example", None),
        ("<>", None),
        ("< >", None),
        ("<1@a", None),
        ("", None),
    ],
)
def test_message_ids(value, expected):
    assert read_message_id(value.encode()) == expected


def test_a_long_message_id_is_not_read():
    # The time for this one grows with the square of its length.
    assert read_message_id(b'<\\"' * 332 + b"xx") is None
    with pytest.raises(Unreadable, match="over 998 bytes"):
        read_message_id(b'<\\"' * 333)


# Dates


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Mon, 5 Jan 2026 10:00:00 +0900", "2026-01-05T10:00:00+09:00"),
        ("5 Jan 2026 10:00 -0330", "2026-01-05T10:00:00-03:30"),
        ("Mon, 05 jan 2026 10 : 00 : 07 +0000 (UTC)", "2026-01-05T10:00:07Z"),
        ("(x) Tue, 5 Jan 2026 10:00:00 -0000", "2026-01-05T10:00:00Z"),
        ("5 Jan 2026 10:00:00 GMT", "2026-01-05T10:00:00Z"),
        ("5 Jan 2026 10:00:00 ut", "2026-01-05T10:00:00Z"),
        ("5 Jan 2026 10:00:00 EDT", "2026-01-05T10:00:00-04:00"),
        ("5 Jan 26 10:00:00 PST", "2026-01-05T10:00:00-08:00"),
        ("5 Jan 97 10:00:00 +0000", "1997-01-05T10:00:00Z"),
        ("5 Jan 126 10:00:00 +0000", "2026-01-05T10:00:00Z"),
        # A leap second.
        ("31 Dec 2016 23:59:60 +0000", "2016-12-31T23:59:59Z"),
        ("29 Feb 2024 00:00:00 +2359", "2024-02-29T00:00:00+23:59"),
    ],
)
def test_dates(value, expected):
    assert read_date(value.encode()) == expected


@pytest.mark.parametrize(
    "value",
    [
        "",
        "Mon, 5 Jan 2026 10:00:00",
        # Nine hours wrong, if it was read as RFC 5322 says.
        "5 Jan 2026 10:00:00 JST",
        "5 Jan 2026 10:00:00 Z",
        "5 Jan 2026 10:00:00 +0960",
        "5 Jan 2026 10:00:00 +2400",
        "5 Jan 2026 24:00:00 +0900",
        "5 Jan 2026 10:60:00 +0900",
        "5 Jan 2026 10:00:61 +0900",
        "29 Feb 2026 10:00:00 +0900",
        "0 Jan 2026 10:00:00 +0900",
        "5 Foo 2026 10:00:00 +0900",
        "5 Jan 1899 10:00:00 +0900",
        "2026-01-05T10:00:00+09:00",
        "5 Jan 2026 10:00:00 +0900" + " x" * 200,
    ],
)
def test_a_date_without_a_time_that_is_known(value):
    assert read_date(value.encode()) is None


# Parameters


def filename(disposition: str, content_type: str = "x/y") -> str | None:
    return read_filename(
        read_parameters(disposition.encode("utf-8", "surrogateescape")),
        read_parameters(content_type.encode()),
    )


@pytest.mark.parametrize(
    ("disposition", "expected"),
    [
        ("attachment; filename=a.pdf", "a.pdf"),
        ('attachment; filename="a b;c.pdf"', "a b;c.pdf"),
        ('attachment;FileName = "a.pdf" ; size=3', "a.pdf"),
        ("attachment; filename=report (1).pdf; size=3", "report (1).pdf"),
        (r'attachment; filename="C:\dir\a \"b\" \\ c.pdf"', 'C:\\dir\\a "b" \\ c.pdf'),
        ("attachment; filename=a.pdf; filename=b.pdf", "a.pdf"),
        ("attachment; x; =; filename=a.pdf", "a.pdf"),
        ('attachment; filename="100%.pdf"', "100%25.pdf"),
        (
            f'attachment; filename="{word("見積書①", "Shift_JIS", "cp932")}.xlsx"',
            "見積書①.xlsx",
        ),
        ('attachment; filename="見積.pdf"', "見積.pdf"),
        # RFC 2231
        ("attachment; filename*=utf-8''%E8%A6%8B%20a.pdf", "見 a.pdf"),
        ("attachment; filename*=UTF-8'ja'100%25.pdf; filename=x", "100%25.pdf"),
        ("attachment; filename*=Shift_JIS''%87%40.pdf", "①.pdf"),
        (
            "attachment; filename=x; filename*0*=utf-8''%E8; filename*1*=%A6%8B; "
            "filename*2=%.pdf",
            "見%25.pdf",
        ),
        ('attachment; filename*0="a "; filename*1="b.pdf"', "a b.pdf"),
        (f'attachment; filename*0="{word("見積")}"; filename*1=".pdf"', "見積.pdf"),
        ("attachment; filename*1=b; filename=x", "x"),
        # A charset that is not known, or that the bytes are not in.
        ("attachment; filename*=x-none''%E8%A6%8B.pdf", "見.pdf"),
        ("attachment; filename*=utf-8''%FF%25.pdf", "%FF%25.pdf"),
        # An empty name counts as none.
        ('attachment; filename=""', None),
        ('attachment; filename=" "', None),
        ("attachment; filename*=''; filename=a.pdf", "a.pdf"),
        ("attachment; filename==?utf-8?Q??=", None),
        ("attachment", None),
        ("", None),
    ],
)
def test_filenames(disposition, expected):
    assert filename(disposition) == expected


def test_the_name_in_content_type_is_the_second_choice():
    assert filename("inline", 'application/pdf; name="b.pdf"') == "b.pdf"
    assert filename("inline; filename=a.pdf", "application/pdf; name=b.pdf") == "a.pdf"
    assert filename('inline; filename=""', "x/y; name*=utf-8''b.pdf") == "b.pdf"


def test_a_long_header_is_read_in_time():
    # The work must not grow with the square of the length.
    long = 200_000
    assert read_parameters(b"x;" + b"a" * long) == {}
    assert read_parameters(b"x;" + b";" * long + b"a=b") == {"a": b"b"}
    assert read_date(b" " * long + b"x") is None
    assert read_type(b" " * long + b"x") == read_type(b"(" * long) == ""
    assert read_text(b"=?" * long) == "=?" * long
    with pytest.raises(Unreadable):
        read_addresses(b"(" * long)


@pytest.mark.parametrize(
    ("value", "token"),
    [
        (b"Text/Plain; charset=x", "text/plain"),
        (b"text/plain(x)", "text/plain"),
        (b"  base64 ", "base64"),
        (b"", ""),
        (b";", ""),
    ],
)
def test_tokens(value, token):
    assert read_token(value) == token


@pytest.mark.parametrize(
    ("value", "type"),
    [
        (b"Text/Plain; charset=x", "text/plain"),
        (b"text/plain charset=x", "text/plain"),
        (b" (a (b)) multipart (c) /(d) Mixed(e);boundary=x", "multipart/mixed"),
        (b"text", ""),
        (b"text/", ""),
        (b"/plain", ""),
        (b"; text/plain", ""),
        (b"(text/plain", ""),
        (b"", ""),
    ],
)
def test_types(value, type):
    assert read_type(value) == type


def test_the_months_are_not_those_of_the_locale():
    assert headers.MONTHS[2] == "Mar" and len(headers.MONTHS) == 12
