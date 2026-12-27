"""A connector for sent mail: which files went to whom outside the company.

    from mekoria.sdk.mail import MailConnector

    def log_in():
        connection = imaplib.IMAP4_SSL("imap.example.co.jp", timeout=60)
        connection.login("tanaka@example.co.jp", password)
        return connection

    connector = MailConnector(
        "tanaka@example.co.jp",
        connect=log_in,
        inside=["example.co.jp"],
        since=date(2026, 1, 1),
    )
    print(connector.survey())
    result = connector.run("path/to/exports")

It reads one IMAP mailbox: the folder that the server marks as the one for sent mail, or
those that you name. Each file in a message to someone outside the company is a
Document with one Version, and a `sent_external` Event that names the recipients
outside. It records no message without a file, no subject, no text and no recipient
inside the company.

A record is never deleted. So call `survey` before the first run, and look at what it
returns: a domain of the company that is missing in `inside` makes a colleague look like
someone outside, and a file that goes with every message is an Event each time.

**Microsoft Exchange is refused**, also as a part of Microsoft 365. Exchange 2003 to
2019 leaves the recipients in Bcc out of what it gives over IMAP, and Microsoft does not
say whether Microsoft 365 does so too. The connector knows Exchange by its greeting. An
administrator can change that text: then do not use this connector.

A copy in the folder does not prove that the message left: a gateway can hold it, or it
can come back. To take such an Event back, write a `relabeled` Event with `withdrawn`,
or use `take_back` of `mekoria_core` if the records are in its store.

A copy can also have lost its Bcc header, and nothing tells of it. If it names someone
outside in To or Cc, the Event lacks the recipients in Bcc. If it names only colleagues
there, the message is neither recorded nor listed. The README of the package says how to
check a mailbox for this.
"""

import imaplib
import io
import json
from collections import Counter
from collections.abc import Callable, Collection, Generator, Iterable
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from functools import partial
from typing import Any

from mekoria import __version__
from mekoria.models import AccessEntry, Fingerprint, Identifier
from mekoria.sdk.connector import Connector
from mekoria.sdk.found import FoundEvent, FoundPerson, FoundVersion
from mekoria.sdk.mail.headers import Address, Unreadable, read_addresses
from mekoria.sdk.mail.message import (
    RULES,
    MessageReader,
    Reading,
    ascii_lower,
    domain_of,
    is_inside,
)
from mekoria.sdk.mail.server import Folder, Header, Mailbox
from mekoria.values import encode_text, sha512

__all__ = ["Count", "LeftOut", "MailConnector", "Survey"]

_OFTEN = 20
"""In how many messages a file is, before `survey` lists it."""
_OTHERS = "it has a recipient that the copy which was read before does not have"


@dataclass(frozen=True)
class LeftOut:
    """A message that can have taken a file outside, and is not recorded in full."""

    folder: str
    uid: int
    """The number of the message in the folder."""
    message_id: str | None
    occurred_at: str | None
    reason: str


@dataclass(frozen=True)
class Count:
    """In how many messages something is."""

    value: str
    messages: int
    example: str
    """An address of a domain, the name of a file, or the Message-ID of a message."""


@dataclass(frozen=True)
class Survey:
    """What a mailbox has, for a look before the first run."""

    messages: int
    """How many messages a run would record."""
    outside: tuple[Count, ...]
    """Each domain that counts as outside, with one address. If one is of the company,
    add it to `inside`."""
    senders: tuple[Count, ...]
    """Each address that is in From and is not the owner's. If one is, add it to
    `senders`."""
    files: tuple[Count, ...]
    """The digest of each file that is in 20 messages or more, with its name. Add those
    that say nothing, such as standard terms, to `leave_out`."""
    images: int
    """How many images the text of the messages shows, also in those without a file.
    They are not recorded, and not in `left_out`. A mail program or a server can make
    one of a photo that was sent as a file."""
    left_out: tuple[LeftOut, ...]
    """What a run would list in `left_out`."""


@dataclass(frozen=True)
class _Wanted:
    """A message to fetch."""

    folder: Folder
    validity: int
    header: Header


class MailConnector(Connector):
    """Reads the sent mail of one mailbox. The module says what it records."""

    kind = "imap"
    name = "mekoria-imap"
    version = __version__

    def __init__(
        self,
        account: str,
        *,
        connect: Callable[[], imaplib.IMAP4],
        inside: Collection[str],
        since: date,
        folders: Collection[str] | None = None,
        owner_name: str | None = None,
        senders: Collection[str] = (),
        leave_out: Collection[str] = (),
        max_bytes: int = 2**28,
    ) -> None:
        """account is the address of the mailbox, in small letters. Every file counts as
        sent by its owner, whose access list it gets. The identifiers are made from it.

        connect returns a connection that is logged in and has a timeout. The connector
        logs out. inside are the domains of the company; those below one are inside too.
        since is the day of the first message to read.

        folders are the names of the folders with sent mail, if the server marks none.
        owner_name is the name of the owner. senders are more addresses that the owner
        sends from. leave_out are the digests of files that are never recorded, as
        `sha512:` and 128 hexadecimal digits.

        max_bytes is how much a run fetches, about. It fetches one message at least, and
        keeps the largest one in memory.

        Raises TypeError or ValueError for a setting that cannot be right.
        """
        super().__init__(account)
        for name, given in (
            ("inside", inside),
            ("folders", folders),
            ("senders", senders),
            ("leave_out", leave_out),
        ):
            if isinstance(given, str):
                raise TypeError(f"{name} is a string, not a collection of them")
        if isinstance(since, datetime) or not isinstance(since, date):
            raise TypeError("since is not a date")
        if since.year < 1970:
            raise ValueError("since is before 1970")
        if max_bytes < 1:
            raise ValueError("max_bytes is less than 1")
        if folders is not None and not folders:
            raise ValueError("folders is empty")
        domains = frozenset(map(ascii_lower, inside))
        if not domains:
            raise ValueError("inside is empty")
        for domain in domains:
            parts = domain.split(".")
            if len(parts) < 2 or not all(parts) or set(domain) & set("@ \t\r\n"):
                raise ValueError(f"{domain!r} is not the name of a domain")
        if account != ascii_lower(account):
            raise ValueError(f"the account {account!r} has capital letters")
        for address in (account, *senders):
            _check_address(address, domains)
        for digest in leave_out:
            # It raises a ValueError if this is not a digest as a record has it.
            Fingerprint(digest=digest)

        self._connect = connect
        self._folders = None if folders is None else tuple(dict.fromkeys(folders))
        self._max_bytes = max_bytes
        self._reader = MessageReader(
            owners=frozenset(map(ascii_lower, (account, *senders))),
            inside=domains,
            leave_out=frozenset(leave_out),
            since=since,
        )
        name = encode_text((owner_name or "").encode("utf-8")) or account
        self._owner = _person(Address(name, account))
        self.left_out: list[LeftOut] = []
        """What the last run did not record, or not in full. It is complete once the
        versions that `sync` gave have been read. The next run does not read these
        messages again."""
        self.has_more = False
        """Whether `max_bytes` ended the last `sync` before the last message. Then run
        the connector again."""

    def _settings(self) -> str:
        """Return a digest of all that decides which messages are recorded."""
        reader = self._reader
        settings = [
            RULES,
            reader.since.isoformat(),
            *map(sorted, (reader.owners, reader.inside, reader.leave_out)),
        ]
        return sha512(json.dumps(settings).encode("utf-8"))

    def sync(self, cursor: Any) -> tuple[Iterable[FoundVersion], dict[str, Any]]:
        """Return the files that were sent since the cursor, and a new cursor.

        The cursor has the last message that was read in each folder, and a digest of
        the settings: with others, everything is read again. This reads the headers of
        the messages. Each whole message is fetched when the versions are read.

        Raises ValueError if the server is Microsoft Exchange, if the connection has no
        timeout, or if the folders cannot be told; and what `imaplib` raises, also while
        the versions are read. The next run then gets the same cursor again. So if the
        server refuses to give one message each time, no run gets past it.
        """
        self.left_out = []
        self.has_more = False
        settings = self._settings()
        is_same = isinstance(cursor, dict) and cursor.get("settings") == settings
        seen = dict(cursor["folders"]) if is_same else {}
        mailbox = Mailbox(self._connect())
        try:
            wanted = self._choose(mailbox, seen, self._max_bytes)
        except BaseException:
            mailbox.close(is_well=False)
            raise
        found = self._found(mailbox, wanted, self.left_out)
        return found, {"settings": settings, "folders": seen}

    def survey(self) -> Survey:
        """Read all messages from `since`, and return what is in them. Nothing is
        written.

        This fetches as much as all the first runs together, whatever `max_bytes` is.
        """
        left_out: list[LeftOut] = []
        messages = images = 0
        outside, senders, files = _Counts(), _Counts(), _Counts()
        mailbox = Mailbox(self._connect())
        try:
            wanted = self._choose(mailbox, {}, None)
        except BaseException:
            mailbox.close(is_well=False)
            raise
        with closing(self._read(mailbox, wanted, left_out)) as readings:
            for _, reading in readings:
                messages += bool(reading.is_sent and reading.files)
                images += reading.images
                outside.add(
                    (domain_of(one.address), one.address) for one in reading.outside
                )
                senders.add(
                    (one.address, reading.message_id or "")
                    for one in reading.senders
                    if ascii_lower(one.address) not in self._reader.owners
                )
                files.add((one.digest, one.filename or "") for one in reading.files)
        return Survey(
            messages=messages,
            outside=outside.result(),
            senders=senders.result(),
            files=files.result(least=_OFTEN),
            images=images,
            left_out=tuple(left_out),
        )

    def _choose(
        self, mailbox: Mailbox, seen: dict[str, Any], max_bytes: int | None
    ) -> list[_Wanted]:
        """Return the messages to fetch, by their headers, and note in seen the last
        message of each folder that is dealt with."""
        wanted = []
        spent = 0
        # The server compares its own day, without the zone.
        since = self._reader.since - timedelta(days=1)
        for folder in mailbox.folders(self._folders):
            validity = mailbox.open(folder)
            before = seen.get(folder.name)
            last = before[1] if before and before[0] == validity else 0
            seen[folder.name] = [validity, last]
            for header in mailbox.headers(mailbox.search(after=last, since=since)):
                is_wanted = self._reader.wants(header.data, header.received)
                cost = len(header.data) + (header.size if is_wanted else 0)
                if max_bytes is not None and spent and spent + cost > max_bytes:
                    self.has_more = True
                    return wanted
                spent += cost
                if is_wanted:
                    # Those of a whole mailbox would take much memory.
                    header = replace(header, data=b"")
                    wanted.append(_Wanted(folder, validity, header))
                seen[folder.name] = [validity, header.uid]
        return wanted

    def _read(
        self, mailbox: Mailbox, wanted: Iterable[_Wanted], left_out: list[LeftOut]
    ) -> Generator[tuple[Folder, Reading]]:
        """Fetch and read each message, and close the mailbox at the end."""
        is_well = False
        given: _Given = {}
        try:
            opened = None
            for one in wanted:
                if one.folder != opened:
                    opened = one.folder
                    if mailbox.open(opened) != one.validity:
                        message = f"the folder {opened.name!r} was made again"
                        raise imaplib.IMAP4.error(message)
                header = one.header
                data = mailbox.message(header.uid)
                if data is None:
                    gone = "it was gone when it was fetched"
                    reading = Reading(occurred_at=header.received, reasons=(gone,))
                else:
                    reading = self._reader.read(
                        data, is_draft=header.is_draft, received=header.received
                    )
                if reading is None:
                    continue
                reading = _without_copies(reading, given)
                if reading.reasons:
                    left_out.append(
                        LeftOut(
                            folder=opened.name,
                            uid=header.uid,
                            message_id=reading.message_id,
                            occurred_at=reading.occurred_at,
                            reason="; ".join(reading.reasons),
                        )
                    )
                yield opened, reading
            is_well = True
        finally:
            mailbox.close(is_well=is_well)

    def _found(
        self, mailbox: Mailbox, wanted: Iterable[_Wanted], left_out: list[LeftOut]
    ) -> Generator[FoundVersion]:
        """Yield each file of the messages that were sent outside."""
        for folder, reading in self._read(mailbox, wanted, left_out):
            if not reading.is_sent:
                continue
            assert reading.occurred_at is not None
            sent = FoundEvent(
                action="sent_external",
                key="sent",
                actor=self._owner,
                occurred_at=reading.occurred_at,
                recipients=tuple(map(_person, reading.outside)),
            )
            location = encode_text(folder.name.encode("utf-8"))
            for file in reading.files:
                yield FoundVersion(
                    document=f"{reading.message_id}/attachment/{file.digest}",
                    version=file.digest,
                    location=location,
                    filename=file.filename,
                    occurred_at=reading.occurred_at,
                    # Not the bytes: a run would keep those of every message in memory.
                    content=partial(io.BytesIO, file.data),
                    access=(
                        AccessEntry(principal_kind="user", principal=self.account),
                    ),
                    events=(sent,),
                )


_Given = dict[tuple[str | None, str], frozenset[str]]
"""The addresses that each file went to, by the Message-ID and the digest."""


def _without_copies(reading: Reading, given: _Given) -> Reading:
    """Return a message without the files that are in given, and add its others to it.

    A server and a mail program can both put a copy of a message into the folder, and
    only one of the two can have the recipients in Bcc. The first copy gives the Event.
    If a later one has another recipient, that is a reason to list it.
    """
    if not reading.is_sent:
        return reading
    addresses = frozenset(one.address for one in reading.outside)
    files = []
    has_others = False
    for file in reading.files:
        key = (reading.message_id, file.digest)
        if key not in given:
            given[key] = addresses
            files.append(file)
        elif not addresses <= given[key]:
            has_others = True
    reasons = (*reading.reasons, _OTHERS) if has_others else reading.reasons
    return replace(reading, files=tuple(files), reasons=reasons)


class _Counts:
    """Counts in how many messages each value is."""

    def __init__(self) -> None:
        self._counts: Counter[str] = Counter()
        self._examples: dict[str, str] = {}

    def add(self, pairs: Iterable[tuple[str, str]]) -> None:
        """Count the values of one message, each once, with an example of each."""
        examples = dict(pairs)
        self._counts.update(examples.keys())
        for value, example in examples.items():
            self._examples.setdefault(value, example)

    def result(self, least: int = 1) -> tuple[Count, ...]:
        """Return the values that are in some number of messages, the most first."""
        pairs = sorted(self._counts.items(), key=lambda pair: (-pair[1], pair[0]))
        return tuple(
            Count(value, messages, self._examples[value])
            for value, messages in pairs
            if messages >= least
        )


def _person(one: Address) -> FoundPerson:
    return FoundPerson(
        name=one.name or one.address,
        identifiers=(Identifier(scheme="email", value=one.address),),
    )


def _check_address(address: str, domains: Iterable[str]) -> None:
    """Raise ValueError if an address of the owner is not one, or is outside."""
    try:
        # An address that reads differently would not be found in a message.
        is_address = read_addresses(address.encode("utf-8")) == (
            Address(None, address),
        )
    except Unreadable:
        is_address = False
    if not is_address:
        raise ValueError(f"{address!r} is not one address")
    if not is_inside(address, domains):
        raise ValueError(f"the domain of {address!r} is not in inside")
