"""Which messages count as sent outside, and which of their parts are files."""

import email
from datetime import date

import pytest
from mail_server import TEXT, file, message, multipart, part

from mekoria.sdk.mail import message as message_module
from mekoria.sdk.mail.message import MessageReader, Reading, is_inside
from mekoria.values import Limits, sha512

PDF = b"%PDF-1.7 the file"
RECEIVED = "2026-01-05T10:00:05+09:00"


def reader(**changes) -> MessageReader:
    settings = {
        "owners": frozenset({"tanaka@example.co.jp"}),
        "inside": frozenset({"example.co.jp"}),
        "leave_out": frozenset(),
        "since": date(2026, 1, 1),
    }
    return MessageReader(**{**settings, **changes})


def read(raw: bytes, *, is_draft=False, received=RECEIVED, **changes) -> Reading | None:
    """Read a message, and check that its header alone gives the same answer."""
    one = reader(**changes)
    found = one.read(raw, is_draft=is_draft, received=received)
    if found is not None:
        assert one.wants(raw.partition(b"\r\n\r\n")[0] + b"\r\n\r\n", received)
    return found


def names(raw: bytes, **changes) -> list[str | None]:
    """Return the names of the files that are recorded of a message."""
    found = read(raw, **changes)
    return [one.filename for one in found.files] if found and found.is_sent else []


def reasons(raw: bytes, **changes) -> str:
    """Return why a message is left out, or an empty text."""
    found = read(raw, **changes)
    return "; ".join(found.reasons) if found else ""


def test_a_file_that_was_sent_outside():
    found = read(
        message(TEXT, file("見積.pdf"), to="S <s@out.example>, x@example.co.jp")
    )
    assert found is not None and found.is_sent and not found.reasons
    assert found.message_id == "<1@example.co.jp>"
    assert found.occurred_at == "2026-01-05T10:00:00+09:00"
    assert [(one.name, one.address) for one in found.outside] == [
        ("S", "s@out.example")
    ]
    [one] = found.files
    assert (one.filename, one.data, one.digest) == ("見積.pdf", PDF, sha512(PDF))
    assert "the file" not in repr(found)


def test_a_message_that_is_a_file_itself():
    head = message(id="<1@x>").partition(b"MIME-Version")[0]
    assert names(head + file()) == ["a.pdf"]


# Who gets it


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("a@example.co.jp", True),
        ("a@Example.CO.JP", True),
        ("a@sales.example.co.jp", True),
        ("a@badexample.co.jp", False),
        ("a@example.co.jp.out.example", False),
        ("a@co.jp", False),
        ('"x@example.co.jp"@out.example', False),
        ("a@[192.0.2.1]", False),
    ],
)
def test_inside(address, expected):
    assert is_inside(address, {"example.co.jp"}) is expected


@pytest.mark.parametrize("header", ["To", "Cc", "Bcc", "cc"])
def test_each_header_with_recipients(header):
    raw = message(file(), to=None, headers=f"{header}: s@out.example")
    assert names(raw) == ["a.pdf"]


def test_all_recipients_outside_are_found_in_every_header():
    headers = (
        "To: b@out.example\nCc: a@out.example, x@example.co.jp\nBcc: c@out.example"
    )
    found = read(message(file(), to="a@out.example", headers=headers))
    assert found is not None
    given = [one.address for one in found.outside]
    assert given == ["a@out.example", "b@out.example", "a@out.example", "c@out.example"]


@pytest.mark.parametrize(
    "to", ["x@example.co.jp", "x@a.example.co.jp, tanaka@example.co.jp"]
)
def test_mail_inside_the_company_is_not_read(to):
    raw = message(file(), to=to)
    assert read(raw) is None
    assert not reader().wants(raw.partition(b"\r\n\r\n")[0], RECEIVED)


@pytest.mark.parametrize("to", [None, "tanaka@example.co.jp"])
def test_a_message_that_can_have_lost_its_bcc_recipients_is_listed(to):
    assert reasons(message(file(), to=to)) == "it names no recipient but the owner"
    assert read(message(TEXT, to=to)) is None


@pytest.mark.parametrize("to", ["x@example.co.jp", "s@out.example", None])
@pytest.mark.parametrize(
    ("header", "reason"),
    [
        ("Bcc:", "it has a Bcc that does not name everyone"),
        ("bcc: (x) ,", "it has a Bcc that does not name everyone"),
        ("Bcc: a@out.example, x:;", "it has a Bcc that does not name everyone"),
        ("Bcc: a@out.example\nBcc:", "it has a Bcc that does not name everyone"),
        ("Resent-Bcc: ", "it has a Bcc that does not name everyone"),
        ("Cc: undisclosed-recipients:;", "it has a group that names nobody, and no"),
        ("Cc: x:;\nResent-Bcc: a@out.example", "it has a group that names nobody, and"),
        ("Cc: x:;, y: a@out.example;", "it has a group that names nobody, and no"),
        ("Resent-To: x:;", "it has a group that names nobody, and no"),
        # The Bcc is that of the first send.
        ("Bcc: y@example.co.jp\nResent-To: x:;", "it has a group that names nobody"),
        ("Bcc: y@example.co.jp\nResent-Cc: x:;", "it has a group that names nobody"),
    ],
)
def test_a_message_that_says_that_someone_is_not_named(to, header, reason):
    # With a recipient outside, the Event would lack the others for ever.
    raw = message(file(), to=to, headers=header)
    assert reasons(raw).startswith(f"its recipients cannot be read: {reason}")
    assert names(raw) == []
    assert read(message(TEXT, to=to, headers=header)) is None


@pytest.mark.parametrize("to", ["undisclosed-recipients:;", "b@out.example, x:;"])
@pytest.mark.parametrize("name", ["Bcc", "bcc"])
def test_a_message_whose_bcc_names_those_that_to_does_not(to, name):
    # Thunderbird and Roundcube write such a To if all the recipients are in Bcc.
    raw = message(file(), to=to, headers=f"{name}: S <s@out.example>, i@other.example")
    found = read(raw)
    assert found is not None and found.is_sent and not found.reasons
    assert [one.address for one in found.outside] == [
        *(["b@out.example"] if "b@" in to else []),
        "s@out.example",
        "i@other.example",
    ]


def test_a_message_whose_bcc_names_only_colleagues():
    group = "undisclosed-recipients:;"
    assert read(message(file(), to=group, headers="Bcc: x@example.co.jp")) is None
    raw = message(file(), to=group, headers="Bcc: tanaka@example.co.jp")
    assert reasons(raw) == "it names no recipient but the owner"


def test_an_empty_cc_says_nothing():
    assert names(message(file(), headers="Cc: ")) == ["a.pdf"]
    assert read(message(file(), to="x@example.co.jp", headers="Cc: ")) is None


def test_an_address_that_cannot_be_read_leaves_the_message_out():
    raw = message(file(), to="x@example.co.jp <s@out.example>")
    assert "its recipients cannot be read: it has two addresses" in reasons(raw)
    assert names(raw) == []


def test_a_message_with_more_recipients_than_an_event_can_have(monkeypatch):
    # An Event with this many can still be read.
    assert 2 * message_module._MOST_RECIPIENTS <= Limits().model_items
    monkeypatch.setattr(message_module, "_MOST_RECIPIENTS", 3)
    assert names(message(file(), to="a@b.c, d@b.c", headers="Cc: e@b.c")) == ["a.pdf"]
    raw = message(file(), to="a@b.c, d@b.c", headers="Cc: e@b.c, f@b.c")
    assert reasons(raw) == "its recipients cannot be read: it has over 3 of them"


@pytest.mark.parametrize("start", ["IMCEAEX-_O=X_CN=1", "imceainvalid-x"])
def test_a_colleague_as_exchange_writes_them(start):
    raw = message(file(), to=f"Suzuki <{start}@prod.outlook.example>")
    assert "starts with IMCEA" in reasons(raw)
    assert names(raw) == []


# Who sent it


@pytest.mark.parametrize("sender", ["tanaka@example.co.jp", "T <Tanaka@Example.co.jp>"])
def test_mail_of_the_owner(sender):
    assert names(message(file(), sender=sender)) == ["a.pdf"]


@pytest.mark.parametrize(
    "sender",
    [
        "suzuki@example.co.jp",
        "Sato <s@out.example>",
        "tanaka@example.co.jp, suzuki@example.co.jp",
        "",
    ],
)
def test_mail_of_someone_else_is_listed(sender):
    raw = message(file(), sender=sender)
    assert reasons(raw) == "its From is not the owner"
    assert names(raw) == []


def test_another_address_of_the_owner():
    raw = message(file(), sender="Info@Example.co.jp")
    owners = frozenset({"tanaka@example.co.jp", "info@example.co.jp"})
    assert names(raw, owners=owners) == ["a.pdf"]
    # Mail to both addresses alone went to nobody else.
    to = "info@example.co.jp"
    assert "no recipient but" in reasons(message(file(), to=to), owners=owners)


def test_a_from_that_cannot_be_read():
    assert "its From cannot be read" in reasons(message(file(), sender="a b"))


def test_a_message_that_was_redirected():
    # The Bat, mutt and others keep From, To and Message-ID as they were.
    raw = message(
        file(),
        to="x@example.co.jp",
        headers="Resent-From: tanaka@example.co.jp\nResent-To: s@out.example",
    )
    assert "it was redirected" in reasons(raw)
    assert names(raw) == []


def test_a_draft():
    assert reasons(message(file()), is_draft=True) == "it is a draft"


def test_all_the_reasons_are_given():
    raw = message(file(), sender="s@out.example", id=None)
    text = "its From is not the owner; it has no Message-ID that can be read"
    assert reasons(raw) == text


@pytest.mark.parametrize("id", [None, "<>", "1@example.co.jp", "(x", f"<{'x' * 997}>"])
def test_a_message_without_an_id(id):
    assert reasons(message(file(), id=id)) == "it has no Message-ID that can be read"
    assert read(message(TEXT, id=id)) is None


def test_the_first_message_id_counts():
    raw = message(file(), headers="Message-ID: <2@example.co.jp>")
    found = read(raw)
    assert found is not None and found.message_id == "<1@example.co.jp>"


# When


@pytest.mark.parametrize("value", [None, "", "yesterday", "5 Jan 2026 10:00:00 JST"])
def test_a_date_that_cannot_be_read_is_that_of_the_server(value):
    raw = message(file(), date=value)
    found = read(raw)
    assert found is not None and found.occurred_at == RECEIVED
    assert reasons(raw, received=None) == "it has no date that can be read"


@pytest.mark.parametrize(
    ("value", "is_read"),
    [
        ("1 Jan 2026 00:00:00 +0900", True),
        ("31 Dec 2025 23:59:59 +0900", False),
        # The first is the later one. The day in the zone of the message counts.
        ("31 Dec 2025 23:59:59 -0800", False),
        ("1 Jan 2026 00:00:00 +1300", True),
    ],
)
def test_since(value, is_read):
    raw = message(file(), date=value)
    assert (read(raw) is not None) is is_read
    assert reader().wants(raw.partition(b"\r\n\r\n")[0], RECEIVED) is is_read


def test_an_old_message_that_was_moved_into_the_mailbox_today():
    assert read(message(file(), date="5 Jan 2020 10:00:00 +0900")) is None
    assert read(message(file(), date=None), received="2020-01-05T10:00:00Z") is None


# What a file is


@pytest.mark.parametrize(
    ("type", "disposition", "expected"),
    [
        ("application/pdf; name=a.pdf", "", ["a.pdf"]),
        # Apple Mail marks a PDF so.
        ("application/pdf", "inline; filename=a.pdf", ["a.pdf"]),
        ("text/plain; name=a.txt", "", ["a.txt"]),
        ("text/csv", "attachment", [None]),
        ("", "attachment; filename=a.pdf", ["a.pdf"]),
        ("image/png; name=a.png", "", ["a.png"]),
        ("x; name=a.x", "", ["a.x"]),
        # No files.
        ("text/html", "", []),
        ("text/html", 'inline; filename=""', []),
        ("image/png", "", []),
        ("application/pkcs7-signature; name=smime.p7s", "attachment", []),
        ("application/x-pkcs7-signature; name=smime.p7s", "", []),
        ("application/pgp-signature; name=signature.asc", "", []),
        ("application/pgp-keys; name=key.asc", "attachment", []),
        ("text/calendar; name=invite.ics", "attachment", []),
        ("application/ics; name=invite.ics", "", []),
        ("application/applefile; name=a.pdf", "attachment", []),
        ("text/rfc822-headers; name=a.txt", "attachment", []),
    ],
)
def test_what_a_file_is(type, disposition, expected):
    raw = message(TEXT, part(type, disposition=disposition))
    assert names(raw) == expected
    assert reasons(raw) == ""


def image(name: str, disposition: str, headers: str = "Content-ID: <a>") -> bytes:
    disposition = f"{disposition}; filename={name}"
    return part("image/png", name.encode(), disposition=disposition, headers=headers)


def test_an_image_that_the_text_shows():
    html = part("text/html", b"<img src=cid:a>")
    shown, attached = image("a.png", "inline"), image("b.png", "attachment")
    raw = message(multipart("related", html, shown, attached), file())
    assert names(raw) == ["b.png", "a.pdf"]
    found = read(raw)
    assert found is not None and found.images == 1 and not found.reasons
    # Beside the text and not in it, it is a file. iOS writes a photo so.
    assert names(message(TEXT, shown)) == ["a.png"]
    # Without a Content-ID the text cannot show it.
    bare = image("a.png", "inline", headers="")
    assert names(message(multipart("related", html, bare))) == ["a.png"]


def test_a_message_that_only_shows_images():
    shown = multipart("related", TEXT, image("a.png", "inline"))
    # Not in `left_out`: many programs put a logo under each message.
    assert read(message(shown, sender="x@example.co.jp")) == Reading(images=1)
    assert read(message(shown, to="x@example.co.jp")) is None


ENCRYPTED = multipart(
    "encrypted",
    part("application/pgp-encrypted"),
    part("application/octet-stream; name=encrypted.asc"),
)
FORWARDED = message(TEXT, multipart("mixed", file()))


@pytest.mark.parametrize(
    ("added", "reason"),
    [
        (part("application/pkcs7-mime", disposition="attachment"), "encrypted"),
        (part("application/x-pkcs7-mime; name=smime.p7m"), "encrypted"),
        (ENCRYPTED, "encrypted"),
        (part("application/ms-tnef; name=winmail.dat"), "winmail.dat"),
        (part("application/ms-tnef; name=a"), "winmail.dat"),
        (part("application/vnd.ms-tnef; name=a"), "winmail.dat"),
        (part("application/octet-stream; name=WINMAIL.DAT"), "winmail.dat"),
        (part("x/y; name=a", headers="X-Mozilla-Altered: Detached"), "was removed"),
        (part("text/x-moz-deleted; name=Deleted"), "was removed"),
        (part("message/external-body", b"X: y\n\n", encoding=""), "external-body"),
        (part("message/partial; id=x", b"X: y\n\n", encoding=""), "message/partial"),
        (part("message/rfc822", FORWARDED), "a message in it cannot be read"),
        (part("message/rfc822", FORWARDED, encoding=""), "message in it has a file"),
        (part("message/global", FORWARDED, encoding="8bit"), "in it has a file"),
        (part("application/pdf"), "has the type application/pdf and no name"),
        (part("application/pdf", disposition="inline"), "and no name"),
        (part("audio/mpeg"), "has the type audio/mpeg and no name"),
        (part("video/mp4"), "has the type video/mp4 and no name"),
        (part("multipart/mixed", b"--x\r\n", encoding=""), "cannot be told apart"),
        # RFC 2045 lets a program write the type so. The package `email` does not.
        (FORWARDED.replace(b"multipart/", b"(c) multipart/"), "cannot be told apart"),
        (FORWARDED.replace(b"multipart/", b"multipart / "), "cannot be told apart"),
        (part("application"), "a type that cannot be read"),
        (part("(c)"), "a type that cannot be read"),
        (part("message/x-a; name=a.pdf", b"x", encoding=""), "the type message/x-a"),
        (part("message/x-a", b"x", encoding=""), "the type message/x-a"),
        (
            part("message/delivery-status", b"a", disposition="attachment"),
            "has the type message/delivery-status",
        ),
        (
            part("message/disposition-notification; name=a.pdf", b"x: y"),
            "has the type message/disposition-notification",
        ),
        (
            multipart(
                "report",
                part("message/feedback-report", b"a", disposition="attachment"),
            ),
            "has the type message/feedback-report",
        ),
        (
            multipart("report", part("message/x-a; name=a", b"x", encoding="")),
            "the type message/x-a",
        ),
    ],
)
def test_a_part_that_can_hide_a_file_is_listed(added, reason):
    alone = message(TEXT, added)
    assert reason in reasons(alone)
    assert names(alone) == []
    # The other files are recorded.
    both = message(TEXT, added, file("b.pdf"))
    assert reason in reasons(both)
    assert names(both) == ["b.pdf"]
    # The same mail inside the company is not listed.
    assert read(message(TEXT, added, to="x@example.co.jp")) is None


def test_no_part_of_an_encrypted_part_is_a_file():
    raw = message(TEXT, multipart("encrypted", multipart("mixed", file())))
    assert names(raw) == []
    assert "encrypted" in reasons(raw)


def test_a_forwarded_message_without_a_file():
    inner = part("message/rfc822", message(TEXT), encoding="")
    assert read(message(TEXT, inner)) is None
    # The images that its text shows do not count: a forwarded logo says nothing.
    shown = message(multipart("related", TEXT, image("a.png", "inline")))
    inner = part("message/rfc822", shown, encoding="")
    assert read(message(TEXT, inner)) is None


@pytest.mark.parametrize(
    "type",
    [
        "delivery-status",
        "disposition-notification",
        "feedback-report",
        "global-delivery-status",
        "global-disposition-notification",
        "global-headers",
    ],
)
def test_a_report_about_a_message(type):
    alone = part(f"message/{type}", b"A: b\r\n", encoding="")
    assert read(message(TEXT, alone)) is None
    # Thunderbird writes the parts of a read receipt so. The last one has the subject of
    # a mail that the owner got.
    receipt = multipart(
        "report",
        TEXT,
        part(f'message/{type}; name="MDNPart2.txt"', b"A: b\r\n", disposition="inline"),
        part(
            'text/rfc822-headers; name="MDNPart3.txt"',
            b"Subject: secret\r\n",
            disposition="inline",
        ),
    )
    assert read(message(receipt)) is None


def test_a_file_that_cannot_be_read_does_not_take_the_others_with_it():
    encoding = "Content-Transfer-Encoding: base64"
    pdf = "application/pdf; name="
    damaged = part(pdf + "a.pdf", b"QQ==QQ==", headers=encoding, encoding="")
    odd = part(pdf + "c.pdf", b"x", encoding="x-gzip")
    raw = message(damaged, odd, file("b.pdf"))
    assert names(raw) == ["b.pdf"]
    text = reasons(raw)
    assert "the file 'a.pdf' cannot be read: there is data after the end" in text
    assert "the file 'c.pdf' cannot be read: its transfer encoding 'x-gzip'" in text


def test_a_file_that_the_caller_leaves_out():
    raw = message(TEXT, file("terms.pdf", b"terms"), file())
    assert names(raw, leave_out=frozenset({sha512(b"terms")})) == ["a.pdf"]
    only = message(TEXT, file("terms.pdf", b"terms"), to=None)
    assert read(only, leave_out=frozenset({sha512(b"terms")})) is None


def test_two_files_with_the_same_bytes_are_one():
    raw = message(file("a.pdf"), file("b.pdf"), file("c.pdf", b"other"))
    assert names(raw) == ["a.pdf", "c.pdf"]


@pytest.mark.parametrize(
    ("encoding", "data", "expected"),
    [
        ("quoted-printable", b"a=3Db=\r\nc=20\r\n", b"a=bc \r\n"),
        ("Quoted-Printable (x)", b"=E9", b"\xe9"),
        ("BASE64", b"QUJD", b"ABC"),
        ("7bit", b"a\r\nb", b"a\r\nb"),
        ("8bit", b"\xe9\\u0041\r\n\r\n", b"\xe9\\u0041\r\n\r\n"),
        ("8bit", b"\\u0041", b"\\u0041"),
        ("binary", b"\0\xff\n\r\r\n", b"\0\xff\n\r\r\n"),
        ("", b"", b""),
    ],
)
@pytest.mark.parametrize("charset", ["utf-8", "idna", "none"])
def test_the_bytes_of_a_file(encoding, data, expected, charset):
    headers = f"text/plain; charset={charset}; name=a.txt"
    found = read(message(TEXT, part(headers, data, encoding=encoding)))
    assert found is not None
    assert [one.data for one in found.files] == [expected]


# What a hostile or damaged message does


def test_a_message_that_the_package_cannot_read_is_listed(monkeypatch):
    def fail(*_, **__):
        raise RecursionError("too deep")

    monkeypatch.setattr(message_module, "message_from_bytes", fail)
    assert reasons(message(file())) == "it cannot be read: RecursionError: too deep"
    monkeypatch.setattr(message_module, "message_from_bytes", lambda *_, **__: None)
    assert "it cannot be read: AttributeError" in reasons(message(file()))


def test_a_lack_of_memory_is_not_a_fault_of_the_message(monkeypatch):
    def fail(*_, **__):
        raise MemoryError

    monkeypatch.setattr(message_module, "message_from_bytes", fail)
    with pytest.raises(MemoryError):
        read(message(file()))
    monkeypatch.setattr(message_module, "_recipients", fail)
    with pytest.raises(MemoryError):
        reader().wants(b"To: a@b.example\r\n\r\n", None)


def test_parts_in_each_other():
    raw = file()
    for _ in range(3000):
        raw = b'Content-Type: multipart/mixed; boundary="b"\r\n\r\n--b\r\n' + raw
    head = message().partition(b"MIME-Version")[0]
    found = read(head + raw)
    # One version of Python reads it, and another gives up. It is never lost in silence.
    assert found is not None and (found.is_sent or found.reasons)


@pytest.mark.parametrize("raw", [b"", b"\r\n", b":\r\n\r\n", b"\r\n\0\xff\r\ry"])
def test_a_message_without_a_header(raw):
    assert read(raw) is None


# What a program or a server can put into a header so that `email` ends it there.
DAMAGE = [
    b"Subject: a long one\r\nthat goes on",
    "Subject: 見積\r\n書".encode(),
    b"Cc : x@example.co.jp",
    b">From tanaka",
    b"Subject: x\r",
    b"Subject: x\ry",
    b"\r",
]


@pytest.mark.parametrize("line", DAMAGE)
@pytest.mark.parametrize("to", ["s@out.example", "x@example.co.jp"])
def test_a_message_with_a_damaged_header_is_listed(line, to):
    raw = message(TEXT, file(), to=to)
    at = [i for i in range(len(raw)) if raw.startswith(b"\r\n", i)]
    head = [i for i in at if i <= raw.index(b"\r\n\r\n")]
    for i in head:
        damaged = raw[:i] + b"\r\n" + line + raw[i:]
        found = read(damaged)
        # Also if all that is left says that it went to a colleague.
        assert found is not None and not found.is_sent and not found.files
        text = "; ".join(found.reasons)
        assert "its recipients cannot be read: a line of the header is damaged" in text
        assert "a header in it is damaged" in text
    first = line + b"\r\n" + raw
    assert "is damaged" in reasons(first)


def test_a_header_whose_first_line_starts_with_a_space():
    # The package drops this line, and nothing else would tell of the recipient.
    raw = b" Cc: c@other.example\r\n" + message(TEXT, file())
    assert "a line of the header is damaged" in reasons(raw)
    pdf = b" Content-Type: application/pdf; name=a.pdf\r\nX: y\r\n\r\nx"
    raw = message(TEXT, pdf, file("b.pdf"))
    assert reasons(raw).startswith("a header in it is damaged")
    assert names(raw) == ["b.pdf"]


@pytest.mark.parametrize(
    ("line", "end"),
    [
        *((line, b"\r\n") for line in DAMAGE),
        # A CR before the LF would be a part of the line end.
        *((line, b"\n") for line in DAMAGE if not line.endswith(b"\r")),
    ],
)
def test_a_part_with_a_damaged_header_is_listed(line, end):
    whole = file("a.pdf")
    # With a CR, the reader does not know which part has it.
    others = [] if b"\r" in line.replace(b"\r\n", b"") else ["b.pdf"]
    at = [i for i in range(len(whole)) if whole.startswith(b"\r\n", i)]
    for i in (one for one in at if one <= whole.index(b"\r\n\r\n")):
        damaged = whole[:i] + b"\r\n" + line + whole[i:]
        for kind in ("mixed", "related"):
            raw = message(TEXT, multipart(kind, damaged), file("b.pdf", b"b"))
            found = reader().read(
                raw.replace(b"\r\n", end), is_draft=False, received=RECEIVED
            )
            # The bytes of the first one are not recorded with a part of its header.
            assert found is not None and found.is_sent
            assert [one.filename for one in found.files] == others
            assert [one[:25] for one in found.reasons] == ["a header in it is damaged"]


@pytest.mark.parametrize("line", DAMAGE)
@pytest.mark.parametrize("type", ["message/rfc822", "Message/RFC822"])
@pytest.mark.parametrize("added", ["", "Content-Description: x"])
def test_a_forwarded_message_with_a_damaged_header_is_listed(line, type, added):
    whole = b"From: a@b.example\r\n" + line + b"\r\n" + file("a.pdf")
    inner = part(type, whole, encoding="", headers=added)
    raw = message(TEXT, inner, file("b.pdf", b"b"))
    assert reasons(raw).startswith("a header in it is damaged")


def test_a_damaged_line_between_two_parts():
    raw = message(TEXT, file("a.pdf"), file("b.pdf"))
    at = raw.rindex(b"\r\n--", 0, raw.index(b"a.pdf"))
    end = raw.index(b"\r\n", at + 2)
    # The package takes it for the line and an empty header, and the file for text.
    for cr in (b"\r", b"\r\r"):
        damaged = raw[:end] + cr + raw[end:]
        assert reasons(damaged).startswith("a header in it is damaged")
        assert names(damaged) == []


def test_the_parts_of_a_part_with_a_damaged_header():
    inner = multipart("mixed", file()).replace(b"\r\n\r\n", b"\r\nbroken\r\n\r\n", 1)
    raw = message(TEXT, inner)
    assert names(raw) == []
    assert reasons(raw).startswith("a header in it is damaged")


def test_a_carriage_return_outside_the_headers_is_no_damage():
    lines = part("text/plain; name=a.txt", b"a\rb\r\r\n--\r\nc\r\n", encoding="8bit")
    raw = message(TEXT, lines)
    assert "damaged" in reasons(raw + b"--\r\nx\r\r\n")
    raw = message(TEXT, part("text/plain; name=a.txt", b"a\rb\r\r\nc", encoding="8bit"))
    for end in (b"\r\n", b"\n"):
        given = raw.replace(b"\r\n", end)
        found = reader().read(given, is_draft=False, received=RECEIVED)
        assert found is not None and not found.reasons
        assert [one.data for one in found.files] == [b"a\rb\r" + end + b"c"]
    # A message without parts has no header but its own.
    pdf = part("application/pdf; name=a.pdf", b"x\r\n-- \r\na\rb", encoding="8bit")
    assert names(message(id="<1@x>").partition(b"MIME-Version")[0] + pdf) == ["a.pdf"]


def test_a_message_with_very_many_parts(monkeypatch):
    monkeypatch.setattr(message_module, "_MOST_PARTS", 5)
    assert names(message(TEXT, file()) + b"--b\r\n" * 2) == ["a.pdf"]
    text = "it cannot be read: Unreadable: over 5 of its lines start with --"
    for end in (b"\r\n", b"\n", b"\r"):
        raw = message(TEXT, file()) + (b"--b" + end) * 5
        assert reasons(raw) == text


def test_a_header_that_is_too_long_for_a_record(monkeypatch):
    # In UTF-8, `%25` and `%FF` are three times as long as what they stand for.
    assert 3 * message_module._LONGEST_HEADER < Limits().json_bytes / 4
    monkeypatch.setattr(message_module, "_LONGEST_HEADER", 100)
    assert names(message(file("a" * 20))) == ["a" * 20]
    raw = message(TEXT, file("a" * 100))
    assert "Unreadable: its content-type is over 100 bytes long" in reasons(raw)
    raw = message(TEXT, file(), to="a" * 100 + "@b.example")
    assert "its recipients cannot be read: its to is over 100 bytes" in reasons(raw)


def test_the_parts_are_those_of_the_package():
    raw = message(TEXT, multipart("alternative", TEXT, file()), file("b.pdf"))
    walked = [
        one for one in email.message_from_bytes(raw).walk() if not one.is_multipart()
    ]
    leaves = message_module._leaves(email.message_from_bytes(raw))
    assert [one.type for one in leaves] == [one.get_content_type() for one in walked]
