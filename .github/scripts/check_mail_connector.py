"""Reads two mailboxes of a real IMAP server with the connector for sent mail.

The tests of the package have a server in memory, which answers as we read the
standard. This fills empty mailboxes on 127.0.0.1:1143, where check-dovecot.sh runs a
server. It needs `python/tests` in PYTHONPATH, for the messages.
"""

import imaplib
import tempfile
from datetime import date
from pathlib import Path

from mail_server import TEXT, file, message

from mekoria.export import Series
from mekoria.models import Event, Version
from mekoria.sdk.mail import MailConnector
from mekoria.validate import validate

JAPANESE = "送信済みメール"
# The same name in the UTF-7 of IMAP.
ENCODED = "&kAFP4W4IMH8w4TD8MOs-"
RECEIVED = '" 5-Jan-2026 10:00:05 +0900"'


def log_in(user: str) -> imaplib.IMAP4:
    connection = imaplib.IMAP4("127.0.0.1", 1143, timeout=30)
    connection.login(user, "secret")
    return connection


def ok(answer: tuple) -> None:
    assert answer[0] == "OK", answer


def add(
    user: str,
    folder: str,
    *messages: bytes,
    flags: str = r"(\Seen)",
    received: str = RECEIVED,
) -> None:
    connection = log_in(user)
    for one in messages:
        ok(connection.append(folder, flags, received, one))
    connection.logout()


def connector(user: str, **settings) -> MailConnector:
    return MailConnector(
        "tanaka@example.co.jp",
        connect=lambda: log_in(user),
        inside=["example.co.jp"],
        since=date(2026, 1, 1),
        **settings,
    )


def names(records) -> list[str | None]:
    return sorted(one.filename for one in records if isinstance(one, Version))


def check_a_marked_folder(exports: Path) -> None:
    connection = log_in("marked")
    print(connection.welcome, connection.capability())
    ok(connection.create("Sent"))
    connection.logout()
    large = bytes(range(256)) * 12_000
    add(
        "marked",
        "Sent",
        message(TEXT, file("a.pdf", b"one"), id="<a@example.co.jp>"),
        # More headers than one FETCH asks for.
        *(message(TEXT, id=f"<{n}@example.co.jp>") for n in range(120)),
        message(file("large.pdf", large), id="<large@example.co.jp>"),
        message(file("in.pdf"), to="x@example.co.jp", id="<in@example.co.jp>"),
    )
    add(
        "marked",
        "Sent",
        message(file("draft.pdf"), id="<draft@example.co.jp>"),
        flags=r"(\Draft)",
    )
    add(
        "marked",
        "Sent",
        message(
            file("old.pdf"),
            id="<old@example.co.jp>",
            date="Tue, 2 Dec 2025 10:00:00 +0900",
        ),
        received='" 2-Dec-2025 10:00:05 +0900"',
    )

    one = connector("marked")
    survey = one.survey()
    print(survey)
    assert survey.messages == 2
    assert [(count.value, count.messages) for count in survey.outside] == [
        ("out.example", 3)
    ]
    assert [left.reason for left in survey.left_out] == ["it is a draft"]

    first = one.run(exports).export
    assert first is not None and names(first.records()) == ["a.pdf", "large.pdf"]
    assert len(list(first.records(Event))) == 2
    series = Series([first.path])
    contents = {v.filename: series.read_content(v) for v in series.records(Version)}
    assert contents == {"a.pdf": b"one", "large.pdf": large}
    assert one.run(exports).export is None

    # Another program deletes the first message, and the owner sends one more.
    connection = log_in("marked")
    ok(connection.select("Sent"))
    ok(connection.store("1", "+FLAGS", r"(\Deleted)"))
    ok(connection.expunge())
    connection.logout()
    add("marked", "Sent", message(file("b.pdf"), id="<b@example.co.jp>"))
    second = one.run(exports).export
    assert second is not None and names(second.records()) == ["b.pdf"]
    assert validate([first.path, second.path]).result == "valid"


def check_a_named_folder(exports: Path) -> None:
    connection = log_in("plain")
    ok(connection.create(ENCODED))
    connection.logout()
    add("plain", ENCODED, message(file("見積書.pdf")))
    try:
        connector("plain").run(exports)
    except ValueError as error:
        print(error)
        assert JAPANESE in str(error)
    else:
        raise AssertionError("no folder is marked, and the run did not say so")
    export = connector("plain", folders=[JAPANESE]).run(exports).export
    assert export is not None
    [version] = export.records(Version)
    assert (version.location, version.filename) == (JAPANESE, "見積書.pdf")


with tempfile.TemporaryDirectory() as directory:
    check_a_marked_folder(Path(directory) / "marked")
    check_a_named_folder(Path(directory) / "plain")
print("The connector read both mailboxes.")
