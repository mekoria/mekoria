"""The connector for sent mail, against a server in memory."""

import imaplib
import io
from collections.abc import Iterable
from datetime import date, datetime

import pytest
from mail_server import TEXT, FakeFolder, FakeServer, file, message, part

from mekoria import ids
from mekoria.export import Series
from mekoria.models import Document, Event, Person, Source, Version
from mekoria.sdk.mail import Count, MailConnector, server
from mekoria.validate import validate
from mekoria.values import sha512

ACCOUNT = "tanaka@example.co.jp"
DIGEST = sha512(b"%PDF-1.7 the file")


def connector(source: FakeServer, account: str = ACCOUNT, **changes) -> MailConnector:
    settings = {
        "connect": source.connect,
        "inside": ["example.co.jp"],
        "since": date(2026, 1, 1),
    }
    return MailConnector(account, **{**settings, **changes})


def numbered(number: int, *parts: bytes, **fields) -> bytes:
    """Return a message with a file of its own."""
    parts = parts or (TEXT, file(f"{number}.pdf", b"file %d" % number))
    return message(*parts, id=f"<{number}@example.co.jp>", **fields)


def filled(*messages: bytes) -> FakeServer:
    source = FakeServer()
    source.sent.add(*messages)
    return source


def sync(one: MailConnector, cursor=None) -> tuple[list[str | None], dict]:
    """Return the filenames that a sync gives, and its cursor."""
    found, cursor = one.sync(cursor)
    return [version.filename for version in found], cursor


# A run


def test_a_run_writes_who_got_which_file(tmp_path):
    source = filled(
        message(
            TEXT,
            file("見積書.pdf"),
            to="佐藤 <sato@out.example>, x@example.co.jp, Kato@Out.example",
        )
    )
    one = connector(source, owner_name="田中 花子")
    result = one.run(tmp_path)
    assert result.export is not None and not result.skipped
    assert validate([result.export.path]).result == "valid"
    series = Series([result.export.path])

    [origin] = series.records(Source)
    assert (origin.kind, origin.account) == ("imap", ACCOUNT)
    [document] = series.records(Document)
    assert document.native_id == f"<1@example.co.jp>/attachment/{DIGEST}"
    [version] = series.records(Version)
    assert version.native_id == DIGEST == version.content.digest
    assert (version.filename, version.location) == ("見積書.pdf", "Sent")
    assert version.occurred_at == "2026-01-05T10:00:00+09:00"
    assert series.read_content(version) == b"%PDF-1.7 the file"
    assert version.access is not None
    assert [(one.principal_kind, one.principal) for one in version.access] == [
        ("user", ACCOUNT)
    ]

    [event] = series.records(Event)
    assert event.id == ids.event_id(origin.id, "sent_external", f"{version.id}:sent")
    assert event.occurred_at == version.occurred_at
    people = {person.id: person for person in series.records(Person)}
    # The colleague is not recorded.
    assert {person.display_name for person in people.values()} == {
        "田中 花子",
        "佐藤",
        "Kato@Out.example",
    }
    assert event.recipients is not None
    to = [people[id].identifiers[0].value for id in event.recipients]
    assert to == ["sato@out.example", "Kato@Out.example"]
    assert people[event.actor_id].identifiers[0].value == ACCOUNT
    # The colleague, the subject and the text are nowhere in the export.
    for path in result.export.path.rglob("*.jsonl"):
        assert b"x@example.co.jp" not in path.read_bytes()

    assert one.run(tmp_path).export is None


def test_the_owner_without_a_name_and_with_a_name_that_is_encoded():
    [version] = connector(filled(message(file()))).sync(None)[0]
    assert version.events[0].actor.name == ACCOUNT
    [version] = connector(filled(message(file())), owner_name="100%").sync(None)[0]
    assert version.events[0].actor.name == "100%25"


def test_a_mail_from_another_address_of_the_owner_has_the_same_actor():
    source = filled(message(file(), sender="Info <info@example.co.jp>"))
    [version] = connector(source, senders=["Info@example.co.jp"]).sync(None)[0]
    assert version.events[0].actor.identifiers[0].value == ACCOUNT
    assert version.access is not None
    assert [one.principal for one in version.access] == [ACCOUNT]


def test_later_runs_read_only_what_is_new(tmp_path):
    source = filled(numbered(1), numbered(2))
    one = connector(source)
    assert one.run(tmp_path).export is not None
    source.sent.add(numbered(3), numbered(4, to="x@example.co.jp"))
    source.commands.clear()
    result = one.run(tmp_path)
    assert result.export is not None
    assert [one.filename for one in result.export.records(Version)] == ["3.pdf"]
    assert source.fetched() == ["3"]
    assert validate(sorted(tmp_path.glob("0*"))).result == "valid"
    # The last message is not read again, though `5:*` has it.
    source.commands.clear()
    assert one.run(tmp_path).export is None
    assert source.commands[-2:] == [
        "UID SEARCH 1:4 UID 5:* SINCE 31-Dec-2025",
        "LOGOUT",
    ]


def test_a_message_that_is_read_again_writes_nothing(tmp_path):
    source = filled(numbered(1))
    assert connector(source).run(tmp_path).export is not None
    source.sent.validity += 1
    source.commands.clear()
    assert connector(source).run(tmp_path).export is None
    assert source.fetched() == ["1"]


def test_an_empty_folder():
    one = connector(FakeServer())
    names, cursor = sync(one)
    assert names == [] and cursor["folders"] == {"Sent": [7, 0]}
    assert not one.has_more


# The cursor


@pytest.mark.parametrize(
    "changes",
    [
        {"inside": ["example.co.jp", "other.example"]},
        {"senders": ["info@example.co.jp"]},
        {"leave_out": [sha512(b"x")]},
        {"since": date(2026, 1, 2)},
    ],
)
def test_another_setting_reads_everything_again(changes):
    source = filled(numbered(1))
    _, cursor = sync(connector(source))
    assert sync(connector(source), cursor)[0] == []
    assert sync(connector(source, **changes), cursor)[0] == ["1.pdf"]


def test_other_rules_read_everything_again(monkeypatch):
    source = filled(numbered(1))
    _, cursor = sync(connector(source))
    monkeypatch.setattr("mekoria.sdk.mail.RULES", 2)
    assert sync(connector(source), cursor)[0] == ["1.pdf"]


def test_the_order_of_a_setting_does_not_matter():
    source = filled(numbered(1))
    _, cursor = sync(connector(source, inside=["a.example", "Example.co.jp"]))
    one = connector(source, inside=["example.co.jp", "A.example"], owner_name="x")
    assert sync(one, cursor)[0] == []


def test_a_run_that_fails_keeps_the_cursor(tmp_path):
    source = filled(numbered(1), numbered(2))
    source.fails_at = "UID FETCH 2 "
    one = connector(source)
    with pytest.raises(TimeoutError):
        one.run(tmp_path)
    assert not source.connected
    # It does not wait for the answer to a LOGOUT.
    assert source.logouts == 0
    assert not list(tmp_path.glob("0*"))
    source.fails_at = None
    result = one.run(tmp_path)
    assert result.export is not None
    assert len(list(result.export.records(Version))) == 2


@pytest.mark.parametrize("command", ["LIST", "EXAMINE", "UID SEARCH", "UID FETCH"])
def test_a_lost_connection_is_closed(command):
    source = filled(numbered(1))
    source.fails_at = command
    with pytest.raises(TimeoutError):
        sync(connector(source))
    assert source.logins == 1 and not source.connected


def test_the_connector_logs_out(tmp_path):
    source = filled(numbered(1), numbered(2))
    connector(source).run(tmp_path)
    assert (source.logins, source.logouts, source.connected) == (1, 1, set())
    # Also if not all that was found is read.
    found, _ = connector(source).sync(None)
    assert isinstance(found, Iterable)
    for _ in found:
        break
    del found, _
    import gc

    gc.collect()
    assert not source.connected


# How much a run reads


def test_a_run_ends_at_max_bytes(tmp_path):
    source = filled(*(numbered(number) for number in range(1, 6)))
    size = len(source.sent.messages[0].data)
    one = connector(source, max_bytes=3 * size)
    runs = []
    while True:
        result = one.run(tmp_path)
        assert result.export is not None
        runs.append(sorted(one.filename for one in result.export.records(Version)))
        if not one.has_more:
            break
    # The headers count too.
    assert runs == [["1.pdf", "2.pdf"], ["3.pdf", "4.pdf"], ["5.pdf"]]


def test_a_run_reads_one_message_at_least():
    source = filled(numbered(1), numbered(2))
    one = connector(source, max_bytes=1)
    names, cursor = sync(one)
    assert (names, one.has_more) == (["1.pdf"], True)
    names, cursor = sync(one, cursor)
    assert (names, one.has_more) == (["2.pdf"], False)


def test_a_message_that_is_not_fetched_counts_by_its_header():
    large = file("large.pdf", b"x" * 100_000)
    source = filled(numbered(1, large, to="x@example.co.jp"), numbered(2))
    one = connector(source, max_bytes=5_000)
    assert (sync(one)[0], one.has_more) == (["2.pdf"], False)


@pytest.mark.parametrize(("spare", "names"), [(0, ["1.pdf"]), (-1, [])])
def test_the_headers_count_for_max_bytes(spare, names):
    raw = numbered(1)
    header = raw.partition(b"\r\n\r\n")[0] + b"\r\n\r\n"
    inside = numbered(2, to="x@example.co.jp")
    read = len(inside.partition(b"\r\n\r\n")[0]) + 4
    source = filled(inside, raw)
    one = connector(source, max_bytes=read + len(header) + len(raw) + spare)
    assert sync(one)[0] == names
    assert one.has_more is (not names)


def test_max_bytes_is_for_all_the_folders():
    source = FakeServer(FakeFolder("A"), FakeFolder("B"))
    source.folders[0].add(numbered(1))
    source.folders[1].add(numbered(2))
    one = connector(source, folders=["A", "B"], max_bytes=500)
    names, cursor = sync(one)
    assert (names, one.has_more) == (["1.pdf"], True)
    assert cursor["folders"] == {"A": [7, 1], "B": [7, 0]}
    assert sync(one, cursor)[0] == ["2.pdf"]


def test_many_messages_are_asked_for_in_parts(monkeypatch):
    monkeypatch.setattr(server, "_SEARCHED", 4)
    monkeypatch.setattr(server, "_FETCHED", 3)
    source = filled(*(numbered(number) for number in range(1, 11)))
    assert sync(connector(source))[0] == [f"{number}.pdf" for number in range(1, 11)]
    searches = [one for one in source.commands if one.startswith("UID SEARCH")]
    # The last ones first: if one is deleted meanwhile, the others move down.
    assert [one.split()[2] for one in searches] == ["7:10", "3:6", "1:2"]
    headers = [one.split()[2] for one in source.commands if "HEADER" in one]
    assert headers == ["1,2,3", "4,5,6", "7,8,9", "10"]


def test_the_answer_to_a_search_is_never_too_long_for_imaplib():
    # The numbers have at most ten digits, and a space.
    assert server._SEARCHED * 11 < 1_000_000


def test_messages_that_the_server_got_before_since():
    source = FakeServer()
    source.sent.add(numbered(1), received="30-Dec-2025 10:00:00 +0900")
    # The day before is asked for, because the server ignores the zone.
    source.sent.add(numbered(2), received="31-Dec-2025 10:00:00 +0900")
    assert sync(connector(source))[0] == ["2.pdf"]


def test_mail_inside_the_company_is_not_fetched():
    source = filled(numbered(1, to="x@example.co.jp"), numbered(2))
    assert sync(connector(source))[0] == ["2.pdf"]
    assert source.fetched() == ["2"]


def test_a_file_is_given_as_a_function_that_opens_it():
    found, _ = connector(filled(message(file()))).sync(None)
    [version] = found
    assert callable(version.content)
    opened = version.content()
    assert isinstance(opened, io.BytesIO) and opened.read() == b"%PDF-1.7 the file"


# What the server answers


@pytest.mark.parametrize("items_after", [False, True])
@pytest.mark.parametrize("draft", ["\\Draft", "\\draft"])
def test_the_order_of_the_items_in_an_answer(items_after, draft):
    source = filled(numbered(1), numbered(2))
    source.sent.messages[1].flags = f"\\Seen {draft}"
    source.items_after = items_after
    one = connector(source)
    assert sync(one)[0] == ["1.pdf"]
    assert [entry.reason for entry in one.left_out] == ["it is a draft"]


def test_each_answer_has_its_own_text():
    found = [
        *server._answers(
            [b'1 (UID 5 BODY[HEADER] "")', (b"2 (UID 6 BODY[] {1}", b"x"), b")"]
        ),
    ]
    assert found == [
        (b'1 (UID 5 BODY[HEADER] "")', None),
        (b"2 (UID 6 BODY[] {1} )", b"x"),
    ]


@pytest.mark.parametrize("gone", [None, b"NIL", b'""', b"{0}\r\n"])
@pytest.mark.parametrize("items_after", [False, True])
def test_a_message_that_is_gone_is_listed(gone, items_after):
    source = filled(numbered(1), numbered(2), numbered(3))
    source.gone, source.items_after = gone, items_after
    source.loses, source.loses_early = {1}, {3}
    one = connector(source)
    assert sync(one)[0] == ["2.pdf"]
    text = "it was gone when it was fetched"
    assert [(entry.uid, entry.occurred_at, entry.reason) for entry in one.left_out] == [
        (1, "2026-01-05T10:00:05+09:00", text),
        # Dovecot gives a date in 1970, which is before the first day to read.
        (3, None, text),
    ]


def test_a_folder_that_is_made_again_during_a_run():
    source = filled(numbered(1))
    found, _ = connector(source).sync(None)
    source.sent.validity += 1
    with pytest.raises(imaplib.IMAP4.error, match="'Sent' was made again"):
        list(found)
    assert not source.connected


def test_a_command_that_the_server_refuses(monkeypatch):
    source = filled(numbered(1))
    monkeypatch.setattr(source.sent, "name", 'Sent "x"')
    assert sync(connector(source))[0] == ["1.pdf"]
    one = connector(source)
    original = one._connect

    def connect():
        connection = original()
        monkeypatch.setattr(connection, "_do_search", lambda _: ([], "NO try later"))
        return connection

    one._connect = connect
    with pytest.raises(imaplib.IMAP4.error, match="NO to SEARCH: try later"):
        sync(one)


# Folders


def test_the_folder_that_the_server_marks():
    source = FakeServer(
        FakeFolder("INBOX"), FakeFolder("Gesendet", "\\HasNoChildren \\SENT")
    )
    source.folders[1].add(numbered(1))
    assert sync(connector(source))[0] == ["1.pdf"]


@pytest.mark.parametrize("abilities", ["SPECIAL-USE LIST-EXTENDED", "SPECIAL-USE"])
def test_the_server_is_asked_for_the_marks_if_it_can_be(abilities):
    source = filled(numbered(1))
    source.abilities += f" {abilities}"
    source.shows_marks = "EXTENDED" not in abilities
    assert sync(connector(source))[0] == ["1.pdf"]


@pytest.mark.parametrize("marks", [[], ["\\Sent", "\\Sent"]])
def test_no_marked_folder_or_several(marks):
    folders = [FakeFolder(f"F{number}", mark) for number, mark in enumerate(marks)]
    source = FakeServer(FakeFolder("&kAFP4W4IMH8w4TD8MOs-"), *folders)
    with pytest.raises(ValueError, match=f"marks {len(marks)} folders") as caught:
        connector(source).sync(None)
    assert "'送信済みメール'" in str(caught.value)
    assert not source.connected


def test_the_folders_that_the_caller_names():
    source = FakeServer(
        FakeFolder("&kAFP4W4IMH8-"),
        FakeFolder('A "b" \\ c'),
        FakeFolder("{Tom & Co".replace("&", "&-")),
        FakeFolder("Sent", "\\Sent"),
    )
    for number, folder in enumerate(source.folders):
        folder.add(numbered(number))
    names = ['A "b" \\ c', "送信済み", "Tom & Co", "送信済み"]
    found = list(connector(source, folders=names).sync(None)[0])
    assert [(one.filename, one.location) for one in found] == [
        ("1.pdf", 'A "b" \\ c'),
        ("0.pdf", "送信済み"),
        ("2.pdf", "Tom & Co"),
    ]


def test_a_folder_whose_name_is_not_in_the_utf_7_of_imap():
    source = FakeServer(
        FakeFolder("送信 100%"), FakeFolder("&AAA"), FakeFolder("&!!!-")
    )
    for number, folder in enumerate(source.folders):
        folder.add(numbered(number))
    names = ["送信 100%", "&AAA", "&!!!-"]
    found = list(connector(source, folders=names).sync(None)[0])
    assert [one.location for one in found] == ["送信 100%25", "&AAA", "&!!!-"]
    assert server._folder_name(b"a\xff") == "a\\xff"


@pytest.mark.parametrize(
    "mark", ["\\All", "\\Archive", "\\Drafts", "\\Flagged", "\\Junk", "\\trash"]
)
def test_a_named_folder_that_has_more_than_sent_mail(mark):
    source = FakeServer(FakeFolder("All Mail", f"\\HasNoChildren {mark}"))
    with pytest.raises(ValueError, match="'All Mail' as .*more than sent mail"):
        connector(source, folders=["All Mail"]).sync(None)


def test_a_folder_that_does_not_exist_or_cannot_be_opened():
    source = FakeServer(FakeFolder("[Gmail]", "\\Noselect"), FakeFolder("INBOX"))
    for name in ("Sent", "[Gmail]"):
        with pytest.raises(ValueError, match="there is no folder .* has 'INBOX'"):
            connector(source, folders=[name]).sync(None)


# Connections that are refused


@pytest.mark.parametrize(
    "welcome",
    [
        "OK The Microsoft Exchange IMAP4 service is ready.",
        "OK The Microsoft Exchange IMAP4 service is ready. [QQBCAA==]",
        "OK MICROSOFT EXCHANGE Server 2003 IMAP4rev1",
    ],
)
def test_exchange_is_refused(welcome):
    source = FakeServer(welcome=welcome)
    for ask in (lambda one: one.sync(None), lambda one: one.survey()):
        with pytest.raises(ValueError, match="Microsoft Exchange, which can leave"):
            ask(connector(source))
    assert not source.connected and not source.commands


def test_a_connection_without_a_timeout_is_refused(monkeypatch):
    source = FakeServer()
    source.timeout = None
    with pytest.raises(ValueError, match="no timeout"):
        connector(source).sync(None)
    assert not source.connected


def test_a_connection_without_a_socket_is_refused():
    source = FakeServer()

    def connect():
        connection = source.connect()
        connection.sock = None
        return connection

    with pytest.raises(ValueError, match="no timeout"):
        connector(source, connect=connect).sync(None)


def test_a_connection_that_changes_the_names_of_folders_is_refused():
    source = FakeServer()

    def connect():
        connection = source.connect()
        connection.utf8_enabled = True
        return connection

    with pytest.raises(ValueError, match="UTF8=ACCEPT"):
        connector(source, connect=connect).sync(None)


# What is left out


def test_what_is_left_out_is_listed_for_one_run(tmp_path):
    source = filled(
        numbered(1),
        numbered(2, sender="suzuki@example.co.jp"),
        numbered(3, file(), part("application/ms-tnef")),
    )
    one = connector(source)
    result = one.run(tmp_path)
    assert result.export is not None and not result.skipped
    assert [
        (entry.folder, entry.uid, entry.message_id, entry.occurred_at, entry.reason)
        for entry in one.left_out
    ] == [
        (
            "Sent",
            2,
            "<2@example.co.jp>",
            "2026-01-05T10:00:00+09:00",
            "its From is not the owner",
        ),
        (
            "Sent",
            3,
            "<3@example.co.jp>",
            "2026-01-05T10:00:00+09:00",
            "it has a winmail.dat, which can have files",
        ),
    ]
    # The file beside the winmail.dat is recorded, and the cursor is past all three.
    assert len(list(result.export.records(Version))) == 2
    assert one.run(tmp_path).export is None
    assert one.left_out == []


def test_a_copy_of_a_message_with_other_recipients_is_listed(tmp_path):
    # Such as one that the server keeps, and one that the mail program puts beside it.
    bcc = {"headers": "Bcc: hidden@other.example"}
    source = filled(
        numbered(1),
        numbered(1, **bcc),
        numbered(1),
        numbered(2, **bcc),
        numbered(2),
        # Another file and one that the first copy has.
        numbered(1, file("1.pdf", b"file 1"), file("new.pdf", b"new"), **bcc),
    )
    one = connector(source)
    found = one.survey()
    assert (found.messages, found.files) == (3, ())
    result = one.run(tmp_path)
    assert result.export is not None
    names = [version.filename for version in result.export.records(Version)]
    assert names == ["1.pdf", "2.pdf", "new.pdf"]
    to = [len(event.recipients or ()) for event in result.export.records(Event)]
    assert to == [1, 2, 2]
    text = "it has a recipient that the copy which was read before does not have"
    assert [(entry.uid, entry.reason) for entry in one.left_out] == [
        (2, text),
        (6, text),
    ]
    assert found.left_out == tuple(one.left_out)


def test_a_copy_that_is_not_recorded_does_not_hide_the_next_one():
    source = filled(
        numbered(1),
        numbered(1),
        numbered(2, headers="Bcc:"),
        numbered(2, headers="Bcc: hidden@other.example"),
    )
    source.sent.messages[0].flags = "\\Draft"
    one = connector(source)
    assert sync(one)[0] == ["1.pdf", "2.pdf"]
    assert [entry.uid for entry in one.left_out] == [1, 3]


def test_the_same_message_in_two_folders_is_not_listed():
    source = FakeServer(FakeFolder("A"), FakeFolder("B"))
    for folder in source.folders:
        folder.add(numbered(1), numbered(2, sender="s@out.example"))
    one = connector(source, folders=["A", "B"])
    assert sync(one)[0] == ["1.pdf"]
    text = "its From is not the owner"
    assert [entry.reason for entry in one.left_out] == [text, text]


# The survey


def test_a_survey(tmp_path):
    terms = file("terms.pdf", b"terms")
    source = filled(
        *(
            numbered(number, file(f"{number}.pdf", b"%d" % number), terms)
            for number in range(19)
        ),
        numbered(19, terms, to="S <s@Out.example>, t@out.example, u@group.example"),
        numbered(20, sender="Old Name <tanaka@old.example>"),
        numbered(21, to="x@example.co.jp"),
        numbered(22, to=None),
    )
    one = connector(source, max_bytes=1)
    one.has_more = True
    found = one.survey()
    assert found.messages == 20
    assert found.outside == (
        Count("out.example", 21, "sato@out.example"),
        Count("group.example", 1, "u@group.example"),
    )
    assert found.senders == (Count("tanaka@old.example", 1, "<20@example.co.jp>"),)
    assert found.files == (Count(sha512(b"terms"), 20, "terms.pdf"),)
    assert found.images == 0
    assert [entry.uid for entry in found.left_out] == [21, 23]
    # It is no run.
    assert one.left_out == [] and one.has_more
    assert not source.connected and source.logouts == 1


def test_a_survey_counts_images_and_leaves_out_what_the_caller_does():
    image = part("image/png; name=a.png", headers="Content-ID: <a>")
    source = filled(message(image, file(), kind="related"))
    assert connector(source).survey().images == 1
    found = connector(source, leave_out=[DIGEST]).survey()
    assert (found.messages, found.images, found.outside) == (0, 1, ())
    assert found.left_out == ()
    source = filled(message(image, kind="related", to="x@example.co.jp"))
    assert connector(source).survey().images == 0


@pytest.mark.parametrize("command", ["LIST", "UID FETCH 2 "])
def test_a_survey_that_fails(command):
    source = filled(numbered(1), numbered(2))
    source.fails_at = command
    with pytest.raises(TimeoutError):
        connector(source).survey()
    assert not source.connected


# Settings


@pytest.mark.parametrize(
    ("changes", "error", "text"),
    [
        ({"inside": "example.co.jp"}, TypeError, "inside is a string"),
        ({"folders": "Sent"}, TypeError, "folders is a string"),
        ({"senders": "a@example.co.jp"}, TypeError, "senders is a string"),
        ({"leave_out": DIGEST}, TypeError, "leave_out is a string"),
        ({"since": datetime(2026, 1, 1)}, TypeError, "since is not a date"),
        ({"since": "2026-01-01"}, TypeError, "since is not a date"),
        ({"since": date(1969, 12, 31)}, ValueError, "before 1970"),
        ({"max_bytes": 0}, ValueError, "max_bytes"),
        ({"folders": []}, ValueError, "folders is empty"),
        ({"inside": []}, ValueError, "inside is empty"),
        ({"inside": ["example.co.jp", ""]}, ValueError, "not the name of a domain"),
        ({"inside": ["example.co.jp", "jp"]}, ValueError, "not the name of a domain"),
        ({"inside": [".example.co.jp"]}, ValueError, "not the name of a domain"),
        ({"inside": ["@example.co.jp"]}, ValueError, "not the name of a domain"),
        ({"inside": ["example.co.jp "]}, ValueError, "not the name of a domain"),
        ({"inside": ["other.example"]}, ValueError, "is not in inside"),
        ({"senders": ["a@other.example"]}, ValueError, "is not in inside"),
        ({"senders": ["example.co.jp"]}, ValueError, "is not one address"),
        ({"leave_out": ["sha512:00"]}, ValueError, "digest"),
        ({"leave_out": [DIGEST.upper()]}, ValueError, "digest"),
        ({"account": "Tanaka@example.co.jp"}, ValueError, "capital letters"),
        ({"account": "tanaka"}, ValueError, "is not one address"),
        ({"account": " tanaka@example.co.jp"}, ValueError, "is not one address"),
        ({"account": "<tanaka@example.co.jp>"}, ValueError, "is not one address"),
        ({"account": "a@example.co.jp,"}, ValueError, "is not one address"),
        ({"account": "50%@example.co.jp"}, ValueError, "is not one address"),
    ],
)
def test_settings_that_cannot_be_right(changes, error, text):
    with pytest.raises(error, match=text):
        connector(FakeServer(), **changes)
