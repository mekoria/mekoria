"""The content that a cell keeps: its files, their keys, and the tables about both.

The order of the steps is what keeps a killed process from doing harm.

To keep a content, a store writes the file, then the record and the key of the file in
one transaction. If it is killed before the commit, the next writer removes the file.

To destroy a content, a store first makes a new master key. In one transaction it
removes the key of the content, encrypts all the others with the new master key, and
notes the Tombstones to write. Then it saves a copy of the encrypted keys and destroys
the old master key. Now nobody can read the content, also not with an older copy of the
database. Last, it writes the Tombstones and removes the note, in one transaction. If
it is killed after the first transaction, the next writer does the rest.
"""

import os
from collections.abc import Generator, Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, LiteralString
from uuid import UUID

import psycopg

from mekoria.errors import ContentUnavailable
from mekoria.export import ContentState
from mekoria.models import Embedded, Event, Fingerprint, Version, read_record
from mekoria.values import sha512
from mekoria_core.content import ContentStore, Placed, Staged
from mekoria_core.keys import KeyDirectory
from mekoria_core.sealing import Damaged

_IN_USE = int.from_bytes(b"content")
"""The key of the advisory lock that a store shares while it reads contents, and that
it has alone while it destroys one."""
_PAGE = 10_000
"""How many keys are read at a time."""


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
        self._keys = KeyDirectory(keys / cell_id)
        self.files = ContentStore(directory)

    # Opening

    def is_begun(self) -> bool:
        """Tell whether the cell keeps content. If so, check that the directories are
        the ones that it uses.

        Raises ValueError or RuntimeError if they are not.
        """
        # The lock of the files is in the directory, which may not be there yet.
        with self._sharing():
            return self._has_begun()

    def begin(self, directory_id: str) -> None:
        """Make the first master key, for a directory that `files.create` made. The
        caller is writing.

        Raises ValueError if the directory has content of which the database does not
        know; and what `is_begun` raises, if another store began meanwhile.
        """
        if self._has_begun():
            return
        if self.files.has_objects():
            message = "has content, and the database has none: it is from an older"
            raise ValueError(f"{self.files.directory} {message} backup")
        self._connection.execute(
            """
            INSERT INTO mekoria.content_store (directory_id, master_key_id)
            VALUES (%s, %s)
            """,
            [directory_id, self._keys.create()],
        )

    def _has_begun(self) -> bool:
        row = self._connection.execute(
            "SELECT directory_id, master_key_id FROM mekoria.content_store"
        ).fetchone()
        if row is None:
            return False
        self.files.check(self._cell_id, str(row[0]))
        self._keys.open(str(row[1]))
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

    def add(self, contents: list[NewContent], size: int) -> None:
        """Keep contents, in the order of their pointer records.

        Each one gets the next number of its Document. size is the number of records
        that the cell had before the transaction. If the transaction is undone, the
        cell has this number again, and `repair` compares it.
        """
        if not contents:
            return
        last = self.numbers({one.document_id for one in contents})
        placed = []
        for one in contents:
            number = last[one.document_id] = last.get(one.document_id, 0) + 1
            placed.append(
                Placed(one.document_id, number, one.version_id, one.created, one.staged)
            )
        master_key_id = self._master_key_id()
        master = self._keys.open(master_key_id)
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
                [
                    (
                        one.version_id,
                        master_key_id,
                        master.wrap(one.version_id, one.staged.key),
                    )
                    for one in placed
                ],
            )
        # Last: if the database refuses a row, no file was moved.
        self.files.add(placed, size)

    def repair(self, size: int) -> None:
        """Remove the files of a killed writer whose records were not written.

        The caller is writing, and calls `files.settle` after its transaction. If it is
        killed before that, the next writer does this again. size is the number of
        records that the cell has.

        Raises RuntimeError if the cell had more records before the transaction of the
        killed one. The database is from an older backup then, and cannot tell which
        files are right.
        If it is from before the first content, nothing is removed, however many records
        it has now: `begin` refuses the directory then.
        """
        unfinished = self.files.unfinished()
        if unfinished is None or not self._has_begun():
            return
        documents, before = unfinished
        if size < before:
            message = f"the database has {size} records, and had {before} when a writer"
            raise RuntimeError(
                f"{message} was killed that changed {self.files.directory}: restore "
                "the two from the same backup"
            )
        numbers = self.numbers(documents)
        for document in documents:
            self.files.cut(document, numbers.get(document, 0))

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
        if row is None:
            return None
        body, document_id, number, master_key_id, wrapped = row
        record = read_record(body.encode("utf-8"))
        assert isinstance(record, Version | Event)
        assert isinstance(record.content, Embedded)
        id = None if master_key_id is None else str(master_key_id)
        return Kept(version_id, record.content, str(document_id), number, id, wrapped)

    def open(self, kept: Kept) -> BinaryIO:
        """Open a content to read its plain bytes. The caller is `in_use`.

        Opening and reading raise RuntimeError if the stored file or its key is
        damaged, and FileNotFoundError if the file is gone.
        """
        if kept.master_key_id is None or kept.wrapped is None:
            message = f"the content of Version {kept.version_id} was destroyed"
            raise RuntimeError(message)
        master = self._keys.open(kept.master_key_id)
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

        The caller is `alone` and writing. tombstones is what `finish_destruction`
        gives back.
        """
        old = self._master_key_id()
        self._connection.execute(
            "DELETE FROM mekoria.content_key WHERE version_id = ANY(%s)",
            [[UUID(id) for id in version_ids]],
        )
        new = self._keys.create()
        try:
            self._change_master_key(old, new)
            self._connection.execute(
                "INSERT INTO mekoria.destruction (tombstones) VALUES (%s)", [tombstones]
            )
        except BaseException:
            # The transaction is not committed, so no row names the new key. If the
            # process is killed here, the next destruction removes it.
            self._keys.destroy(new)
            raise

    def _change_master_key(self, old: str, new: str) -> None:
        before, after = self._keys.open(old), self._keys.open(new)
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
        self._connection.execute(
            "UPDATE mekoria.content_store SET master_key_id = %s", [new]
        )

    def finish_destruction(self) -> str | None:
        """Destroy the old master key of a destruction that was begun.

        Returns the Tombstones to write in this transaction, or None if none was begun.
        This can be done again if it was interrupted.
        """
        row = self._connection.execute(
            "SELECT tombstones FROM mekoria.destruction"
        ).fetchone()
        if row is None:
            return None
        [tombstones] = row
        new = self._master_key_id()
        # The old key can be gone already. But if the new one is not there, this is not
        # the directory of the keys, and the old one can still be in another.
        self._keys.open(new)
        self.files.save_keys(
            new, (key for page in self._wrapped_keys() for key in page)
        )
        self._keys.destroy_others(new)
        self._connection.execute("DELETE FROM mekoria.destruction")
        return tombstones

    def _master_key_id(self) -> str:
        row = self._connection.execute(
            "SELECT master_key_id FROM mekoria.content_store"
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
