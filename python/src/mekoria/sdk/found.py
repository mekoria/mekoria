"""What a connector found, and the records that say it.

A cell can keep its records in a directory of exports, as `Connector.run` does, or
in a store. Both make the same records from what a connector found, with the
functions here.
"""

import hashlib
import os
import secrets
import stat
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, BinaryIO, Literal, Protocol

from mekoria import ids, models
from mekoria.models import (
    Document,
    Embedded,
    Event,
    Fingerprint,
    Labels,
    Person,
    Record,
    Referenced,
    Source,
    Version,
)

if TYPE_CHECKING:
    from mekoria.sdk.connector import Connector

_CHUNK = 1024 * 1024

Content = bytes | os.PathLike | Callable[[], BinaryIO]
"""The bytes of a version, the path of a file that has them (a `Path`, not a
string), or a function that opens a binary file with them."""


@dataclass(frozen=True)
class FoundPerson:
    """Someone whom a connector found in the source, in an event.

    The cell writes a Person once for each Source, with the name and the time of the
    first event that they are found in. A later change of the name is not recorded.

    This class is provisional: how the id of a Person is made can change before it is
    released. The cells that have Persons by then would get each of them again.
    """

    name: str
    """The name as the source shows it. If the source has none, give what identifies
    the person, such as the address."""
    identifiers: tuple[models.Identifier, ...]
    """How the source identifies the person, at least one. The id of the Person is made
    from the first one, character for character: `Yamada@example.com` and
    `yamada@example.com` are two Persons. So give the same one first each time."""


@dataclass(frozen=True)
class FoundEvent:
    """Something that a person did with a version, as a connector found it."""

    action: Literal[
        "created", "modified", "sent_external", "shared_link", "received", "approved"
    ]
    key: str
    """What tells this event from the others with its action about the same version. It
    is the same each time the connector reads the source. The key in the id of the Event
    (section 3.1 of the spec) is the id of the Version, a colon and this key."""
    actor: FoundPerson
    occurred_at: str
    """When it happened, as the source reports it: a timestamp, as that of a version."""
    recipients: tuple[FoundPerson, ...] = ()
    """The people whom the version was sent to or shared with. One who is given twice
    is listed once."""


@dataclass(frozen=True)
class FoundVersion:
    """One version of one document, as a connector found it in the source."""

    document: str
    """The source's own identifier of the document. It is the same each time the
    connector reads the source."""
    version: str
    """The source's own identifier of this version. It need only tell the version
    from the others of the document, and it is also the same each time."""
    location: str
    """Where the version is in the source, such as the path of its folder."""
    occurred_at: str
    """When the version came to exist, as the source reports it: a timestamp of
    section 3.2 of the spec, which `mekoria.values.timestamp` makes."""
    content: Content
    """The content. A file is read once, and only if the version is new. If
    reading it raises an OSError, or if its size or its modification time
    changes while it is read, the version is left out of this run."""
    filename: str | None = None
    """The name of the file, as the source gives it."""
    labels: Labels | None = None
    """The labels of the Version, if the source gives any."""
    access: tuple[models.AccessEntry, ...] | None = None
    """Who can read the version in the source, if the source reports it. An
    entry cannot have a `person_id`: a connector gives a person only in an event.

    The store of `mekoria-core` takes it as the list of the document, also for a
    version that the cell has, and shows the document only to the principals on it.
    If a sync gives several versions of a document, the list of the last one that it
    gives counts, also if that version is not the newest one. A connector that gives
    lists must therefore give a version again, with the new list, when the list of its
    document changes. The store keeps the list of a document that a sync no longer
    gives."""
    events: tuple[FoundEvent, ...] = ()
    """What people did with the version. If the source reports an event later, give the
    version again with it: the cell writes the events that it does not have. A version
    that is given again needs its `access` of now too."""


@dataclass(frozen=True)
class Skipped:
    """A version that a run left out with its events, to try again in the next run."""

    found: FoundVersion
    reason: str
    """The message of the error."""
    error: OSError
    """The error that reading the content raised."""


@dataclass(frozen=True)
class Draft:
    """A record that the cell has not written yet.

    It has everything but what the cell gives a record when it writes it: the
    `cell_id`, the `recorded_at`, the `seq` and the `salt`.
    """

    model: type[Record]
    """The model of the record, such as `Version`."""
    id: str
    fields: Mapping[str, Any]
    """The other fields, by their names. Without an `occurred_at`, it is the time
    when the cell writes the record."""
    ends_version: bool = False
    """Whether `make_drafts` gives no more records for the same found version. If you
    write the drafts in several transactions, end each one after such a draft. Then no
    Document is written without its Version, and no Version without its Events."""

    def write(self, *, cell_id: str, recorded_at: str, seq: int) -> Record:
        """Return the record, with a new salt.

        Raises a ValueError if the record does not follow the spec.
        """
        fields: dict[str, Any] = {"occurred_at": recorded_at, "labels": Labels()}
        fields.update(self.fields)
        return self.model(
            **fields,
            id=self.id,
            cell_id=cell_id,
            recorded_at=recorded_at,
            seq=seq,
            salt=secrets.token_hex(32),
        )


Keep = Callable[[FoundVersion, str, str], Embedded | Referenced | Fingerprint | OSError]
"""Reads the content of a found version, and returns the content pointer of its
Version. It gets the ids of the Document and of the Version. It returns the error
if the source cannot give the content, and raises every other one."""


def make_drafts(
    connector: "Connector",
    source: str,
    found: Iterable[FoundVersion],
    *,
    holds: Callable[[str], bool],
    keep: Keep,
) -> Iterator[Draft | Skipped]:
    """Yield the records that the cell does not have yet, in the order to write
    them, and what was left out because its content could not be read.

    source is the id of the Source, which `mekoria.ids.source_id` makes. Make it
    before `sync`, for the cursor too, so that both belong to one account. holds says
    whether the cell has the record with an id. A draft that was yielded counts as one
    that the cell has.

    First there is a Source, if the cell does not have it. Then there are the records
    of each found version, as far as the cell does not have them: the Document, the
    Version, and each Event after the Persons that it names. The content is read only
    if the Version is new. The last one of these records has `ends_version`.

    Raises TypeError if found gives something else than `FoundVersion` objects,
    and ValueError if a version has a field that a connector cannot give, or if a
    person has no identifier.
    """
    given: set[str] = set()
    drafts: list[Draft] = []
    """The new records of one found version."""

    def is_new(id: str) -> bool:
        return id not in given and not holds(id)

    def add(model: type[Record], id: str, **fields: Any) -> None:
        given.add(id)
        drafts.append(Draft(model, id, fields))

    def person(who: FoundPerson, occurred_at: str) -> str:
        """Return the id of a Person, and add the record if it is new."""
        if not who.identifiers:
            raise ValueError("a person has no identifier")
        first = who.identifiers[0]
        id = ids.person_id(source, first.scheme, first.value)
        if is_new(id):
            add(
                Person,
                id,
                occurred_at=occurred_at,
                source_id=source,
                display_name=who.name,
                identifiers=who.identifiers,
            )
        return id

    if is_new(source):
        reader = models.Connector(name=connector.name, version=connector.version)
        fields = {"kind": connector.kind, "account": connector.account}
        yield Draft(Source, source, {**fields, "connector": reader})
    for one in found:
        if not isinstance(one, FoundVersion):
            kind = type(one).__name__
            raise TypeError(f"sync gave a {kind}, not a FoundVersion")
        document = ids.document_id(source, one.document)
        version = ids.version_id(document, one.version)
        if is_new(version):
            if any(entry.person_id is not None for entry in one.access or ()):
                message = "an access entry has a person_id, which a connector cannot"
                raise ValueError(f"{message} give")
            pointer = keep(one, document, version)
            if isinstance(pointer, OSError):
                yield Skipped(one, str(pointer), pointer)
                continue
            if is_new(document):
                add(
                    Document,
                    document,
                    occurred_at=one.occurred_at,
                    source_id=source,
                    native_id=one.document,
                )
            add(
                Version,
                version,
                occurred_at=one.occurred_at,
                labels=Labels() if one.labels is None else one.labels,
                document_id=document,
                native_id=one.version,
                location=one.location,
                filename=one.filename,
                content=pointer,
                access=one.access,
            )
        for event in one.events:
            # The connector's key tells apart only the events of this version.
            key = f"{version}:{event.key}"
            event_id = ids.event_id(source, event.action, key)
            if is_new(event_id):
                actor = person(event.actor, event.occurred_at)
                sent_to = [person(who, event.occurred_at) for who in event.recipients]
                add(
                    Event,
                    event_id,
                    occurred_at=event.occurred_at,
                    source_id=source,
                    action=event.action,
                    actor_id=actor,
                    target_id=version,
                    recipients=tuple(dict.fromkeys(sent_to)) or None,
                )
        if drafts:
            *others, last = drafts
            drafts.clear()
            yield from others
            yield replace(last, ends_version=True)


class _Copy(Protocol):
    """What a content is copied to, such as an open binary file."""

    def write(self, data: bytes, /) -> object: ...


def read_content(content: Content, copy: _Copy | None = None) -> str | OSError:
    """Return the digest of a content, or the error that reading it raised.

    `mekoria.models.Embedded` takes the digest, for a content that the cell keeps.
    The content is read once. copy gets the bytes of the digest, so that they can
    be used later also if the file changes. An error of writing to copy is not one
    of the source, and is raised.
    """
    if isinstance(content, bytes):
        if copy is not None:
            copy.write(content)
        return f"sha512:{hashlib.sha512(content).hexdigest()}"
    if not isinstance(content, os.PathLike) and not callable(content):
        kind = type(content).__name__
        raise TypeError(f"content is a {kind}, not bytes, a Path or a function")
    digest = hashlib.sha512()
    try:
        is_path = isinstance(content, os.PathLike)
        file = open(content, "rb") if is_path else content()
    except OSError as error:
        return error
    with file:
        before = _state(file)
        while True:
            try:
                part = file.read(_CHUNK)
            except OSError as error:
                return error
            if not part:
                break
            digest.update(part)
            if copy is not None:
                copy.write(part)
        if before != _state(file):
            return OSError("the file changed while it was read")
    return f"sha512:{digest.hexdigest()}"


def _state(file: BinaryIO) -> tuple[int, int] | None:
    """Return the modification time and the size of an open regular file.

    Not those of a pipe, which change while it is read, nor of a file that has
    no descriptor.
    """
    try:
        status = os.fstat(file.fileno())
    except (AttributeError, OSError, ValueError):
        return None
    if not stat.S_ISREG(status.st_mode):
        return None
    return status.st_mtime_ns, status.st_size
