"""Reads the folders of a mailbox through a connection of `imaplib`.

It changes nothing on the server: it opens each folder with EXAMINE, and reads with
BODY.PEEK, which does not mark a message as read.
"""

import base64
import imaplib
import re
from collections.abc import Iterable, Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import date

from mekoria.sdk.mail.headers import MONTHS, read_date

_SEARCHED = 50_000
"""How many messages one search is about. `imaplib` breaks the connection at a line of
over 1,000,000 bytes, and the answer to a search is one line with all the numbers."""
_FETCHED = 100
"""How many headers one FETCH asks for."""

_REFUSED = frozenset(
    {"\\all", "\\archive", "\\drafts", "\\flagged", "\\junk", "\\trash"}
)
_LISTED = re.compile(
    rb'\(([^)]*)\) (?:NIL|"(?:[^"\\]|\\.)*") ("(?:[^"\\]|\\.)*"|[^ ]*)', re.IGNORECASE
)
_SHIFTED = re.compile(r"&([^-]*)-")
_STARTS = re.compile(rb"\d+ \(")
_UID = re.compile(rb"\bUID (\d+)", re.IGNORECASE)
_SIZE = re.compile(rb"\bRFC822\.SIZE (\d+)", re.IGNORECASE)
_FLAGS = re.compile(rb"\bFLAGS \(([^)]*)\)", re.IGNORECASE)
_RECEIVED = re.compile(rb'\bINTERNALDATE "([^"]*)"', re.IGNORECASE)


@dataclass(frozen=True)
class Folder:
    """A folder of the mailbox."""

    name: str
    raw: bytes
    """The name as the server writes it."""
    marks: frozenset[str]
    """What the server says of the folder, such as `\\sent`, in lower case."""


@dataclass(frozen=True)
class Header:
    """What the server says of a message without its body."""

    uid: int
    is_draft: bool
    received: str | None
    """The timestamp of the time when the server got the message."""
    size: int
    data: bytes


class Mailbox:
    """The mailbox that a connection is logged in to."""

    def __init__(self, connection: imaplib.IMAP4) -> None:
        """Raises ValueError for a connection that this cannot use, and closes it."""
        self._connection = connection
        self._count = 0
        """The number of messages in the folder that is open."""
        problem = _problem(connection)
        if problem is not None:
            self.close(is_well=False)
            raise ValueError(problem)

    def close(self, *, is_well: bool) -> None:
        """End the connection. If it is not well, do not wait for an answer."""
        if is_well:
            with suppress(OSError, imaplib.IMAP4.error):
                self._connection.logout()
        with suppress(OSError):
            self._connection.shutdown()

    def folders(self, names: Sequence[str] | None) -> list[Folder]:
        """Return the folders with some names, or the one that is marked `\\Sent`.

        Raises ValueError if one of them does not exist or is marked as something else,
        or if there is not exactly one marked folder.
        """
        found = self._folders()
        there_are = "the mailbox has " + ", ".join(repr(one.name) for one in found)
        if names is None:
            sent = [one for one in found if "\\sent" in one.marks]
            if len(sent) != 1:
                message = f"the server marks {len(sent)} folders as \\Sent, not one"
                raise ValueError(f"{message}: name the folders to read; {there_are}")
            return sent
        by_name = {one.name: one for one in found}
        for name in names:
            if name not in by_name:
                raise ValueError(f"there is no folder {name!r}: {there_are}")
            if marks := by_name[name].marks & _REFUSED:
                text = " ".join(sorted(marks))
                message = f"the server marks the folder {name!r} as {text}"
                raise ValueError(f"{message}, so it has more than sent mail")
        return [by_name[name] for name in names]

    def _folders(self) -> list[Folder]:
        """Return the folders that can be opened, by their names."""
        # The server can do more after the login than it said before.
        abilities = _lines(self._connection.capability(), "CAPABILITY")
        words = b" ".join(abilities).upper().split()
        asked = []
        if b"SPECIAL-USE" in words and b"LIST-EXTENDED" in words:
            # RFC 6154 lets a server leave the marks out if it is not asked for them.
            asked = ["RETURN", "(SPECIAL-USE)"]
        # Not the method `list`, which from Python 3.15 on takes nothing after the name.
        _lines(self._connection.xatom("LIST", '""', '"*"', *asked), "LIST")
        _, pieces = self._connection.response("LIST")
        found = []
        for piece in filter(None, pieces):
            line, literal = piece if isinstance(piece, tuple) else (piece, None)
            match = _LISTED.match(line)
            if match is None:
                continue
            raw = match[2] if literal is None else literal
            if literal is None and raw.startswith(b'"'):
                raw = _unquoted(raw[1:-1])
            flags = match[1].decode("ascii", "replace").lower().split()
            if not {"\\noselect", "\\nonexistent"} & set(flags):
                found.append(Folder(_folder_name(raw), raw, frozenset(flags)))
        return sorted(found, key=lambda one: one.name)

    def open(self, folder: Folder) -> int:
        """Open a folder to read it, and return its UIDVALIDITY. If this number
        changes, the numbers of the messages start again."""
        name = folder.raw.replace(b"\\", b"\\\\").replace(b'"', b'\\"')
        if re.search(rb"[\r\n\0]", name):
            raise ValueError(f"the name of the folder {folder.name!r} has a line end")
        answer = self._connection.select(
            b'"%b"' % name,  # ty: ignore[invalid-argument-type]
            readonly=True,
        )
        [count, *_] = _lines(answer, f"EXAMINE {folder.name!r}")
        self._count = int(count)
        _, [validity, *_] = self._connection.response("UIDVALIDITY")
        if validity is None:
            message = f"the server gave no UIDVALIDITY for the folder {folder.name!r}"
            raise imaplib.IMAP4.error(message)
        return int(validity)

    def search(self, *, after: int, since: date) -> list[int]:
        """Return the numbers (UIDs) of the messages over a number that the server got
        on a day or later, in their order."""
        day = f"{since.day}-{MONTHS[since.month - 1]}-{since.year:04d}"
        found: set[int] = set()
        # From the last message to the first. If another program deletes a message
        # meanwhile, those after it move down, into a part that is not searched yet.
        for last in range(self._count, 0, -_SEARCHED):
            first = max(1, last - _SEARCHED + 1)
            answer = self._connection.uid(
                "SEARCH", f"{first}:{last}", f"UID {after + 1}:*", f"SINCE {day}"
            )
            for line in _lines(answer, "SEARCH"):
                found.update(map(int, line.split()))
        # `n:*` has the last message also if its number is under n.
        return sorted(uid for uid in found if uid > after)

    def headers(self, uids: Sequence[int]) -> Iterator[Header]:
        """Yield the headers of some messages, in the order of uids. A message that is
        gone has an empty one."""
        items = "(UID FLAGS INTERNALDATE RFC822.SIZE BODY.PEEK[HEADER])"
        for start in range(0, len(uids), _FETCHED):
            some = uids[start : start + _FETCHED]
            answers = self._fetch(some, items)
            for uid in some:
                line, data = answers.get(uid, (b"", b""))
                size, flags = _SIZE.search(line), _FLAGS.search(line)
                # 24-Dec-2026 10:00:00 +0900
                received = _RECEIVED.search(line)
                day = received[1].replace(b"-", b" ", 2) if received else b""
                yield Header(
                    uid=uid,
                    is_draft=bool(flags and b"\\draft" in flags[1].lower().split()),
                    received=read_date(day),
                    size=int(size[1]) if size else 0,
                    data=data,
                )

    def message(self, uid: int) -> bytes | None:
        """Return a whole message, or None if it is gone."""
        found = self._fetch([uid], "(UID BODY.PEEK[])").get(uid)
        return None if found is None else found[1]

    def _fetch(self, uids: Iterable[int], items: str) -> dict[int, tuple[bytes, bytes]]:
        """Return the answer about each message: its items, and the text in it.

        The server can answer in any order. It can also send the flags of other
        messages in between, which have no text.

        A message that is gone is not in what this returns. RFC 2180 lets a server say
        nothing about it, or give empty data: Dovecot gives NIL for the text, and the
        date 1 January 1970. Every other text has a line end, so it is not empty, and
        it comes as a literal.
        """
        numbers = ",".join(map(str, uids))
        found = {}
        for line, text in _answers(
            _data(self._connection.uid("FETCH", numbers, items), f"FETCH {numbers}")
        ):
            uid = _UID.search(line)
            if uid is not None and text:
                found[int(uid[1])] = line, text
        return found


_Piece = bytes | tuple[bytes, bytes]


def _problem(connection: imaplib.IMAP4) -> str | None:
    """Say why a connection cannot be used, or return None."""
    sock = connection.socket()
    if sock is None or sock.gettimeout() is None:
        return "the connection has no timeout: give imaplib one, such as timeout=60"
    if b"microsoft exchange" in connection.welcome.lower():
        # [MS-OXCMAIL], product behavior of section 2.1.3.1.1.2.
        message = (
            "the server is Microsoft Exchange, which can leave the Bcc recipients out"
        )
        return f"{message} of what it gives over IMAP"
    if connection.utf8_enabled:
        return "the connection has UTF8=ACCEPT on, which changes the names of folders"
    return None


def _data(answer: tuple[str, list], command: str) -> list[_Piece]:
    """Return what the server answered, or raise an error if it refused the command."""
    status, data = answer
    if status != "OK":
        text = b" ".join(one for one in data if isinstance(one, bytes))
        message = f"the server answered {status} to {command}"
        raise imaplib.IMAP4.error(f"{message}: {text.decode('utf-8', 'replace')}")
    return [one for one in data if one is not None]


def _lines(answer: tuple[str, list], command: str) -> list[bytes]:
    """Return an answer that has no texts in it, as `_data` does."""
    return [one for one in _data(answer, command) if isinstance(one, bytes)]


def _answers(pieces: Iterable[_Piece]) -> Iterator[tuple[bytes, bytes | None]]:
    """Yield each answer to a FETCH as one line, and the text that came in it.

    `imaplib` gives a text with the line before it as a tuple, and the line after it by
    itself. A server can put items on both sides of the text.
    """
    line, text = b"", None
    for piece in pieces:
        part, literal = piece if isinstance(piece, tuple) else (piece, None)
        if _STARTS.match(part):
            if line:
                yield line, text
            line, text = part, None
        else:
            line += b" " + part
        if literal is not None:
            text = literal
    if line:
        yield line, text


def _unquoted(data: bytes) -> bytes:
    return re.sub(rb"\\(.)", rb"\1", data)


def _folder_name(raw: bytes) -> str:
    """Return the name of a folder, which IMAP writes in a UTF-7 of its own. A name that
    does not follow it is read as UTF-8, with `\\xff` for a byte that is wrong."""
    try:
        return _SHIFTED.sub(_shifted, raw.decode("ascii"))
    except ValueError:
        return raw.decode("utf-8", "backslashreplace")


def _shifted(match: re.Match[str]) -> str:
    text = match[1].replace(",", "/")
    if not text:
        return "&"
    data = base64.b64decode(text + "=" * (-len(text) % 4), validate=True)
    return data.decode("utf-16-be")
