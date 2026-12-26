"""The base class of a connector, which reads one account of a source system."""

import json
import os
import time
from abc import ABC, abstractmethod
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, ClassVar

from mekoria import ids
from mekoria.export import Export, Series, series_in, write_export
from mekoria.export.directory import SPOOL
from mekoria.models import (
    AccessEntry,
    Document,
    Embedded,
    Event,
    Person,
    Record,
    Source,
    Version,
    read_record,
)
from mekoria.sdk.found import Content as Content  # Version 0.1.0a2 has it here.
from mekoria.sdk.found import (
    Draft,
    FoundVersion,
    Skipped,
    make_drafts,
    read_content,
)
from mekoria.values import Limits, timestamp

_CURSORS = ".cursors"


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

        A cursor only saves work. `run` leaves out each version and each event
        that the cell has, so returning one again writes no record, and a
        connector with no cursor can return everything each time. Leaving out a
        version or an event that the cell does not have loses it.

        Give the versions of a document with the oldest one first. The first one that
        the cell gets makes the Document, with its own `occurred_at`, and no record is
        changed later.

        Return a version again when there is a new event about it: `run` writes
        the events that the cell does not have, and does not read the content.

        A connector that gives access lists has two more rules, because a version
        that the cell has can still change who sees its document. Return a version
        again when the list of its document changes, or give the list in `lists_of`.
        And return the version with the list of now after the others of its document:
        see `FoundVersion.access`.
        """

    def lists_of(
        self, documents: Iterable[str]
    ) -> Mapping[str, tuple[AccessEntry, ...] | None]:
        """Return the access lists that documents have in the source now, by the
        `native_id` of each document.

        The store of the package `mekoria-core` calls this at the end of each run,
        after it has read what `sync` found. documents are then all those that the cell
        has of this account, also those that are gone from the source. A list that this
        returns replaces the one that `sync` gave, and None hides the document. `run`
        does not call this, because exports do not have the current lists.

        A document that is left out keeps the list that the connector gave last, and the
        store takes that list as checked in this run. So if the source cannot say now
        who can read a document, do not leave it out: raise the error, or return None
        for it. Return None for a document that is gone too, because nobody can read it
        in the source any more.

        This leaves out every document. Define it if the source can give the list of a
        document without its content. If it returns the list of each document, `sync`
        need not give a version again when only the list changes.
        """
        return {}

    # Not abstract: a connector that reads no local files has nothing to check.
    def check_directory(self, directory: Path) -> None:  # noqa: B027
        """Raise ValueError if the account cannot be read while the program that runs
        the connector writes its files into a directory.

        `run` calls this with the directory of the exports, which need not exist, before
        it writes anything there. Then it calls this with each export in it, as that can
        be a link to another place. A store of the package `mekoria-core` calls this
        with each directory of its own. All these calls come before `sync`.

        This accepts every directory. A connector that reads files of this computer
        refuses one that has them or is among them: each run would read what the runs
        before wrote.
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
        for each version that it does not have. It also has the Events that the
        series does not have, and the Persons that they name. A version that the
        series has is left out, whatever else `sync` said of it, apart from its
        new events: a change in the source is a new version. Every record gets
        the time of the run as its `recorded_at`.

        The content of a file is copied once, into a directory beside the
        exports that is deleted at the end, so the run needs twice the space
        of the new content. A version whose content cannot be read is left out
        and listed in the result.

        check is that of `write_export`: the new export is validated with all
        the earlier ones before it gets its name. limits are those that the
        exports are read with, and no record over them is written.

        One run at a time works on a directory. A run holds a lock of the
        operating system on the file `.lock` in it. If the process is killed,
        the system releases the lock, but not before every process that it made
        with fork has ended too. The file itself stays.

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
        or a cursor that is not a JSON value; and what `check_directory`, `sync`,
        `Series` and `write_export` raise.
        """
        directory = Path(directory).absolute()
        self.check_directory(directory)
        limits = Limits() if limits is None else limits
        with (
            series_in(directory, limits) as series,
            TemporaryDirectory(prefix=SPOOL, dir=directory) as spool,
        ):
            if series is None:
                cell_id = ids.uuid7() if cell_id is None else cell_id
            elif cell_id is not None and cell_id != series.cell_id:
                message = f"the exports in {directory} are not of cell {cell_id}"
                raise ValueError(message)
            else:
                cell_id = series.cell_id
            for one in () if series is None else series.exports:
                # It can be a link to another place, or a disk of its own.
                self.check_directory(one.path)
            source_id = ids.source_id(cell_id, self.kind, self.account)
            saved = directory / _CURSORS / f"{source_id}.json"

            found, cursor = self.sync(_read_cursor(saved, series))
            text = cursor_text(cursor)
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
                    limits=limits,
                )
            last = export or (series.exports[-1] if series else None)
            if last is not None and not writing.skipped:
                _write_cursor(saved, last.manifest.export_id, text)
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
        self.series = series
        self.spool = spool
        self.limits = limits
        self.known: set[str] = set()
        """The ids of the Sources, the Documents and the Versions of the cell. Once a
        version with events is found, also those of its Persons and Events."""
        self.contents: dict[str, bytes | os.PathLike] = {}
        self.skipped: list[Skipped] = []
        self.seq = 0
        """The position of the next record in the cell's record tree."""
        if series is not None:
            self.seq = series.next_seq
        self._learn(Source, Document, Version)
        # What the clock says, also if it is before the last export (section 3.5).
        self.now = timestamp(time.time_ns())
        """The recorded_at of every record, and the created_at of the export."""

    def _learn(self, *kinds: type[Record]) -> None:
        """Read the ids of the records of some types that the cell has."""
        if self.series is not None:
            for kind in kinds:
                self.known.update(record.id for record in self.series.records(kind))

    def _learning(self, found: Iterable[FoundVersion]) -> Iterator[FoundVersion]:
        """Yield what was found. Before the first version that has events, read which
        Persons and Events the cell has. It can have many, so a run without events does
        not read them."""
        has_read = False
        for one in found:
            # make_drafts refuses anything else.
            if not has_read and isinstance(one, FoundVersion) and one.events:
                self._learn(Person, Event)
                has_read = True
            yield one

    def content(self, version: Version) -> bytes | os.PathLike:
        return self.contents[version.id]

    def _write(self, draft: Draft) -> Record:
        record = draft.write(cell_id=self.cell_id, recorded_at=self.now, seq=self.seq)
        # The series is read with these limits in the next run.
        read_record(record.to_json().encode("utf-8"), self.limits)
        self.seq += 1
        return record

    def records(self, found: Iterable[FoundVersion]) -> Iterator[Record]:
        drafts = make_drafts(
            self.connector,
            self.source_id,
            self._learning(found),
            holds=self.known.__contains__,
            keep=self._keep,
        )
        for one in drafts:
            if isinstance(one, Skipped):
                self.skipped.append(one)
            else:
                yield self._write(one)

    def _keep(
        self, one: FoundVersion, document: str, version: str
    ) -> Embedded | OSError:
        """Keep the content of a new version for the writer, and return its pointer.

        A file is copied, so that the writer gets the bytes of the digest also
        if the file changes later.
        """
        if isinstance(one.content, bytes):
            kept, digest = one.content, read_content(one.content)
        else:
            kept = self.spool / version
            with open(kept, "wb") as copy:
                digest = read_content(one.content, copy)
        if isinstance(digest, OSError):
            return digest
        self.contents[version] = kept
        return Embedded(digest=digest)


def cursor_text(cursor: Any) -> str:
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


def _write_cursor(saved: Path, export_id: str, cursor: str) -> None:
    # Not flushed to the disk, unlike the export before it: if a power loss damages
    # the cursor, the next run reads the source from the start.
    text = f'{{"export_id":{json.dumps(export_id)},"cursor":{cursor}}}\n'
    saved.parent.mkdir(exist_ok=True)
    partial = saved.with_name(f"{saved.name}.partial")
    partial.write_text(text, encoding="utf-8")
    os.replace(partial, saved)
