"""The base class of a connector, which reads one account of a source system."""

import errno
import hashlib
import json
import os
import secrets
import shutil
import stat
import sys
import time
import unicodedata
from abc import ABC, abstractmethod
from collections.abc import Callable, Generator, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, BinaryIO, ClassVar

from mekoria import ids, models
from mekoria.export import Export, Series, write_export
from mekoria.models import (
    Document,
    Embedded,
    Event,
    Labels,
    Record,
    Source,
    Version,
    read_record,
)
from mekoria.values import Limits, instant, timestamp

_CHUNK = 1024 * 1024
_UNIX_EPOCH = instant("1970-01-01T00:00:00Z")
_FALLBACK_PATH = "content"
_LOCK = ".lock"
_SPOOL = ".spool-"
_LEFT = (_SPOOL, ".mekoria-")
"""How the names start of what a killed run leaves: its copies of the content,
and the directory that `write_export` works in."""
_CURSORS = ".cursors"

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
class RunResult:
    """What one run of a connector did."""

    export: Export | None
    """The export that the run wrote, or None if nothing was new."""
    skipped: tuple[Skipped, ...] = ()
    """The versions whose content could not be read. If there is one, the
    cursor was not saved, so the next `sync` gets the same cursor again. A
    version that can never be read keeps the cursor where it is: leave it out
    in `sync` once you know that."""


class Connector(ABC):
    """Reads one account of a source system into the exports of a cell.

    A subclass sets `kind`, `name` and `version`, and writes `sync`, which says
    what it found. `run` makes the records and writes them as the next export.
    The subclass makes no identifier and no record, so it cannot make two
    identifiers for one thing, and it cannot change a record that is written.
    """

    kind: ClassVar[str]
    """The source system, as the `kind` of the Source: `fs`, `git`, `box`."""
    name: ClassVar[str]
    """The name of the connector."""
    version: ClassVar[str]
    """The version of the connector."""

    def __init__(self, account: str) -> None:
        self.account = account
        """The account, the mailbox, the repository or the root folder that this
        connector reads. The identifiers are made from it, so use the same text
        each time."""

    @abstractmethod
    def sync(self, cursor: Any) -> tuple[Iterable[FoundVersion], Any]:
        """Return what the source has, and a new cursor.

        cursor is the one that `run` saved last for this account, or None: on
        the first run, and whenever the saved one cannot be used. `run` does not
        save the cursor of a run that fails or that leaves a version out, so
        `sync` can get the same cursor several times. The new one is a
        JSON value: None, a bool, an int, a float, a str, a list, or a dict with
        str keys. It is complete when `sync` returns: `run` takes it before it
        reads what was found, and saves it only after it has written all of that.

        A cursor only saves work. `run` leaves out each version that the cell
        has, so returning one again does no harm, and a connector with no
        cursor can return everything each time. Leaving out a version that the
        cell does not have loses it.
        """

    def run(
        self,
        directory: str | os.PathLike,
        *,
        cell_id: str | None = None,
        check: bool = True,
        limits: Limits | None = None,
    ) -> RunResult:
        """Read the source once, and write what is new as the next export of the
        series in a directory.

        directory holds the exports of one cell, each in a directory of its
        own. It is made if it does not exist. The first export is a full one,
        and each later one is incremental. cell_id is used for the first export
        only, and a new one is made if it is None. The cursors are saved in
        `.cursors` in the directory.

        The export has a Source for the account if the series has none, a
        Document for each document that the series does not have, and a Version
        for each version that it does not have. A version that it has is left
        out, whatever else `sync` said of it: a change in the source is a new
        version. Every record gets the time of the run as its `recorded_at`.

        The content of a file is copied once, into a directory beside the
        exports that is deleted at the end, so the run needs twice the space
        of the new content. A version whose content cannot be read is left out
        and listed in the result.

        check is that of `write_export`: the new export is validated with all
        the earlier ones before it gets its name. limits are those that the
        exports are read with, and no record over them is written.

        One run at a time works on a directory. A run holds a lock of the
        operating system on the file `.lock` in it, which the system releases
        when the process ends, also if it is killed. The file itself stays.

        The names that start with a dot in the directory are the run's own:
        `.lock`, `.cursors` and, while a run works, two directories whose
        names start with `.spool-` and `.mekoria-`. A run deletes those two
        if a killed run left them, so do not call `write_export` on the
        directory yourself while a run works.

        Raises BlockingIOError if another run works on the directory, and
        OSError if the file system cannot lock a file;
        ValueError if cell_id is not the cell of the series, or if something
        found cannot be a record; LimitReached if a record is over a limit;
        TypeError if `sync` returns something else than `FoundVersion` objects,
        or a cursor that is not a JSON value; and what `Series` and
        `write_export` raise.
        """
        directory = Path(directory).absolute()
        directory.mkdir(parents=True, exist_ok=True)
        limits = Limits() if limits is None else limits
        with (
            _locked(directory),
            TemporaryDirectory(prefix=_SPOOL, dir=directory) as spool,
        ):
            series = _series(directory, limits)
            if series is None:
                cell_id = ids.uuid7() if cell_id is None else cell_id
            elif cell_id is not None and cell_id != series.cell_id:
                message = f"the exports in {directory} are not of cell {cell_id}"
                raise ValueError(message)
            else:
                cell_id = series.cell_id
            source_id = ids.source_id(cell_id, self.kind, self.account)
            saved = directory / _CURSORS / f"{source_id}.json"

            found, cursor = self.sync(_read_cursor(saved, series))
            cursor_text = _cursor_text(cursor)
            writing = _Writing(self, cell_id, source_id, series, Path(spool), limits)
            records = writing.records(found)
            first = next(records, None)
            export = None
            if first is not None:
                export_id = ids.uuid7()
                export = write_export(
                    directory / export_id,
                    chain([first], records),
                    export_id=export_id,
                    created_at=writing.now,
                    content=writing.content,
                    cell_id=cell_id if series is None else None,
                    previous=series,
                    check=check,
                )
                if series is None:
                    # The writer opens a first export with the default limits.
                    export = Export(export.path, limits)
            last = export or (series.exports[-1] if series else None)
            if last is not None and not writing.skipped:
                _write_cursor(saved, last.manifest.export_id, cursor_text)
            return RunResult(export, tuple(writing.skipped))


class _Writing:
    """Makes the records of one run."""

    def __init__(
        self,
        connector: Connector,
        cell_id: str,
        source_id: str,
        series: Series | None,
        spool: Path,
        limits: Limits,
    ) -> None:
        self.connector = connector
        self.cell_id = cell_id
        self.source_id = source_id
        self.spool = spool
        self.limits = limits
        self.known: set[str] = set()
        """The ids of the Sources, the Documents and the Versions of the cell."""
        self.numbers: dict[str, int] = {}
        """The number of embedded Versions of each Document that has one, without
        those that the Events of `unread` embed."""
        self.unread = series
        """The series, until its Events are read."""
        self.contents: dict[str, bytes | os.PathLike] = {}
        self.skipped: list[Skipped] = []
        self.seq = 0
        """The position of the next record in the cell's record tree."""
        now = time.time_ns()
        if series is not None:
            self.seq = series.next_seq
            # Later than the last export, also if the clock went back
            # (section 3.5).
            now = max(now, instant(series.cut) - _UNIX_EPOCH + 1)
            for kind in (Source, Document, Version):
                for record in series.records(kind):
                    self._add(record)
        self.now = timestamp(now)
        """The recorded_at of every record, and the created_at of the export."""

    def _add(self, record: Record) -> None:
        self.known.add(record.id)
        if isinstance(record, Version):
            self._count(record)

    def _count(self, record: Version | Event) -> None:
        if isinstance(record.content, Embedded):
            document = record.content.document_id
            self.numbers[document] = self.numbers.get(document, 0) + 1

    def _next_number(self, document: str) -> int:
        """Return the number of the next OCFL version of a Document.

        The first call reads the Events. A cell can have many, and a run that
        finds nothing new does not need them.
        """
        if self.unread is not None:
            for event in self.unread.records(Event):
                self._count(event)
            self.unread = None
        return self.numbers.get(document, 0) + 1

    def content(self, version: Version) -> bytes | os.PathLike:
        return self.contents[version.id]

    def _record(self, model: type[Record], id: str, **fields: Any) -> Record:
        fields.setdefault("occurred_at", self.now)
        fields.setdefault("labels", Labels())
        record = model(
            id=id,
            cell_id=self.cell_id,
            recorded_at=self.now,
            seq=self.seq,
            salt=secrets.token_hex(32),
            **fields,
        )
        # The series is read with these limits in the next run.
        read_record(record.to_json().encode("utf-8"), self.limits)
        self.seq += 1
        self._add(record)
        return record

    def records(self, found: Iterable[FoundVersion]) -> Iterator[Record]:
        connector = self.connector
        if self.source_id not in self.known:
            yield self._record(
                Source,
                self.source_id,
                kind=connector.kind,
                account=connector.account,
                connector=models.Connector(
                    name=connector.name, version=connector.version
                ),
            )
        for one in found:
            if not isinstance(one, FoundVersion):
                kind = type(one).__name__
                raise TypeError(f"sync gave a {kind}, not a FoundVersion")
            document = ids.document_id(self.source_id, one.document)
            version = ids.version_id(document, one.version)
            if version in self.known:
                continue
            if any(entry.person_id is not None for entry in one.access or ()):
                message = "an access entry has a person_id, and a connector cannot "
                raise ValueError(message + "give the Person yet")
            read = self._read(version, one.content)
            if isinstance(read, OSError):
                self.skipped.append(Skipped(one, str(read), read))
                continue
            content, digest = read
            if document not in self.known:
                yield self._record(
                    Document,
                    document,
                    occurred_at=one.occurred_at,
                    source_id=self.source_id,
                    native_id=one.document,
                )
            self.contents[version] = content
            yield self._record(
                Version,
                version,
                occurred_at=one.occurred_at,
                labels=Labels() if one.labels is None else one.labels,
                document_id=document,
                native_id=one.version,
                location=one.location,
                filename=one.filename,
                content=self._pointer(document, one.filename, digest),
                access=one.access,
            )

    def _read(
        self, version: str, content: Content
    ) -> tuple[bytes | os.PathLike, str] | OSError:
        """Return the content as the writer takes it, and its digest, or the
        error that reading it raised.

        A file is copied, so that the writer gets the bytes of the digest also
        if the file changes later. An error of the copy is not one of the
        source: it is raised, and ends the run.
        """
        if isinstance(content, bytes):
            return content, f"sha512:{hashlib.sha512(content).hexdigest()}"
        if not isinstance(content, os.PathLike) and not callable(content):
            kind = type(content).__name__
            raise TypeError(f"content is a {kind}, not bytes, a Path or a function")
        copy, found = self.spool / version, hashlib.sha512()
        with open(copy, "wb") as target:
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
                    found.update(part)
                    target.write(part)
                if before != _state(file):
                    return OSError("the file changed while it was read")
        return copy, f"sha512:{found.hexdigest()}"

    def _pointer(self, document: str, name: str | None, digest: str) -> Embedded:
        number = self._next_number(document)

        def pointer(path: str) -> Embedded:
            return Embedded(
                ocfl_object=f"urn:uuid:{document}",
                version=f"v{number}",
                path=path,
                digest=digest,
            )

        # Section 7.3 asks for a name that every system accepts, of at most 255
        # bytes and in the normalization form C.
        if (
            name is not None
            and len(name.encode("utf-8", "surrogatepass")) <= 255
            and unicodedata.is_normalized("NFC", name)
        ):
            try:
                return pointer(name)
            except ValueError:
                pass
        # The Version's filename still has the name.
        return pointer(_FALLBACK_PATH)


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


def _lock(file: BinaryIO) -> None:
    """Lock an open file for this process, or raise OSError if it is locked."""
    if sys.platform == "win32":
        import msvcrt

        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(file: BinaryIO) -> None:
    # Not left to the closing of the file: a process that sync started can
    # have a copy of the descriptor, and the lock would last as long as it.
    if sys.platform == "win32":
        import msvcrt

        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(file.fileno(), fcntl.LOCK_UN)


_HELD = {errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES}
"""What a lock that another process holds gives. Windows gives the last one."""


@contextmanager
def _locked(directory: Path) -> Generator[None]:
    """Keep other runs off a directory, and delete what a killed run left."""
    with open(directory / _LOCK, "ab") as file:
        try:
            _lock(file)
        except OSError as error:
            if error.errno not in _HELD:
                # Such as a file system that has no locks.
                raise
            message = f"another run works on {directory}"
            raise BlockingIOError(message) from None
        owner = os.getpid()
        try:
            for prefix in _LEFT:
                for left in directory.glob(f"{prefix}*"):
                    shutil.rmtree(left)
            yield
        finally:
            # A process that sync made with fork, and that leaves through here,
            # shares the open file: its unlock would free the run's lock.
            if os.getpid() == owner:
                _unlock(file)


def _series(directory: Path, limits: Limits) -> Series | None:
    """Return the series of the exports in a directory, or None if it has none."""
    # The names of the directories that are not exports start with a dot: the
    # writer's own while it works, the copies of the content and the cursors.
    paths = [
        entry
        for entry in sorted(directory.iterdir())
        if entry.is_dir() and not entry.name.startswith(".")
    ]
    return Series(paths, limits) if paths else None


def _cursor_text(cursor: Any) -> str:
    """Return a cursor as JSON, or raise TypeError if it is not a JSON value."""
    try:
        text = json.dumps(cursor, ensure_ascii=False, allow_nan=False)
        text.encode("utf-8")
        is_same = json.loads(text) == cursor
    except (TypeError, ValueError) as error:
        raise TypeError(f"the cursor is not a JSON value: {error}") from None
    if not is_same:
        # A tuple, or a key that is not a string, would come back as another value.
        raise TypeError("the cursor is not a JSON value: it reads back differently")
    return text


def _read_cursor(saved: Path, series: Series | None) -> Any:
    """Return the saved cursor, or None if the series cannot use it."""
    try:
        value = json.loads(saved.read_bytes())
        export_id, cursor = value["export_id"], value["cursor"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    # A cursor that was saved after an export that is not here, such as one of
    # a directory that was emptied, would leave out what that export had.
    exports = series.exports if series is not None else ()
    if not isinstance(export_id, str) or export_id not in {
        export.manifest.export_id for export in exports
    }:
        return None
    return cursor


def _write_cursor(saved: Path, export_id: str, cursor_text: str) -> None:
    text = f'{{"export_id":{json.dumps(export_id)},"cursor":{cursor_text}}}\n'
    saved.parent.mkdir(exist_ok=True)
    partial = saved.with_name(f"{saved.name}.partial")
    partial.write_text(text, encoding="utf-8")
    os.replace(partial, saved)
