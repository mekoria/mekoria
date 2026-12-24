"""Which files a message took to people outside the company.

This reads one message from its bytes, and knows nothing of the server. The rules here
decide what a cell says for ever, and decision record 0008 has the reasons. If you
change what counts as a file or as sent, raise `RULES`: then the next run reads the old
messages again. Do not change the text of an id: that writes every record again.
"""

import io
import quopri
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date
from email import message_from_bytes
from email.errors import (
    FirstHeaderLineIsContinuationDefect,
    MissingHeaderBodySeparatorDefect,
)
from email.message import Message
from email.parser import BytesHeaderParser
from email.policy import compat32

from mekoria.sdk.mail.headers import (
    Address,
    Unreadable,
    base64_bytes,
    read_addresses,
    read_date,
    read_filename,
    read_message_id,
    read_parameters,
    read_recipients,
    read_token,
    read_type,
    unfold,
)
from mekoria.values import Limits, sha512

RULES = 1
"""The number of these rules."""

_MOST_PARTS = 100_000
"""The most lines of a message that start with `--`, as each part does. The package
`email` takes about 400 bytes of memory for a part, also for one of 5 bytes."""
_LONGEST_HEADER = 2**22
"""The most bytes of a header. So no text in a record comes near the limit of a line."""
_MOST_RECIPIENTS = Limits.model_items // 2
"""The most recipients of a message. An Event with twice as many cannot be read."""
_LONE_CR = re.compile(rb"\r(?!\n)")

_RECIPIENTS = ("to", "cc", "bcc")
_NO_FILE = frozenset(
    {
        "application/pkcs7-signature",
        "application/x-pkcs7-signature",
        "application/pgp-signature",
        "application/pgp-keys",
        # An invitation has the subject, the text and every attendee.
        "text/calendar",
        "application/ics",
        # It describes another part, which has the file.
        "application/applefile",
        # The header of a message that a report is about, with its subject.
        "text/rfc822-headers",
    }
)
_ENCRYPTED = frozenset(
    {
        "application/pkcs7-mime",
        "application/x-pkcs7-mime",
        "application/pgp-encrypted",
    }
)
_TNEF = frozenset({"application/ms-tnef", "application/vnd.ms-tnef"})
_MESSAGES = frozenset({"message/rfc822", "message/global"})
"""The types of a whole message inside this one, such as one that was forwarded."""
_REPORTS = frozenset(
    {
        "message/delivery-status",
        "message/disposition-notification",
        "message/feedback-report",
        "message/global-delivery-status",
        "message/global-disposition-notification",
        "message/global-headers",
    }
)
"""The types of a report about another message, which has no file."""


@dataclass(frozen=True)
class File:
    """A file in a message."""

    digest: str
    filename: str | None
    data: bytes = field(repr=False)


@dataclass(frozen=True)
class Reading:
    """What a message says, if it can have taken a file outside."""

    message_id: str | None = None
    occurred_at: str | None = None
    senders: tuple[Address, ...] = ()
    """The addresses in From, if they can be read."""
    outside: tuple[Address, ...] = ()
    """The recipients outside the company."""
    files: tuple[File, ...] = ()
    """The files, without those that the caller leaves out."""
    images: int = 0
    """How many images the text shows, which do not count as files."""
    is_sent: bool = False
    """Whether the files count as sent by the owner to the people outside."""
    reasons: tuple[str, ...] = ()
    """Why the message, or a part of it, is left out."""


def ascii_lower(text: str) -> str:
    """Return a text with the letters A to Z in lower case, and no other change."""
    return text.encode("utf-8").lower().decode("utf-8")


def domain_of(address: str) -> str:
    """Return the domain of an address, with no capital letters."""
    return ascii_lower(address.rpartition("@")[2])


def is_inside(address: str, domains: Iterable[str]) -> bool:
    """Tell whether an address is in one of some domains, or in a domain below it.
    The domains have no capital letters."""
    domain = domain_of(address)
    return any(domain == one or domain.endswith(f".{one}") for one in domains)


@dataclass(frozen=True)
class MessageReader:
    """Reads the messages of one mailbox by the settings of the connector."""

    owners: frozenset[str]
    """The addresses of the owner, with no capital letters."""
    inside: frozenset[str]
    """The domains of the company, with no capital letters."""
    leave_out: frozenset[str]
    """The digests of the files that are never recorded."""
    since: date

    def wants(self, header: bytes, received: str | None) -> bool:
        """Tell whether the whole message is needed, by its header alone.

        received is the time when the server got it. A message whose recipients cannot
        be read is wanted, since it can have a file to list.
        """
        try:
            message = BytesHeaderParser(policy=compat32).parsebytes(header)
            _mark_damage(message, header)
            if self._is_before(_date(message) or received):
                return False
            recipients = _recipients(message)
        except MemoryError:
            raise
        except Exception:
            return True
        return self._can_be_outside(recipients)

    def read(
        self, raw: bytes, *, is_draft: bool, received: str | None
    ) -> Reading | None:
        """Return what a message says, or None if there is nothing to record or to list:
        if it has no file, or took it only to people inside the company. Of a message
        that only shows images, it says no more than their number."""
        try:
            return self._read(_parse(raw), is_draft, received)
        except MemoryError:
            raise
        except Exception as error:
            # Also a RecursionError of the package `email`. If this raised, no later
            # run could get past the message.
            reason = f"it cannot be read: {type(error).__name__}: {error}"
            return Reading(occurred_at=received, reasons=(reason,))

    def _is_before(self, occurred_at: str | None) -> bool:
        """Tell whether a day is before `since`, in the zone of its own time."""
        return occurred_at is not None and occurred_at[:10] < self.since.isoformat()

    def _can_be_outside(self, recipients: Iterable[Address]) -> bool:
        """Tell whether a message with these recipients can have gone outside: if one is
        outside, or if there is none but the owner. The copy of a mail to Bcc recipients
        alone can lack them."""
        others = [one for one in recipients if not self._is_owner(one)]
        return not others or not all(
            is_inside(one.address, self.inside) for one in others
        )

    def _is_owner(self, one: Address) -> bool:
        return ascii_lower(one.address) in self.owners

    def _read(
        self, message: Message, is_draft: bool, received: str | None
    ) -> Reading | None:
        occurred_at = _date(message) or received
        if self._is_before(occurred_at):
            return None
        reasons = []
        recipients: tuple[Address, ...] | None = None
        senders: tuple[Address, ...] = ()
        try:
            recipients = _recipients(message)
        except Unreadable as error:
            reasons.append(f"its recipients cannot be read: {error}")
        if recipients is not None and not self._can_be_outside(recipients):
            return None

        parts = _Parts.of(message)
        files: dict[str, File] = {}
        for one in parts.files:
            if one.digest not in self.leave_out:
                files.setdefault(one.digest, one)
        if not files and not parts.reasons:
            return Reading(images=parts.images) if parts.images else None
        outside = tuple(
            one for one in recipients or () if not is_inside(one.address, self.inside)
        )
        if recipients is not None and not outside:
            reasons.append("it names no recipient but the owner")
        if any(
            ascii_lower(one.address).startswith("imcea") for one in recipients or ()
        ):
            reasons.append(
                "an address starts with IMCEA, as Exchange writes a colleague"
            )
        try:
            senders = _senders(message)
            if len(senders) != 1 or not self._is_owner(senders[0]):
                reasons.append("its From is not the owner")
        except Unreadable as error:
            reasons.append(f"its From cannot be read: {error}")
        if _is_resent(message):
            reasons.append("it was redirected, so its From did not send it")
        if is_draft:
            reasons.append("it is a draft")
        if occurred_at is None:
            reasons.append("it has no date that can be read")
        try:
            message_id = read_message_id(_first(message, "message-id"))
        except Unreadable:
            message_id = None
        if message_id is None:
            reasons.append("it has no Message-ID that can be read")
        return Reading(
            message_id=message_id,
            occurred_at=occurred_at,
            senders=senders,
            outside=outside,
            files=tuple(files.values()),
            images=parts.images,
            is_sent=not reasons,
            reasons=(*reasons, *parts.reasons),
        )


def _parse(raw: bytes) -> Message:
    """Return a message as the package `email` splits it into parts and headers."""
    if raw.count(b"\n--") + raw.count(b"\r--") > _MOST_PARTS:
        raise Unreadable(f"over {_MOST_PARTS} of its lines start with --")
    message = message_from_bytes(raw, policy=compat32)
    _mark_damage(message, raw)
    return message


def _is_damaged(part: Message) -> bool:
    """Tell whether the header of a part has a line that does not belong in one, such as
    the second line of a Subject without a space before it.

    The package `email` ends the header there and reads the rest as text. If the first
    line starts with a space, it drops that line. A mail server can read on. So a
    recipient, a file or its transfer encoding can be missing in what the package gives.
    """
    damage = (MissingHeaderBodySeparatorDefect, FirstHeaderLineIsContinuationDefect)
    return any(isinstance(one, damage) for one in part.defects)


def _mark_damage(message: Message, raw: bytes) -> None:
    """Count a header as damaged if it has a CR without an LF after it. The package
    takes it for a line end, so `\\r\\r\\n` ends the header with no defect.

    If it is not the header of the message itself, every part counts as damaged, since
    this does not tell which one has it.
    """
    if _LONE_CR.search(raw) is None:
        return
    is_first, in_header, has_message = True, True, False
    for line in io.BytesIO(raw):
        if line.startswith(b"--"):
            in_header, has_message = True, False
        # Not `elif`: a CR in the line between two parts hides the header after it.
        if line in (b"\r\n", b"\n"):
            # After the header of a part with a message, that of the message begins.
            is_first, in_header, has_message = False, has_message, False
        elif in_header:
            if b"\r" in line.removesuffix(b"\r\n"):
                for part in [message] if is_first else _children(message):
                    part.defects.append(MissingHeaderBodySeparatorDefect())
                return
            has_message = has_message or b"message/" in line.lower()


def _children(part: Message) -> list[Message]:
    """Return the parts that are directly in a part. A message in it is one."""
    payload = part.get_payload() if part.is_multipart() else None
    if not isinstance(payload, list):
        return []
    return [one for one in payload if isinstance(one, Message)]


def _values(message: Message, name: str) -> Iterator[bytes]:
    """Yield the values of the headers with a name, as they are in the message."""
    for one, value in message.raw_items():
        if one.lower() == name:
            data = str(value).encode("ascii", "surrogateescape")
            if len(data) > _LONGEST_HEADER:
                raise Unreadable(f"its {name} is over {_LONGEST_HEADER} bytes long")
            yield unfold(data)


def _first(message: Message, name: str) -> bytes:
    return next(_values(message, name), b"")


def _is_resent(message: Message) -> bool:
    return any(name.lower().startswith("resent-") for name in message.keys())


def _date(message: Message) -> str | None:
    return read_date(_first(message, "date"))


def _senders(message: Message) -> tuple[Address, ...]:
    return tuple(
        one for value in _values(message, "from") for one in read_addresses(value)
    )


def _recipients(message: Message) -> tuple[Address, ...]:
    """Return whom a message was sent to, and also whom it was redirected to.

    Raises Unreadable if the header does not name all of them. RFC 5322 gives an empty
    Bcc a meaning: there are such recipients, and the message does not name them. A
    group without addresses in To or Cc says the same, unless there is a Bcc: programs
    write `To: undisclosed-recipients:;` if all the recipients are in Bcc. The Bcc of
    the first send does not say whom the message was redirected to.
    """
    if _is_damaged(message):
        raise Unreadable("a line of the header is damaged")
    found: list[Address] = []
    for name in (*_RECIPIENTS, *(f"resent-{name}" for name in _RECIPIENTS)):
        bcc = "resent-bcc" if name.startswith("resent-") else "bcc"
        for value in _values(message, name):
            some, names_all = read_recipients(value)
            if name == bcc and not (some and names_all):
                raise Unreadable("it has a Bcc that does not name everyone")
            if not names_all and not _first(message, bcc):
                raise Unreadable("it has a group that names nobody, and no Bcc does")
            found += some
            if len(found) > _MOST_RECIPIENTS:
                raise Unreadable(f"it has over {_MOST_RECIPIENTS} of them")
    return tuple(found)


@dataclass(frozen=True)
class _Leaf:
    """A part of a message that has no other parts."""

    part: Message
    type: str
    parent: str
    """The type of the part that it is in, or an empty text."""
    is_encrypted: bool
    is_forwarded: bool
    """Whether it belongs to a message inside this one."""
    is_damaged: bool
    """Whether its header is damaged, or that of a part it is in."""

    @property
    def disposition(self) -> bytes:
        return _first(self.part, "content-disposition")


def _type(part: Message) -> str:
    """Return the type of a part, or an empty text if it has one that is no type."""
    value = _first(part, "content-type")
    return read_type(value) if value else part.get_default_type()


def _leaves(message: Message) -> Iterator[_Leaf]:
    """Yield the parts that have no others, in their order. Not by calling itself,
    since a message can have thousands of parts in each other."""
    is_damaged = _is_damaged(message)
    waiting = [_Leaf(message, _type(message), "", False, False, is_damaged)]
    while waiting:
        one = waiting.pop()
        children = _children(one.part)
        if not children:
            yield one
            continue
        is_message = one.type.startswith("message/")
        if is_message and (one.type not in _MESSAGES or _encoding(one.part) != ""):
            # A report of a delivery, a part of a message that was split, or a message
            # in base64, which the package reads as one without parts.
            yield one
            continue
        is_encrypted = one.is_encrypted or one.type == "multipart/encrypted"
        is_forwarded = one.is_forwarded or is_message
        for part in reversed(children):
            waiting.append(
                _Leaf(
                    part,
                    _type(part),
                    parent=one.type,
                    is_encrypted=is_encrypted,
                    is_forwarded=is_forwarded,
                    is_damaged=one.is_damaged or _is_damaged(part),
                )
            )


@dataclass(frozen=True)
class _Parts:
    """What the parts of a message have."""

    files: tuple[File, ...]
    images: int
    reasons: tuple[str, ...]
    """The files that are left out, and the parts that can hide one."""

    @classmethod
    def of(cls, message: Message) -> "_Parts":
        files: list[File] = []
        images = 0
        # A dict keeps the order, and has each reason once.
        reasons: dict[str, None] = {}
        for leaf in _leaves(message):
            disposition = leaf.disposition
            content_type = _first(leaf.part, "content-type")
            name = read_filename(
                read_parameters(disposition), read_parameters(content_type)
            )
            is_attachment = read_token(disposition) == "attachment"
            if hidden := _hides(leaf, name, is_attachment):
                reasons[hidden] = None
            elif leaf.type.startswith("message/") or leaf.type in _NO_FILE:
                pass
            elif _is_shown(leaf, is_attachment):
                images += not leaf.is_forwarded
            elif name is not None or is_attachment:
                if leaf.is_forwarded:
                    reasons["a message in it has a file"] = None
                    continue
                try:
                    data = _content(leaf.part)
                except Unreadable as error:
                    reasons[f"the file {name!r} cannot be read: {error}"] = None
                else:
                    files.append(File(sha512(data), name, data))
        return cls(tuple(files), images, tuple(reasons))


def _hides(leaf: _Leaf, name: str | None, is_attachment: bool) -> str | None:
    """Say how a part can hide a file that this does not find, or return None."""
    is_named = name is not None or is_attachment
    if leaf.is_damaged:
        return "a header in it is damaged, so a file can be missing or be read wrongly"
    if leaf.is_encrypted or leaf.type in _ENCRYPTED:
        return "a part of it is encrypted, or signed so that it cannot be read"
    if leaf.type in _TNEF or (name or "").lower() == "winmail.dat":
        return "it has a winmail.dat, which can have files"
    if leaf.type == "text/x-moz-deleted" or _first(leaf.part, "x-mozilla-altered"):
        return "a file was removed from it"
    if leaf.type in _MESSAGES:
        return "a message in it cannot be read"
    # Thunderbird gives the parts of a read receipt a name.
    is_file = is_attachment or (is_named and leaf.parent != "multipart/report")
    if leaf.type.startswith("message/") and (is_file or leaf.type not in _REPORTS):
        # The package reads it as a message, so its bytes are not here. It can be a part
        # of a message that was split, or say where a file is.
        return f"a part of it has the type {leaf.type}"
    if leaf.type.startswith("multipart/"):
        return "it has parts that cannot be told apart"
    if is_named or leaf.type in _NO_FILE:
        return None
    if not leaf.type:
        return "a part of it has a type that cannot be read"
    if not leaf.type.startswith(("text/", "image/", "message/")):
        return f"a part of it has the type {leaf.type} and no name"
    return None


def _is_shown(leaf: _Leaf, is_attachment: bool) -> bool:
    """Tell whether a part is an image that the text of the message shows."""
    return (
        leaf.type.startswith("image/")
        and leaf.parent == "multipart/related"
        and not is_attachment
        and bool(_first(leaf.part, "content-id"))
    )


def _encoding(part: Message) -> str:
    """Return the transfer encoding of a part, or an empty text if it has none."""
    encoding = read_token(_first(part, "content-transfer-encoding"))
    return "" if encoding in ("7bit", "8bit", "binary") else encoding


def _content(part: Message) -> bytes:
    """Return the bytes of a part, with its transfer encoding undone."""
    encoding = _encoding(part)
    # Without this header, the package gives the bytes that are in the message.
    del part["Content-Transfer-Encoding"]
    raw = part.get_payload(decode=True)
    assert raw is None or isinstance(raw, bytes)
    raw = raw or b""
    if not encoding:
        return raw
    if encoding == "base64":
        return base64_bytes(raw)
    if encoding == "quoted-printable":
        return quopri.decodestring(raw)
    raise Unreadable(f"its transfer encoding {encoding!r} is not known")
