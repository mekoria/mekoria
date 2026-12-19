"""What a connector found, and the records that say it.

A cell can keep its records in a directory of exports, as `Connector.run` does, or
in a store. Both make the same records from what a connector found, with the
functions here.
"""

import hashlib
import os
import secrets
import stat
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, BinaryIO, Protocol

from mekoria import ids, models
from mekoria.models import (
    Document,
    Embedded,
    Fingerprint,
    Labels,
    Record,
    Referenced,
    Source,
    Version,
)

if TYPE_CHECKING:
    from mekoria.sdk.connector import Connector

_CHUNK = 1024 * 1024
_FALLBACK_PATH = "content"

Content = bytes | os.PathLike | Callable[[], BinaryIO]
"""The bytes of a version, the path of a file that has them (a `Path`, not a
string), or a function that opens a binary file with them."""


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
    entry cannot have a `person_id`: a connector cannot give a Person yet."""


@dataclass(frozen=True)
class Skipped:
    """A version that a run left out, to try again in the next run."""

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
    before `sync`, for the cursor too, so that both belong to one account. There
    is a Source if the cell does not have it, a Document for each document that is
    new, and a Version for each new version, which comes right after its Document
    if that is new too. holds says whether the cell has the record with an id. A
    draft that was yielded counts as one that the cell has.

    Raises TypeError if found gives something else than `FoundVersion` objects,
    and ValueError if a version has a field that a connector cannot give.
    """
    given: set[str] = set()

    def is_new(id: str) -> bool:
        return id not in given and not holds(id)

    def draft(model: type[Record], id: str, **fields: Any) -> Draft:
        given.add(id)
        return Draft(model, id, fields)

    if is_new(source):
        yield draft(
            Source,
            source,
            kind=connector.kind,
            account=connector.account,
            connector=models.Connector(name=connector.name, version=connector.version),
        )
    for one in found:
        if not isinstance(one, FoundVersion):
            kind = type(one).__name__
            raise TypeError(f"sync gave a {kind}, not a FoundVersion")
        document = ids.document_id(source, one.document)
        version = ids.version_id(document, one.version)
        if not is_new(version):
            continue
        if any(entry.person_id is not None for entry in one.access or ()):
            message = "an access entry has a person_id, and a connector cannot "
            raise ValueError(message + "give the Person yet")
        pointer = keep(one, document, version)
        if isinstance(pointer, OSError):
            yield Skipped(one, str(pointer), pointer)
            continue
        if is_new(document):
            yield draft(
                Document,
                document,
                occurred_at=one.occurred_at,
                source_id=source,
                native_id=one.document,
            )
        yield draft(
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


def embedded_pointer(
    document: str, number: int, filename: str | None, digest: str
) -> Embedded:
    """Return the pointer to a content that the cell keeps.

    document is the id of the Document, number is that of the OCFL version, and
    digest is that of the plain bytes. The `path` is the file name, if section 7.3 of
    the spec allows it, and otherwise `content`.
    """

    def pointer(path: str) -> Embedded:
        return Embedded(
            ocfl_object=f"urn:uuid:{document}",
            version=f"v{number}",
            path=path,
            digest=digest,
        )

    # Section 7.3 asks for a name that every system accepts, of at most 255 bytes and
    # in the normalization form C.
    if (
        filename is not None
        and len(filename.encode("utf-8", "surrogatepass")) <= 255
        and unicodedata.is_normalized("NFC", filename)
    ):
        try:
            return pointer(filename)
        except ValueError:
            pass
    # The Version's filename still has the name.
    return pointer(_FALLBACK_PATH)


class _Copy(Protocol):
    """What a content is copied to, such as an open binary file."""

    def write(self, data: bytes, /) -> object: ...


def read_content(content: Content, copy: _Copy | None = None) -> str | OSError:
    """Return the digest of a content, or the error that reading it raised.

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
