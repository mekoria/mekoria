"""An IMAP server in memory, and the messages that the tests put into it.

`FakeServer.connect` returns a real `imaplib.IMAP4` whose lines go to this server and
not to a socket. So the tests run the parser of `imaplib` of each version of Python.
"""

import base64
import imaplib
import io
import re
from dataclasses import dataclass, field
from datetime import date


def message(
    *parts: bytes,
    to: str | None = "Sato <sato@out.example>",
    sender: str = "Tanaka <tanaka@example.co.jp>",
    id: str | None = "<1@example.co.jp>",
    date: str | None = "Mon, 5 Jan 2026 10:00:00 +0900",
    headers: str = "",
    kind: str = "mixed",
) -> bytes:
    """Return a message with some parts, as a mail program writes it."""
    lines = [f"From: {sender}"]
    if to is not None:
        lines.append(f"To: {to}")
    if date is not None:
        lines.append(f"Date: {date}")
    if id is not None:
        lines.append(f"Message-ID: {id}")
    lines += [*headers.splitlines(), "MIME-Version: 1.0"]
    head = "\r\n".join(lines).encode("utf-8", "surrogateescape")
    return head + b"\r\n" + multipart(kind, *parts)


def multipart(kind: str, *parts: bytes) -> bytes:
    """Return a part that has others. Its boundary depends on what is in it, so that one
    can be in another."""
    boundary = b"b%d" % sum(map(len, parts))
    head = b'Content-Type: multipart/%b; boundary="%b"\r\n\r\n' % (
        kind.encode(),
        boundary,
    )
    body = b"".join(b"--" + boundary + b"\r\n" + one + b"\r\n" for one in parts)
    return head + body + b"--" + boundary + b"--\r\n"


def part(
    type: str,
    data: bytes = b"text",
    *,
    disposition: str = "",
    headers: str = "",
    encoding: str = "base64",
) -> bytes:
    """Return a part with the values of its headers, and with its data in base64."""
    if encoding == "base64":
        data = base64.encodebytes(data).replace(b"\n", b"\r\n")
    lines = [
        f"{name}: {value}"
        for name, value in (
            ("Content-Type", type),
            ("Content-Disposition", disposition),
            ("Content-Transfer-Encoding", encoding),
        )
        if value
    ]
    lines += headers.splitlines()
    return "\r\n".join(lines).encode("utf-8") + b"\r\n\r\n" + data


def file(name: str = "a.pdf", data: bytes = b"%PDF-1.7 the file") -> bytes:
    """Return a part with a file that is attached."""
    return part(
        f'application/pdf; name="{name}"',
        data,
        disposition=f'attachment; filename="{name}"',
    )


TEXT = part("text/plain; charset=utf-8", b"Hello", encoding="7bit")


@dataclass
class Stored:
    """A message in a folder of the server."""

    uid: int
    data: bytes
    flags: str = "\\Seen"
    received: str = " 5-Jan-2026 10:00:05 +0900"


@dataclass
class FakeFolder:
    name: str
    marks: str = "\\HasNoChildren"
    messages: list[Stored] = field(default_factory=list)
    validity: int = 7

    def add(self, *messages: bytes, **fields: str) -> None:
        """Add messages, with the next numbers."""
        for data in messages:
            last = self.messages[-1].uid if self.messages else 0
            self.messages.append(Stored(last + 1, data, **fields))


class FakeServer:
    """A mailbox, and what was asked of it."""

    def __init__(self, *folders: FakeFolder, welcome: str = "OK ready") -> None:
        self.folders = list(folders) or [FakeFolder("Sent", "\\Sent")]
        self.welcome = welcome
        self.abilities = "IMAP4rev1"
        self.commands: list[str] = []
        self.logins = self.logouts = 0
        self.connected: set[imaplib.IMAP4] = set()
        self.timeout: float | None = 60
        self.shows_marks = True
        """Whether a plain LIST has the marks, which RFC 6154 does not ask for."""
        self.items_after = False
        """Whether the items of a FETCH come after the text."""
        self.fails_at: str | None = None
        """The start of a command that gets no answer."""
        self.loses: set[int] = set()
        """The messages that are gone when they are fetched whole."""
        self.loses_early: set[int] = set()
        """The messages that are gone before their headers are fetched."""
        self.gone: bytes | None = None
        """What stands for the text of a message that is gone. If it is None, there is
        no answer about the message."""

    @property
    def sent(self) -> FakeFolder:
        return self.folders[0]

    def connect(self) -> imaplib.IMAP4:
        self.logins += 1
        connection = _Connection(self)
        connection.login("tanaka", "password")
        self.connected.add(connection)
        return connection

    def fetched(self) -> list[str]:
        """Return the numbers of the messages that were fetched whole."""
        return [
            found[1]
            for one in self.commands
            if (found := re.fullmatch(r"UID FETCH (\d+) \(UID BODY\.PEEK\[\]\)", one))
        ]


class _Socket:
    def __init__(self, timeout: float | None) -> None:
        self._timeout = timeout

    def gettimeout(self) -> float | None:
        return self._timeout


class _Connection(imaplib.IMAP4):
    """A connection of `imaplib` that talks to a server in memory."""

    def __init__(self, server: FakeServer) -> None:
        self.server = server
        self.folder: FakeFolder | None = None
        self.is_lost = False
        super().__init__()

    def open(self, host="", port=0, timeout=None) -> None:
        self.sock = _Socket(self.server.timeout)
        self.answers = io.BytesIO(f"* {self.server.welcome}\r\n".encode())
        self.answers.seek(0)

    # From 3.14 on, the methods of the base class read from the socket.
    def read(self, size: int) -> bytes:
        return self.answers.read(size)

    def readline(self) -> bytes:
        if self.is_lost:
            raise TimeoutError("timed out")
        line = self.answers.readline(1_000_001)
        if len(line) > 1_000_000:
            raise self.error("got more than 1000000 bytes")
        return line

    def shutdown(self) -> None:
        self.server.connected.discard(self)

    def send(self, data: bytes) -> None:
        tag, _, command = data.decode("utf-8").rstrip("\r\n").partition(" ")
        if command != "CAPABILITY" and not command.startswith("LOGIN"):
            self.server.commands.append(command)
        if self.server.fails_at and command.startswith(self.server.fails_at):
            self.is_lost = True
            return
        name = command.split(" ")[0]
        if name == "UID":
            name = command.split(" ")[1]
        lines, status = getattr(self, f"_do_{name.lower()}")(command)
        text = b"".join(b"* " + line + b"\r\n" for line in lines)
        self.answers = io.BytesIO(text + f"{tag} {status}\r\n".encode())

    def _do_capability(self, command: str) -> tuple[list[bytes], str]:
        return [f"CAPABILITY {self.server.abilities}".encode()], "OK done"

    def _do_login(self, command: str) -> tuple[list[bytes], str]:
        return [], "OK done"

    def _do_logout(self, command: str) -> tuple[list[bytes], str]:
        self.server.logouts += 1
        return [b"BYE"], "OK done"

    def _do_list(self, command: str) -> tuple[list[bytes], str]:
        asked = command.endswith("RETURN (SPECIAL-USE)")
        if asked:
            assert "LIST-EXTENDED" in self.server.abilities
        shows = asked or self.server.shows_marks
        found = []
        for one in self.server.folders:
            marks = one.marks if shows else "\\HasNoChildren"
            name = one.name.encode("utf-8")
            if name.startswith(b"{"):
                # A name that the server sends as a literal.
                name = b"{%d}\r\n%b" % (len(name) - 1, name[1:])
            else:
                name = b'"' + re.sub(rb'(["\\])', rb"\\\1", name) + b'"'
            found.append(b'LIST (%b) "/" %b' % (marks.encode(), name))
        return found, "OK done"

    def _do_examine(self, command: str) -> tuple[list[bytes], str]:
        match = re.fullmatch(r'EXAMINE "((?:[^"\\]|\\["\\])*)"', command)
        assert match, command
        name = re.sub(r"\\(.)", r"\1", match[1])
        for one in self.server.folders:
            if one.name.removeprefix("{") == name:
                self.folder = one
                count = b"%d EXISTS" % len(one.messages)
                validity = b"OK [UIDVALIDITY %d] valid" % one.validity
                return [count, validity], "OK [READ-ONLY] done"
        return [], "NO there is no such folder"

    def _do_search(self, command: str) -> tuple[list[bytes], str]:
        assert self.folder is not None
        match = re.fullmatch(
            r"UID SEARCH (\d+):(\d+) UID (\d+):\* SINCE (\d+)-(\w+)-(\d{4})", command
        )
        assert match, command
        first, last, uid = (int(match[number]) for number in (1, 2, 3))
        day = date(int(match[6]), _month(match[5]), int(match[4]))
        some = self.folder.messages[first - 1 : last]
        end = self.folder.messages[-1].uid if self.folder.messages else 0
        found = [
            one.uid
            for one in some
            if (one.uid >= uid or one.uid == end) and _day(one.received) >= day
        ]
        return [("SEARCH " + " ".join(map(str, found))).rstrip().encode()], "OK done"

    def _do_fetch(self, command: str) -> tuple[list[bytes], str]:
        assert self.folder is not None
        match = re.fullmatch(r"UID FETCH ([\d,]+) \((.*)\)", command)
        assert match, command
        wanted = set(map(int, match[1].split(",")))
        is_whole = "BODY.PEEK[]" in match[2]
        # Without PEEK, the server marks the message as read.
        assert is_whole or "BODY.PEEK[HEADER]" in match[2], command
        lost = self.server.loses_early | (self.server.loses if is_whole else set())
        found = [b"1 FETCH (FLAGS (\\Seen))"]
        # Not in the order of the numbers, which RFC 3501 does not promise.
        for number, one in reversed(list(enumerate(self.folder.messages, 1))):
            is_gone = one.uid in lost
            if one.uid not in wanted or (is_gone and self.server.gone is None):
                continue
            header = one.data.partition(b"\r\n\r\n")[0] + b"\r\n\r\n"
            data, section = (one.data, b"") if is_whole else (header, b"HEADER")
            received, size = one.received, len(one.data)
            text = b"BODY[%b] {%d}\r\n%b" % (section, len(data), data)
            if is_gone:
                # As Dovecot answers.
                received, size = "01-Jan-1970 00:00:00 +0000", 0
                text = b"BODY[%b] %b" % (section, self.server.gone)
            items = f"UID {one.uid}"
            if not is_whole:
                items += (
                    f' FLAGS ({one.flags}) INTERNALDATE "{received}" RFC822.SIZE {size}'
                )
            both = (text, items.encode())
            first, second = both if self.server.items_after else reversed(both)
            found.append(b"%d FETCH (%b %b)" % (number, first, second))
            # Another program changed the flags meanwhile.
            found.append(b"%d FETCH (UID %d FLAGS (\\Seen))" % (number, one.uid))
        return found, "OK done"


def _month(name: str) -> int:
    return "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split().index(name) + 1


def _day(received: str) -> date:
    day, month, year = received.split()[0].split("-")
    return date(int(year), _month(month), int(day))
