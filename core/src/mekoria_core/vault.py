"""The content that a cell keeps: its files, their keys, and the tables about both.

The order of the steps is what keeps a killed process from doing harm.

To keep a content, a store writes the file, then the record and the key of the file in
one transaction. If it is killed before the commit, the next writer removes the file.

To destroy a content, a store first makes a new master key. In one transaction it
removes the key of the content, encrypts all the others with the new master key, and
notes the Tombstones to write. Then it puts the Tombstones into the log, saves a copy of
the encrypted keys, and destroys the old master key. Now nobody can read the content,
also not with an older copy of the database. Last, the Tombstones are in the database
and the note is not, with the end of a second transaction. If it is killed after the
first transaction, the next writer does the rest.

The directory of the content has a log of every record and a copy of every key, both
encrypted. If the database is lost, `restore_store` can go on from them.
"""

import os
from collections.abc import Generator, Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager, suppress
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import BinaryIO, LiteralString
from uuid import UUID

import psycopg

from mekoria.errors import ContentUnavailable
from mekoria.export import ContentState
from mekoria.models import (
    Embedded,
    Event,
    Fingerprint,
    Version,
    read_record,
)
from mekoria.sdk import read_content
from mekoria.values import sha512
from mekoria_core.content import ContentStore, Logged, Placed, Staged
from mekoria_core.keys import KeyDirectory, RecordsKey
from mekoria_core.sealing import Damaged, new_key

_IN_USE = int.from_bytes(b"content")
"""The key of the advisory lock that a store shares while it reads contents, and that
it has alone while it destroys one."""
_PAGE = 10_000
"""How many keys are read at a time."""
_LOG_PAGE = 1000
"""How many records of earlier transactions are in one line of the log."""
NO_TOMBSTONES = "[]"
"""What `begin_destruction` gets if the records have all the Tombstones already."""


@contextmanager
def holding(
    connection: psycopg.Connection,
    key: int,
    lock: LiteralString,
    unlock: LiteralString,
) -> Generator[bool]:
    """Hold an advisory lock of the database, which outlasts its transactions.

    lock and unlock are the functions of PostgreSQL. Yield whether the connection has
    the lock: a function that does not wait can say that another one has it.

    If a child process made with fork leaves this, it does nothing: the connection and
    the lock are those of the parent.
    """
    process = os.getpid()
    is_held = True
    try:
        # The database can have given the lock already when an interrupt or another
        # error comes. To unlock what is not locked does nothing.
        answer = connection.execute(f"SELECT {lock}(%s)", [key]).fetchone()
        is_held = answer != (False,)
        yield is_held
    except BaseException as error:
        if not isinstance(error, Exception) and os.getpid() == process:
            # If the interrupt came when the driver had just taken its own lock, the
            # statement below would wait for that for ever.
            connection.close()
        raise
    finally:
        if is_held and os.getpid() == process:
            try:
                connection.execute(f"SELECT {unlock}(%s)", [key])
            except BaseException as error:
                # The lock ends with the connection. If it stayed, others would wait
                # for it, such as every destruction. What was done is done, such as an
                # export, and the next use of the connection raises an error. But a
                # handler of a signal can raise any error here, and its caller has to
                # get that one.
                connection.close()
                if not isinstance(error, psycopg.Error):
                    raise


@dataclass(frozen=True)
class NewContent:
    """A content whose pointer record is written in this transaction."""

    pointer_seq: int
    document_id: str
    version_id: str
    created: str
    """The `recorded_at` of the pointer record."""
    staged: Staged


@dataclass(frozen=True)
class Kept:
    """A content that the cell keeps, or that it kept and destroyed."""

    version_id: str
    pointer: Embedded
    document_id: str
    number: int
    """That of the version in the object of the Document."""
    master_key_id: str | None
    wrapped: bytes | None
    """The encrypted key, or None if it was destroyed."""

    @property
    def is_destroyed(self) -> bool:
        return self.wrapped is None


def _kept(
    version_id: str,
    body: str,
    document_id: UUID,
    number: int,
    master_key_id: UUID | None,
    wrapped: bytes | None,
) -> Kept:
    """Return a content from what the tables have. body is its pointer record."""
    record = read_record(body.encode("utf-8"))
    assert isinstance(record, Version | Event)
    assert isinstance(record.content, Embedded)
    id = None if master_key_id is None else str(master_key_id)
    return Kept(version_id, record.content, str(document_id), number, id, wrapped)


class Vault:
    """The content of one cell, for one store and its connection."""

    def __init__(
        self, connection: psycopg.Connection, cell_id: str, directory: Path, keys: Path
    ) -> None:
        """Raises ValueError if one of the two directories is in the other."""
        one, other = directory.resolve(), keys.resolve()
        if one.is_relative_to(other) or other.is_relative_to(one):
            message = "a backup of the content would have the master key too"
            raise ValueError(f"{directory} and {keys} are not apart: {message}")
        self._connection = connection
        self._cell_id = cell_id
        # A destruction removes all the others here, so each cell has its own.
        self.keys = KeyDirectory(keys / cell_id)
        self.files = ContentStore(directory)

    def directories(self) -> list[Path]:
        """Return `content` and `keys`, and the directories in each of them.

        One of those can be a link to another place, or a disk of its own. `keys` can
        have the master keys of other cells too.
        """
        content, keys = self.files.directory, self.keys.directory.parent
        found = [content, keys, self.keys.directory]
        for directory in (content, keys):
            # If another user made `keys`, this process may not be allowed to list it.
            with suppress(PermissionError):
                found += filter(Path.is_dir, directory.iterdir())
        return found

    # Opening

    def is_begun(self) -> bool:
        """Tell whether the cell keeps content. If so, check that the directories are
        the ones that it uses.

        Raises ValueError or RuntimeError if they are not.
        """
        # The lock of the files is in the directory, which may not be there yet.
        with self._sharing():
            return self._has_begun()

    def begin(self, directory_id: str, size: int) -> None:
        """Make the first master key and the log, for a directory that `files.create`
        made. The caller is writing. size is the number of records that the cell has.

        Raises ValueError if the directory has content of which the database does not
        know; RuntimeError if it has records of which the database does not know; and
        what `is_begun` raises, if another store began meanwhile.
        """
        if self._has_begun():
            return
        if self.files.has_objects():
            message = "has content, and the database has none: it is from an older"
            raise ValueError(f"{self.files.directory} {message} backup")
        # A store that was killed here can have left a log, with a key that is gone.
        self._last_logged(size)
        master_key_id = self.keys.create()
        records_key = self.keys.open(master_key_id).wrap(directory_id, new_key())
        self._connection.execute(
            """
            INSERT INTO mekoria.content_store
                (directory_id, master_key_id, records_key)
            VALUES (%s, %s, %s)
            """,
            [directory_id, master_key_id, records_key],
        )
        self.files.save_keys(master_key_id, records_key, [])
        self.files.save_log(self._lines(0, size))

    def _has_begun(self) -> bool:
        row = self._connection.execute(
            "SELECT directory_id, master_key_id FROM mekoria.content_store"
        ).fetchone()
        if row is None:
            return False
        self.files.check(self._cell_id, str(row[0]))
        self.keys.open(str(row[1]))
        return True

    @contextmanager
    def in_use(self) -> Generator[None]:
        """Let no store destroy a content meanwhile. It waits for one that does.

        The lock in the database gives each store its turn. It is gone if the
        connection is lost, and an export can still be finished then. So there is one
        in the directory too.
        """
        with self._sharing(), self.files.in_use():
            yield

    @contextmanager
    def alone(self) -> Generator[None]:
        """Wait until no store reads contents, and let none begin.

        Take this before the lock for writers, as a store does that makes an export.
        """
        with (
            holding(
                self._connection, _IN_USE, "pg_advisory_lock", "pg_advisory_unlock"
            ),
            self.files.in_use(alone=True),
        ):
            yield

    def _sharing(self) -> AbstractContextManager[bool]:
        lock, unlock = "pg_advisory_lock_shared", "pg_advisory_unlock_shared"
        return holding(self._connection, _IN_USE, lock, unlock)

    # Keeping a content

    def numbers(self, documents: Iterable[str]) -> dict[str, int]:
        """Return how many embedded Versions each Document has, if it has any."""
        rows = self._connection.execute(
            """
            SELECT document_id, max(number) FROM mekoria.content
            WHERE document_id = ANY(%s) GROUP BY document_id
            """,
            [[UUID(document) for document in documents]],
        )
        return {str(document): number for document, number in rows}

    def add(self, contents: list[NewContent]) -> None:
        """Keep contents, in the order of their pointer records. Each one gets the next
        number of its Document."""
        if not contents:
            return
        last = self.numbers({one.document_id for one in contents})
        placed = []
        for one in contents:
            number = last[one.document_id] = last.get(one.document_id, 0) + 1
            placed.append(
                Placed(one.document_id, number, one.version_id, one.created, one.staged)
            )
        master_key_id, _ = self._current_keys()
        master = self.keys.open(master_key_id)
        wrapped = [
            (one.version_id, master.wrap(one.version_id, one.staged.key))
            for one in placed
        ]
        with self._connection.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO mekoria.content
                    (document_id, number, version_id, pointer_seq)
                VALUES (%s, %s, %s, %s)
                """,
                [
                    (one.document, one.number, one.version_id, new.pointer_seq)
                    for one, new in zip(placed, contents, strict=True)
                ],
            )
            cursor.executemany(
                """
                INSERT INTO mekoria.content_key (version_id, master_key_id, wrapped)
                VALUES (%s, %s, %s)
                """,
                [(version_id, master_key_id, key) for version_id, key in wrapped],
            )
        # If the database refuses a row, no file was moved.
        self.files.add(placed)
        # If an object does not fit, no key was added: the last one of a Version counts.
        # `repair` has checked that the copy is that of the current master key.
        self.files.add_keys(wrapped)

    def save_keys(self) -> None:
        """Save a copy of all the encrypted keys that the database has now, in place of
        the one before."""
        master_key_id, records_key = self._current_keys()
        keys = (key for page in self._wrapped_keys() for key in page)
        self.files.save_keys(master_key_id, records_key, keys)

    def repair(self, size: int) -> None:
        """Finish what a killed writer left: remove the files and the log lines of a
        transaction that was undone, and destroy the old master key of a destruction
        that was begun. Also save the copy of the keys again if someone removed it or
        put back one from before a destruction.

        The caller is writing. It has added the Tombstones of `begun_destruction` in
        this transaction, and nothing else. It calls `files.settle` after that. If it is
        killed before, the next writer does this again. size is the number of records
        that the cell had before the transaction.

        Raises RuntimeError if the log has more records than the database, or other
        ones. The database is from an older backup then, or of another store that went
        on with the cell, and cannot tell which files are right. Nothing is changed.
        If it is from before the first content, nothing is removed, however many records
        it has now: `begin` refuses the directory then.
        """
        if not self._has_begun():
            return
        end, last = self._last_logged(size)
        logged = 0 if last is None else last.stop
        tombstones = self.begun_destruction()
        if tombstones is None or tombstones == NO_TOMBSTONES:
            self.files.cut_log(end, last)
        # Otherwise an undone line can have the only Tombstone of a content whose key is
        # gone. It stays until the new line below takes its place.
        if logged < size:
            # Someone removed the log, or put back an older copy of the directory.
            self.files.add_to_log(self._lines(logged, size))
        self.log(size)
        if documents := self.files.unfinished():
            numbers = self.numbers(documents)
            for document in documents:
                self.files.cut(document, numbers.get(document, 0))
        if (
            logged < size
            or tombstones is not None
            or self.files.saved_keys() != self._current_keys()
        ):
            # After the log: a content whose key is not in the copy must have its
            # Tombstone there.
            self.save_keys()
        if tombstones is not None:
            # The new master key is there, or this would have ended above. If it is not,
            # this is not the directory of the keys, and the old one is in another.
            master_key_id, _ = self._current_keys()
            self.keys.destroy_others(master_key_id)
            self._connection.execute("DELETE FROM mekoria.destruction")

    # The log of the records

    def log(self, size: int) -> None:
        """Put the records of the open transaction into the log. size is the number of
        records that the cell had before it.

        The caller is writing, and ends the transaction after this.
        """
        for one in self._lines(size, None):
            self.files.log(one)

    def records_key(self) -> RecordsKey:
        """Return the key that encrypts the log."""
        master_key_id, wrapped = self._current_keys()
        directory_id = self._directory_id()
        master = self.keys.open(master_key_id)
        key = master.unwrap_records_key(directory_id, wrapped)
        return RecordsKey(directory_id, key)

    def _lines(self, start: int, stop: int | None) -> Iterator[Logged]:
        """Yield the records of the database from start up to stop, for the log. Without
        stop, all of them are in one line."""
        key: RecordsKey | None = None
        while stop is None or start < stop:
            rows = self._connection.execute(
                """
                SELECT body, leaf_hash FROM mekoria.record
                WHERE seq >= %s AND (%s::bigint IS NULL OR seq < %s)
                ORDER BY seq LIMIT %s
                """,
                [start, stop, stop, None if stop is None else _LOG_PAGE],
            ).fetchall()
            if not rows:
                return
            # Many transactions add no record, and need no key.
            key = key or self.records_key()
            end, sealed = start + len(rows), key.seal(body for body, _ in rows)
            yield Logged(start, end, rows[-1][1].hex(), sealed)
            start = end

    def _last_logged(self, size: int) -> tuple[int, Logged | None]:
        """Find the last line of the log whose records the database has. Return where it
        ends in the file, and what it says, or None if there is none. This changes
        nothing.

        size is the number of records that the cell had before this transaction. The
        lines after the one that this returns are of transactions that were undone, or
        they are damaged.

        Raises RuntimeError if the database lacks the records of a transaction that
        ended.
        """
        next_start: int | None = None
        for end, one in self.files.log_from_the_end():
            has_all = one.stop <= size
            if has_all and self._has_leaf(one):
                return end, one
            # Another transaction begins only after the one before it has ended.
            if one.sealed is None or one.stop == next_start:
                directory = self.files.directory
                if has_all:
                    raise RuntimeError(
                        f"{directory} has another record at position {one.stop - 1} "
                        "than the database: they are of two stores that both went on "
                        "with this cell"
                    )
                raise RuntimeError(
                    f"the database has {size} records, and {directory} is of a cell "
                    f"with {one.stop}: the database is from an older backup. Restore "
                    "the cell from its exports and this directory"
                )
            next_start = one.start
        return 0, None

    def _has_leaf(self, one: Logged) -> bool:
        """Tell whether the database has the last record of a line. Each record has a
        random salt, so it has all those before it too then."""
        row = self._connection.execute(
            "SELECT leaf_hash FROM mekoria.record WHERE seq = %s", [one.stop - 1]
        ).fetchone()
        return row is not None and row[0].hex() == one.leaf

    # Reading a content

    def find(self, version_id: str) -> Kept | None:
        """Return what the cell keeps of a Version, or None if it never kept it."""
        row = self._connection.execute(
            """
            SELECT body, content.document_id, number, master_key_id, wrapped
            FROM mekoria.content JOIN mekoria.record ON seq = pointer_seq
            LEFT JOIN mekoria.content_key USING (version_id)
            WHERE version_id = %s
            """,
            [version_id],
        ).fetchone()
        return None if row is None else _kept(version_id, *row)

    def damaged(self) -> Iterator[str]:
        """Read every content that was not destroyed, and yield the id of each Version
        whose bytes are not right or not there. The caller is `in_use`."""
        last = -1
        while True:
            page = self._connection.execute(
                """
                SELECT pointer_seq, version_id::text,
                    body, content.document_id, number, master_key_id, wrapped
                FROM mekoria.content JOIN mekoria.record ON seq = pointer_seq
                JOIN mekoria.content_key USING (version_id)
                WHERE pointer_seq > %s ORDER BY pointer_seq LIMIT %s
                """,
                [last, _PAGE],
            ).fetchall()
            if not page:
                return
            for _, version_id, *row in page:
                kept = _kept(version_id, *row)
                digest = None
                with suppress(Damaged):
                    digest = read_content(partial(self.open, kept))
                if digest != kept.pointer.digest:
                    yield version_id
            last = page[-1][0]

    def open(self, kept: Kept) -> BinaryIO:
        """Open a content to read its plain bytes. The caller is `in_use`.

        Opening and reading raise RuntimeError if the stored file or its key is
        damaged, and FileNotFoundError if the file is gone.
        """
        if kept.master_key_id is None or kept.wrapped is None:
            message = f"the content of Version {kept.version_id} was destroyed"
            raise RuntimeError(message)
        master = self.keys.open(kept.master_key_id)
        key = master.unwrap(kept.version_id, kept.wrapped)
        return self.files.open(kept.document_id, kept.number, key)

    def read(self, version: Version, kept: Kept | None) -> bytes:
        """Return the content of a Version, after a check of its digest. kept is what
        `find` gave for it. The caller is `in_use`.

        Raises ContentUnavailable if the cell does not have the right bytes: its
        `state` says why (section 6.6).
        """
        if kept is None:
            is_fingerprint = isinstance(version.content, Fingerprint)
            state = (
                ContentState.FINGERPRINT if is_fingerprint else ContentState.EXTERNAL
            )
            raise ContentUnavailable(version, state)
        if kept.is_destroyed:
            raise ContentUnavailable(version, ContentState.DESTROYED)
        try:
            with self.open(kept) as file:
                data = file.read()
        except FileNotFoundError:
            raise ContentUnavailable(version, ContentState.MISSING) from None
        except Damaged as error:
            raise ContentUnavailable(version, ContentState.CORRUPT) from error
        if sha512(data) != kept.pointer.digest:
            raise ContentUnavailable(version, ContentState.CORRUPT)
        return data

    # Destroying contents

    def begin_destruction(self, version_ids: list[str], tombstones: str) -> None:
        """Remove the keys of contents from the database, and change the master key.

        The caller is `alone` and writing. tombstones is what `begun_destruction`
        gives back, or NO_TOMBSTONES.
        """
        old, _ = self._current_keys()
        self._connection.execute(
            "DELETE FROM mekoria.content_key WHERE version_id = ANY(%s)",
            [[UUID(id) for id in version_ids]],
        )
        new = self.keys.create()
        try:
            self._change_master_key(old, new)
            self._connection.execute(
                "INSERT INTO mekoria.destruction (tombstones) VALUES (%s)", [tombstones]
            )
        except BaseException:
            # The transaction is not committed, so no row names the new key. If the
            # process is killed here, the next destruction removes it.
            self.keys.destroy(new)
            raise

    def _change_master_key(self, old: str, new: str) -> None:
        before, after = self.keys.open(old), self.keys.open(new)
        for page in self._wrapped_keys():
            with self._connection.cursor() as cursor:
                cursor.execute(
                    """
                    DELETE FROM mekoria.content_key
                    WHERE version_id BETWEEN %s AND %s
                    """,
                    [page[0][0], page[-1][0]],
                )
                ids = [id for id, _ in page]
                rewrapped = [
                    after.wrap(id, before.unwrap(id, wrapped)) for id, wrapped in page
                ]
                # Not COPY, which PostgreSQL refuses for a table with row-level
                # security.
                cursor.execute(
                    """
                    INSERT INTO mekoria.content_key (version_id, master_key_id, wrapped)
                    SELECT version_id, %s, wrapped
                    FROM unnest(%s::uuid[], %s::bytea[]) AS new (version_id, wrapped)
                    """,
                    [new, ids, rewrapped],
                )
                if cursor.rowcount != len(page):
                    message = (
                        f"the database added {cursor.rowcount} of {len(page)} keys"
                    )
                    raise RuntimeError(message)
        directory_id = self._directory_id()
        _, wrapped = self._current_keys()
        records_key = before.unwrap_records_key(directory_id, wrapped)
        self._connection.execute(
            "UPDATE mekoria.content_store SET master_key_id = %s, records_key = %s",
            [new, after.wrap(directory_id, records_key)],
        )

    def begun_destruction(self) -> str | None:
        """Return what `begin_destruction` got of a destruction that was not finished,
        or None if there is none."""
        row = self._connection.execute(
            "SELECT tombstones FROM mekoria.destruction"
        ).fetchone()
        return None if row is None else row[0]

    def _current_keys(self) -> tuple[str, bytes]:
        """Return the id of the master key, and the encrypted key of the log."""
        row = self._connection.execute(
            "SELECT master_key_id, records_key FROM mekoria.content_store"
        ).fetchone()
        assert row is not None, "the store began with its content when it opened"
        return str(row[0]), row[1]

    def _directory_id(self) -> str:
        row = self._connection.execute(
            "SELECT directory_id FROM mekoria.content_store"
        ).fetchone()
        assert row is not None, "the store began with its content when it opened"
        return str(row[0])

    def _wrapped_keys(self) -> Iterator[list[tuple[str, bytes]]]:
        """Yield the encrypted keys, in pages that are in the order of the ids."""
        last = UUID(int=0)
        while True:
            page = self._connection.execute(
                """
                SELECT version_id, wrapped FROM mekoria.content_key
                WHERE version_id > %s ORDER BY version_id LIMIT %s
                """,
                [last, _PAGE],
            ).fetchall()
            if not page:
                return
            yield [(str(id), wrapped) for id, wrapped in page]
            last = page[-1][0]
