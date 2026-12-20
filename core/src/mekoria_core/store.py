"""The records of one cell in PostgreSQL.

Sections named here are those of the spec, in `spec/spec.md`.
"""

import json
import os
import socket
import time
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import dataclass, replace
from functools import wraps
from importlib.resources import files
from pathlib import Path
from typing import Any, BinaryIO, Concatenate, LiteralString, Self
from uuid import UUID

import psycopg
from psycopg import IsolationLevel, sql
from psycopg.pq import TransactionStatus

from mekoria import ids
from mekoria.errors import ContentUnavailable
from mekoria.export import (
    Checkpoint,
    ContentState,
    Export,
    Series,
    series_in,
    write_export,
)
from mekoria.export.series import Relabels
from mekoria.models import (
    Embedded,
    Event,
    Fingerprint,
    Labels,
    Policy,
    Record,
    Tombstone,
    Version,
    read_record,
)
from mekoria.rules import references, target_types
from mekoria.sdk import (
    Connector,
    Content,
    Draft,
    FoundVersion,
    Skipped,
    cursor_text,
    embedded_pointer,
    make_drafts,
    read_content,
)
from mekoria.tree import Piece, leaf_hash, roots, to_text
from mekoria.values import instant, sha512, timestamp
from mekoria_core.content import Placed, Staged
from mekoria_core.sealing import Damaged
from mekoria_core.vault import Vault

_TABLES_VERSION = 3
_WRITING = int.from_bytes(b"mekoria")
"""The key of the advisory lock that a transaction holds while it adds records or
chooses the cut point of an export."""
_UNIX_EPOCH = instant("1970-01-01T00:00:00Z")
_PAGE = 1000
"""How many records are read at a time."""
_BATCH = 200
"""How many records of a connector `run` collects before it writes them. It writes
them in one transaction, after the next Version."""


def _connect(conninfo: str, **options: Any) -> psycopg.Connection:
    # Other encodings do not keep every text: that of PostgreSQL for SJIS writes a
    # yen sign as a backslash. This goes before the settings of the environment, of
    # the database and of the role.
    return psycopg.connect(conninfo, client_encoding="UTF8", **options)


def _refuse_a_writer(connection: psycopg.Connection, role: str) -> None:
    """Raise ValueError if a role can change or remove a row of the tables that only
    grow: those of the records, of the exports and of the embedded Versions.

    It can if it has the permission, or if it can give the permission to itself, as
    an owner can, and before PostgreSQL 16 a role that can create roles. A trigger
    can leave out rows. A role that reaches the files or the programs of the
    server can become a superuser, as the manual of PostgreSQL says. And a role can
    do what those can that it is a member of: SET ROLE gives it their rights, also
    if it does not inherit them.
    """
    [(rights,)] = connection.execute(
        """
        SELECT string_agg(DISTINCT rolname, ', ' ORDER BY rolname)
        FROM pg_roles, (
            VALUES ('mekoria.record'), ('mekoria.export'), ('mekoria.content')
        ) AS grows (name)
        WHERE pg_has_role(%s::name, oid, 'MEMBER') AND (
            has_table_privilege(oid, name, 'UPDATE, DELETE, TRUNCATE, TRIGGER')
            OR has_any_column_privilege(oid, name, 'UPDATE')
            OR rolcreaterole
            OR rolname IN (
                'pg_execute_server_program',
                'pg_read_server_files',
                'pg_write_server_files'
            )
            OR oid IN (
                SELECT relowner FROM pg_class WHERE oid = name::regclass
                UNION ALL
                SELECT nspowner FROM pg_namespace WHERE nspname = 'mekoria'
                UNION ALL
                SELECT datdba FROM pg_database WHERE datname = current_database()
            )
        )
        """,
        [role],
    )
    if rights is not None:
        message = f"the role {role} can change or remove a record or an export's row"
        raise ValueError(f"{message}, with the rights of: {rights}")


def create_store(conninfo: str, *, app_role: str, cell_id: str | None = None) -> str:
    """Make the tables of a new cell in a database, and return the cell's id.

    conninfo is that of a role that can create a schema, and that then owns the
    tables. app_role is another role, which must exist: the one that `Store`
    connects with. It can read and add records, and cannot change or remove one.
    A new id is made if cell_id is None.

    Raises ValueError if cell_id is not a version 7 UUID, if the database does not
    store text as UTF-8, or if app_role could change or remove a record, as the
    owner of the tables or of the database could. Raises
    psycopg.errors.DuplicateSchema if the database has a cell already. Nothing is
    made then.
    """
    cell_id = ids.uuid7() if cell_id is None else cell_id
    if UUID(cell_id).version != 7 or str(UUID(cell_id)) != cell_id:
        raise ValueError(f"{cell_id} is not a version 7 UUID in its canonical form")
    connection = _connect(conninfo)
    try:
        encoding = connection.info.parameter_status("server_encoding")
        if encoding != "UTF8":
            raise ValueError(f"the database stores text as {encoding}, not as UTF8")
        tables = files("mekoria_core").joinpath("tables.sql").read_text("utf-8")
        connection.execute(tables.encode())
        connection.execute(
            "INSERT INTO mekoria.cell (id, tables_version) VALUES (%s, %s)",
            [cell_id, _TABLES_VERSION],
        )
        for permission in (
            "USAGE ON SCHEMA mekoria",
            "SELECT ON mekoria.cell",
            "SELECT, INSERT ON mekoria.record, mekoria.export, mekoria.content",
            "SELECT, INSERT, UPDATE ON mekoria.connector_cursor",
            "SELECT, INSERT, UPDATE (master_key_id) ON mekoria.content_store",
            "SELECT, INSERT, DELETE ON mekoria.content_key, mekoria.destruction",
        ):
            connection.execute(
                sql.SQL("GRANT {} TO {}").format(
                    sql.SQL(permission), sql.Identifier(app_role)
                )
            )
        _refuse_a_writer(connection, app_role)
        connection.commit()
    finally:
        # This undoes the transaction if it was not committed. A rollback could wait for
        # ever: see `_writing`.
        connection.close()
    return cell_id


@dataclass(frozen=True)
class RunResult:
    """What one run of a connector did."""

    written: int
    """How many records the run added."""
    skipped: tuple[Skipped, ...] = ()
    """The versions whose content could not be read. If there is one, the cursor
    was not saved, so the next `sync` gets the same cursor again."""


def _closing[**P, T](
    method: Callable[Concatenate[Store, P], T],
) -> Callable[Concatenate[Store, P], T]:
    """Let a method close its store when it ends, if `Store.close` was called meanwhile
    or if Ctrl-C or the like stops the method.

    An interrupt can come at any moment, also while a `with` statement begins or ends.
    What it would release then stays taken as long as the program keeps the exception,
    as an interactive Python does.
    """

    @wraps(method)
    def call(store: Store, *arguments: P.args, **options: P.kwargs) -> T:
        this = object()
        try:
            # First the note that a method runs, and then the look at `_is_ending`.
            # `close` does the same the other way round, so one of the two sees the
            # other, also if they run at the same time.
            store._running.add(this)
            if store._is_ending:
                raise psycopg.OperationalError("the connection is closed")
            result = method(store, *arguments, **options)
            store._running.discard(this)
        except BaseException as error:
            store._running.discard(this)
            if not isinstance(error, Exception):
                store._is_ending = True
            elif store._is_ending and not store._running:
                # The driver can say that the server has closed the connection.
                error.add_note("The store was closed, before this or meanwhile.")
            raise
        finally:
            if store._is_ending:
                store.close()
        return result

    return call


class Store:
    """The records of one cell, in a database that `create_store` prepared.

    The store gives each record its `seq`, with no gap, also if several stores
    write to the database at the same time. It refuses a record that breaks a rule
    of the spec.

    It can keep the content of Versions too, each encrypted with a key of its own.
    `run` copies the content of the new Versions that you choose, `embed` that of an
    older one, and `destroy` destroys it.

    A store has one connection. Use it in one thread at a time and in the process that
    opened it, and close it, or use it in a `with` statement. A store that is closed
    raises psycopg.OperationalError. Only `close` can be called at any time.

    A method that ends with KeyboardInterrupt or the like closes the store, so open a
    new one then. The method can have done its work before that.
    """

    cell_id: str

    def __init__(
        self,
        conninfo: str,
        *,
        content: str | os.PathLike | None = None,
        keys: str | os.PathLike | None = None,
    ) -> None:
        """Connect as the role that `create_store` gave the permissions to.

        content is the directory of the encrypted contents, and keys is that of the
        master key, which decrypts the keys of the contents. Give both or none. They
        are made if the cell has kept no content before. From then on, a store that is
        opened without them can read the records, and cannot write.

        Without the master key, nobody can read the contents, so keep a copy of it. But
        `destroy` destroys the contents only if it has every copy of the old master key.
        So let no backup and no snapshot of a disk have the directory keys, and replace
        your copy after each destruction.

        Raises ValueError if the tables are of another version, or if the role could
        change or remove a record. These are refused: a superuser; the owner of the
        tables, of their schema or of the database; a role that can create roles;
        one with the permission UPDATE, DELETE, TRUNCATE or TRIGGER on the records, on
        the list of exports or on that of the embedded Versions;
        `pg_execute_server_program`, `pg_read_server_files` and
        `pg_write_server_files`; and a member of one of these. Also raises ValueError
        if one of the two directories is in the other, if content is not the directory
        that the cell uses, or if it has content and the database is from an older
        backup that has none; and RuntimeError if keys does not have the master key.
        """
        if (content is None) != (keys is None):
            raise ValueError("give both content and keys, or none of them")
        self._process = os.getpid()
        self._running: set[object] = set()
        """One object for each method that runs now: see `_closing`."""
        self._is_ending = False
        self._vault: Vault | None = None
        self._connection = _connect(conninfo, autocommit=True)
        # With another level, a transaction that waited for the lock would not see
        # the records that the one before it added.
        self._connection.isolation_level = IsolationLevel.READ_COMMITTED
        try:
            # Otherwise PostgreSQL can make a plan while the table is small, which
            # reads all of it, and keep that plan while the table grows.
            self._connection.execute("SET plan_cache_mode = force_custom_plan")
            # With `off`, a power loss can undo a transaction that has ended. The old
            # master key can be destroyed by then, and the new one not in the tables.
            self._connection.execute(
                """
                SELECT set_config('synchronous_commit', 'on', false)
                WHERE current_setting('synchronous_commit') = 'off'
                """
            )
            self.cell_id = self._open()
            if content is not None and keys is not None:
                directories = Path(content).absolute(), Path(keys).absolute()
                self._vault = Vault(self._connection, self.cell_id, *directories)
                if not self._vault.is_begun():
                    directory_id = self._vault.files.create(self.cell_id)
                    with self._writing():
                        self._vault.begin(directory_id)
        except BaseException:
            self.close()
            raise

    def _open(self) -> str:
        cell_id, tables_version = self._one(
            "SELECT id, tables_version FROM mekoria.cell"
        )
        if tables_version != _TABLES_VERSION:
            message = f"the tables have version {tables_version}, not {_TABLES_VERSION}"
            raise ValueError(message)
        # The role that logged in, which the connection can take again if a setting
        # gave it another one.
        [role] = self._one("SELECT session_user")
        _refuse_a_writer(self._connection, role)
        return str(cell_id)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *error: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the connection, which undoes a transaction that is still open, and
        release the locks. This can be done again.

        Another method can be running: in another thread, or in this one if a handler
        of a signal calls this, or something that the method calls. The method still
        needs its locks then, so this ends its conversation with the database only. The
        method raises psycopg.OperationalError when it needs the database again, and
        closes the store when it ends. That can be after this returns, for example if
        the method waits for the source of a connector, or for the lock of the files
        that another store has.

        In a child process made with fork, this does nothing: the connection and the
        locks are those of the parent.

        Raises OSError if another method runs and the process has no free descriptor.
        The method can go on waiting for the database then, so call this again.
        """
        if os.getpid() != self._process:
            return
        self._is_ending = True
        if self._running:
            self._hang_up()
            return
        self._connection.close()
        if self._vault is not None:
            self._vault.files.close()

    def _hang_up(self) -> None:
        """End the conversation with the server, also if a method waits for an answer.

        The driver must not close its socket during such a wait. The next connection can
        get the same number for its own, and the two would mix up their answers.
        """
        # If the method closes the connection meanwhile, the number of its socket is
        # free, or that of another file already.
        try:
            copy = os.dup(self._connection.fileno())
        except psycopg.Error, OSError:
            if self._connection.closed:
                return
            raise
        try:
            line = socket.socket(fileno=copy)
        except OSError:
            os.close(copy)
            return
        with line, suppress(OSError):
            if not self._connection.closed:
                line.shutdown(socket.SHUT_RDWR)

    def _one(self, query: LiteralString) -> tuple[Any, ...]:
        row = self._connection.execute(query).fetchone()
        if row is None:
            raise ValueError("the database has no cell")
        return row

    @_closing
    def size(self) -> int:
        """Return the number of records of the cell."""
        [size] = self._one("SELECT coalesce(max(seq) + 1, 0) FROM mekoria.record")
        return size

    def records(self, start: int = 0, stop: int | None = None) -> Iterator[Record]:
        """Yield the records from position start up to stop, in the order of `seq`.

        Without stop, these are the records that the cell has when the first one
        is asked for. Records can be added meanwhile, also with this store. This reads
        up to 1,000 of them at a time, and Ctrl-C between two reads leaves the store
        open.

        Raises ValueError if start is negative.
        """
        if start < 0:
            raise ValueError(f"start is {start}, and the first position is 0")
        stop = self.size() if stop is None else stop
        for [body] in self._rows("SELECT body FROM mekoria.record", start, stop):
            yield read_record(body.encode("utf-8"))

    def _rows(
        self, query: LiteralString, start: int, stop: int
    ) -> Iterator[tuple[Any, ...]]:
        """Yield what a query gives for the records from start up to stop."""
        while start < stop and (rows := self._page(query, start, stop)):
            yield from rows
            start += len(rows)

    @_closing
    def _page(
        self, query: LiteralString, start: int, stop: int
    ) -> list[tuple[Any, ...]]:
        return self._connection.execute(
            query + " WHERE seq >= %s AND seq < %s ORDER BY seq LIMIT %s",
            [start, stop, _PAGE],
        ).fetchall()

    @contextmanager
    def _writing(self) -> Generator[int]:
        """Work in a transaction, and let no other store write until it ends. Yield
        the number of records that the cell had before the transaction.

        It waits here, so what it reads then has all that the others have written. If
        a store was killed while it wrote or destroyed a content, this first finishes
        that (section 7.3). The transaction can have Tombstones because of that, before
        the caller adds a record.

        No transaction may stay open after this. All that the store did next would be
        in it, and be undone when the store closes, while the old master key of a
        destruction stays destroyed.
        """
        if self._is_ending or not self._is_idle():
            # Do not wait for the lock of the files: if a transaction is still open, who
            # has the lock can wait for it. It can also be that of another thread, which
            # must not lose its connection while it waits for an answer.
            self.close()
            message = "the connection is closed: open the store again"
            raise psycopg.OperationalError(message)
        vault = self._vault
        with vault.files.locked() if vault else nullcontext():
            is_begun = False
            try:
                with self._connection.transaction():
                    is_begun = True
                    try:
                        self._connection.execute(
                            "SELECT pg_advisory_xact_lock(%s)", [_WRITING]
                        )
                        size = self.size()
                        self._finish(size)
                        yield size
                    except BaseException as error:
                        if not isinstance(error, Exception):
                            # If the interrupt came when the driver had just taken its
                            # own lock, a rollback would wait for that for ever.
                            self._connection.close()
                        raise
            finally:
                # The driver can report an interrupt as an error of its own. Then the
                # transaction can still be open. Or if it did not begin, the driver can
                # have a wrong count of them, and refuse each later one.
                if not is_begun or not self._is_idle():
                    self._connection.close()
            if not self._is_idle():
                # If the connection was closed before the commit, the driver leaves the
                # transaction without an error.
                message = "the connection is closed: the last write may have failed"
                raise psycopg.OperationalError(message)
            if vault:
                vault.files.settle()

    def _is_idle(self) -> bool:
        """Tell whether the connection works, and has no transaction or query now."""
        return self._connection.info.transaction_status == TransactionStatus.IDLE

    def _finish(self, size: int) -> None:
        """Finish what a store that was killed has begun with the content. size is the
        number of records that the cell has."""
        if self._vault is None:
            [keeps] = self._one("SELECT EXISTS (SELECT FROM mekoria.content_store)")
            if keeps:
                message = "the cell keeps content: open the store with its directories"
                raise ValueError(f"{message}, content and keys, to write")
            return
        self._vault.repair(size)
        begun = self._vault.finish_destruction()
        if begun is not None:
            text, not_before = begun
            seq, now = self._next()
            recorded_at = timestamp(max(now, not_before))
            self._insert(
                [
                    Draft(Tombstone, one["id"], one["fields"]).write(
                        cell_id=self.cell_id, recorded_at=recorded_at, seq=seq + number
                    )
                    for number, one in enumerate(json.loads(text))
                ]
            )

    def _kept_content(self) -> Vault:
        if self._vault is None:
            message = "the store was opened without the directories of the content"
            raise ValueError(message)
        return self._vault

    @_closing
    def append(self, drafts: Iterable[Draft]) -> list[Record]:
        """Write records, and return those that were added.

        Either all of them are written or none. They get the next positions of the
        record tree, in the order given, and the same `recorded_at`: the time now. If
        the clock went back, it is that of the last record, or one nanosecond after
        the last export.

        A draft with the id of a record that the cell has is left out, whatever
        else it says. So the same drafts can be given again, for example if the
        connection was lost and it is not known whether they were written.

        Raises ValueError if a record breaks a rule of the spec, or if it embeds or
        destroys content, which `run`, `embed` and `destroy` do; LimitReached if a
        reader with the default limits could not read it; and RuntimeError if the
        database left one out, as a trigger can make it do, or if a store was killed
        while it kept content and the database is from an older backup than that.
        """
        return self._append(drafts, {})

    def _append(
        self, drafts: Iterable[Draft], staged: Mapping[str, Staged]
    ) -> list[Record]:
        """Write records, and put the contents of those that embed a Version into the
        content store.

        staged has these contents by the id of the Version. The number of the OCFL
        version in a draft's pointer is replaced by the right one, which is not known
        before no other store can write.
        """
        drafts = list(drafts)
        wanted = [UUID(draft.id) for draft in drafts]
        with self._writing() as size:
            seq, now = self._next()
            recorded_at = timestamp(now)
            held = self._types(wanted)
            number = self._numbering(drafts, staged)
            records = []
            for draft in drafts:
                if draft.id in held:
                    name = draft.model.model_fields["type"].default
                    if held[draft.id] != name:
                        message = f"{draft.id} is the id of a {held[draft.id]}"
                        raise ValueError(f"{message}, and cannot be that of a {name}")
                    continue
                record = number(draft).write(
                    cell_id=self.cell_id, recorded_at=recorded_at, seq=seq
                )
                held[record.id] = record.type
                records.append(record)
                seq += 1
            self._check(records)
            placed = []
            for record in records:
                target, pointer = _embedded(record)
                if isinstance(record, Tombstone) or (pointer and target not in staged):
                    message = "only run, embed and destroy change the content"
                    raise ValueError(f"{record.type} {record.id}: {message}")
                if pointer:
                    one = Placed(
                        document=pointer.document_id,
                        number=int(pointer.version.removeprefix("v")),
                        version_id=target,
                        path=pointer.path,
                        created=record.recorded_at,
                        staged=staged[target],
                    )
                    placed.append((record.seq, one))
            self._insert(records)
            if placed:
                self._kept_content().add(placed, size)
        return records

    def _numbering(
        self, drafts: list[Draft], staged: Mapping[str, Staged]
    ) -> Callable[[Draft], Draft]:
        """Return a function that gives the pointer of a draft its OCFL version: the
        next one of the Document. Call it for each draft that is written, in order."""

        def staged_pointer(draft: Draft) -> Embedded | None:
            pointer = draft.fields.get("content")
            target = draft.fields.get("target_id", draft.id)
            is_staged = isinstance(pointer, Embedded) and target in staged
            return pointer if is_staged else None

        documents = {one.document_id for one in map(staged_pointer, drafts) if one}
        last = self._kept_content().numbers(documents) if documents else {}

        def number(draft: Draft) -> Draft:
            pointer = staged_pointer(draft)
            if pointer is None:
                return draft
            last[pointer.document_id] = last.get(pointer.document_id, 0) + 1
            version = f"v{last[pointer.document_id]}"
            pointer = pointer.model_copy(update={"version": version})
            return replace(draft, fields={**draft.fields, "content": pointer})

        return number

    def _next(self) -> tuple[int, int]:
        """Return the position of the next record, and the time of what is written
        now, in nanoseconds since 1970.

        That is the time of the clock. If the clock went back, it is not earlier than
        the last record, and later than the last export (section 3.5).
        """
        now = time.time_ns()
        row = self._connection.execute(
            """
            SELECT seq, body, (SELECT max(created_ns) FROM mekoria.export)
            FROM mekoria.record ORDER BY seq DESC LIMIT 1
            """
        ).fetchone()
        if row is None:
            return 0, now
        seq, body, cut = row
        now = max(now, instant(json.loads(body)["recorded_at"]) - _UNIX_EPOCH)
        return seq + 1, now if cut is None else max(now, cut + 1)

    def _types(self, wanted: Iterable[UUID]) -> dict[str, str]:
        """Return the type of each record that the cell has, by its id."""
        rows = self._connection.execute(
            "SELECT id, type FROM mekoria.record WHERE id = ANY(%s)", [list(wanted)]
        )
        return {str(id): type for id, type in rows}

    def _check(self, records: list[Record]) -> None:
        """Raise ValueError if a record breaks a rule that needs other records.

        The models check those that need one record only.
        """
        bodies = [record.to_dict() for record in records]
        named = {target for body in bodies for _, target in references(body)}
        types = self._types(map(UUID, named))
        for record, body in zip(records, bodies, strict=True):
            place = f"{record.type} {record.id}"
            for path, target in references(body):
                # In the order of the records, so types has those before this one.
                if target not in types:
                    message = f"{path} names {target}, and no record before it has"
                    raise ValueError(f"{place}: {message} this id")
                if types[target] not in target_types(body, path):
                    message = f"{path} names a record of type {types[target]}"
                    raise ValueError(f"{place}: {message}")
            if "hold" in body.get("changes", {}).get("set", {}):
                if types[body["target_id"]] not in ("version", "document"):
                    message = "only a Version or a Document can have a hold"
                    raise ValueError(f"{place}: {message}")
            types[record.id] = record.type

    def _insert(self, records: list[Record]) -> None:
        rows = []
        for record in records:
            body = record.to_json()
            # The records are read again with these limits.
            read_record(body.encode("utf-8"))
            leaf = leaf_hash(record.to_dict())
            target = record.target_id if isinstance(record, Event | Tombstone) else None
            rows.append((record.seq, record.id, record.type, body, leaf, target))
        with self._connection.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO mekoria.record (seq, id, type, body, leaf_hash, target_id)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                rows,
            )
            if rows and cursor.rowcount != len(rows):
                message = f"the database added {cursor.rowcount} of {len(rows)} records"
                raise RuntimeError(message)

    @_closing
    def run(
        self,
        connector: Connector,
        *,
        keeps: Callable[[FoundVersion], bool] | None = None,
    ) -> RunResult:
        """Read the source of a connector once, and write what is new.

        keeps is asked for each new version whether the cell copies its content. The
        others have the digest of their content only, and so have all of them without
        keeps. `embed` can copy the content later, if the source still has it.

        `connector.run` writes the same records into a directory, with two
        differences. It copies the content of every version. And here, the records are
        written in batches, and each batch has its own `recorded_at`.

        The content of a new version is read once. A run that fails keeps the batches
        that it has written. A new Document is always in one batch with its first
        Version, whose `occurred_at` it has. The cursor is saved after the last
        batch, and only if no version was skipped: otherwise the next run gets the
        same cursor again.

        Raises what the connector and keeps raise; TypeError if `sync` returns
        something else than `FoundVersion` objects, or a cursor that is not a JSON
        value; ValueError if keeps is given and the store was opened without the
        directories of the content; what `append` raises; and RuntimeError if an object
        of the content does not have the versions that the records name.
        """
        vault = None if keeps is None else self._kept_content()
        staged: dict[str, Staged] = {}
        """The contents of the batch, by the id of the Version."""

        def keep(
            one: FoundVersion, document: str, version: str
        ) -> Embedded | Fingerprint | OSError:
            if vault is None or keeps is None or not keeps(one):
                digest = read_content(one.content)
                is_error = isinstance(digest, OSError)
                return digest if is_error else Fingerprint(digest=digest)
            content = vault.files.stage(one.content)
            if isinstance(content, OSError):
                return content
            staged[version] = content
            # The right number is not known before the record is written.
            return embedded_pointer(document, 1, one.filename, content.digest)

        def write(batch: list[Draft]) -> int:
            written = self._append(batch, staged)
            discard()
            return len(written)

        def discard() -> None:
            """Remove what was not written, as another store had written it before."""
            while staged:
                _, content = staged.popitem()
                if vault is not None:
                    vault.files.discard(content)

        source = ids.source_id(self.cell_id, connector.kind, connector.account)
        found, cursor = connector.sync(self._cursor(source))
        text = cursor_text(cursor)
        drafts = make_drafts(connector, source, found, holds=self._holds, keep=keep)
        written, batch, skipped = 0, [], []
        try:
            for one in drafts:
                if isinstance(one, Skipped):
                    skipped.append(one)
                    continue
                batch.append(one)
                if len(batch) >= _BATCH and one.model is Version:
                    written += write(batch)
                    batch = []
            written += write(batch)
        finally:
            discard()
        if not skipped:
            self._connection.execute(
                """
                INSERT INTO mekoria.connector_cursor (source_id, value) VALUES (%s, %s)
                ON CONFLICT (source_id) DO UPDATE SET value = excluded.value
                """,
                [source, text],
            )
        return RunResult(written, tuple(skipped))

    def _holds(self, id: str) -> bool:
        return bool(self._types([UUID(id)]))

    def _cursor(self, source_id: str) -> Any:
        row = self._connection.execute(
            "SELECT value FROM mekoria.connector_cursor WHERE source_id = %s",
            [source_id],
        ).fetchone()
        return None if row is None else json.loads(row[0])

    @_closing
    def embed(
        self, version_id: str, content: Content, *, actor_id: str
    ) -> Event | None:
        """Copy the content of a Version whose digest the cell has only, and write the
        `embedded` Event (section 4.5). Return it, or None if the cell has the content.

        content is what a `FoundVersion` has. actor_id is the Person who asked for
        the copy, or the one who is responsible for the rule that did.

        Raises ValueError if the cell has no Version with this id, if its content was
        destroyed, if content does not have its digest, or if the store was opened
        without the directories of the content; the OSError of reading content; and what
        `run` raises when it writes.
        """
        vault = self._kept_content()
        version = self._version(version_id)
        kept = vault.find(version_id)
        if kept is not None:
            if kept.is_destroyed:
                raise ValueError(f"the content of Version {version_id} was destroyed")
            return None
        staged = vault.files.stage(content)
        if isinstance(staged, OSError):
            raise staged
        try:
            if staged.digest != version.content.digest:
                message = f"these are not the bytes of Version {version_id}"
                raise ValueError(f"{message}: their digest is {staged.digest}")
            pointer = embedded_pointer(
                version.document_id, 1, version.filename, staged.digest
            )
            fields = {
                "action": "embedded",
                "actor_id": actor_id,
                "target_id": version_id,
                "content": pointer,
            }
            draft = Draft(Event, ids.embedded_id(self.cell_id, version_id), fields)
            written = self._append([draft], {version_id: staged})
        finally:
            vault.files.discard(staged)
        # None if another store has embedded it meanwhile.
        return next((one for one in written if isinstance(one, Event)), None)

    @_closing
    def read_content(self, version_id: str) -> bytes:
        """Return the content of a Version, after a check of its digest.

        Raises ContentUnavailable if the cell does not have the right bytes: its
        `state` says why (section 6.6). Raises ValueError if the cell has no Version
        with this id, or if the store was opened without the directories of the content.
        """
        vault = self._kept_content()
        version = self._version(version_id)
        with vault.in_use():
            kept = vault.find(version_id)
            if kept is None:
                is_fingerprint = isinstance(version.content, Fingerprint)
                state = (
                    ContentState.FINGERPRINT
                    if is_fingerprint
                    else ContentState.EXTERNAL
                )
                raise ContentUnavailable(version, state)
            if kept.is_destroyed:
                raise ContentUnavailable(version, ContentState.DESTROYED)
            try:
                with vault.open(kept) as file:
                    data = file.read()
            except FileNotFoundError:
                raise ContentUnavailable(version, ContentState.MISSING) from None
            except Damaged as error:
                raise ContentUnavailable(version, ContentState.CORRUPT) from error
        if sha512(data) != kept.pointer.digest:
            raise ContentUnavailable(version, ContentState.CORRUPT)
        return data

    @_closing
    def destroy(
        self, version_ids: Iterable[str], *, actor_id: str, policy: Policy
    ) -> list[Tombstone]:
        """Destroy the content of Versions, and return their Tombstones (section 4.8).

        The cell destroys the key of each content, and all its copies, and keeps the
        encrypted bytes, which nobody can read then. An export that has the content
        still has it.

        actor_id is the Person who ordered this, or the one who is responsible for the
        policy. With a policy of the kind `retention`, each Version needs a `retention`
        label with the policy's reference, and its `delete_after` must be over.

        This writes the keys of all the other contents again, so destroy many at once
        if you can. On a laptop, 1,000,000 of them took 9 seconds. It waits for the
        exports with content that are being written, and other stores wait for it.

        If the process is killed, either nothing is destroyed, or the next store that
        writes finishes it.

        Raises ValueError if one of these rules is broken, if a Version or its Document
        has a hold, or if the cell does not have the content of a Version; and
        RuntimeError if the stored key of another content is damaged, as it cannot be
        written again. Nothing is destroyed then.
        """
        vault = self._kept_content()
        targets = list(dict.fromkeys(version_ids))
        if not targets:
            return []
        fields = {"method": "key_deleted", "actor_id": actor_id, "policy": policy}
        drafts = []
        for target in targets:
            # Section 3.1: a retention job is software, and a person asks for the other.
            is_retention = policy.kind == "retention"
            id = (
                ids.tombstone_id(self.cell_id, "key_deleted", target)
                if is_retention
                else ids.uuid7()
            )
            drafts.append(Draft(Tombstone, id, {**fields, "target_id": target}))
        with vault.alone():
            # If a destruction was begun before, this writes its Tombstones. An error
            # below must not undo that, such as that this content is destroyed already.
            with self._writing():
                pass
            with self._writing():
                seq, now = self._next()
                # If the clock was wrong once, the last record can be in the future,
                # and `now` too. That does not end a retention.
                clock = min(now, time.time_ns())
                for target in targets:
                    self._check_destruction(vault, target, policy, clock)
                # What can be wrong with a Tombstone must show before the keys are gone.
                tombstones = [
                    draft.write(
                        cell_id=self.cell_id,
                        recorded_at=timestamp(now),
                        seq=seq + number,
                    )
                    for number, draft in enumerate(drafts)
                ]
                self._check(tombstones)
                for tombstone in tombstones:
                    read_record(tombstone.to_json().encode("utf-8"))
                text = json.dumps(
                    [
                        {
                            "id": draft.id,
                            "fields": {**draft.fields, "policy": policy.to_dict()},
                        }
                        for draft in drafts
                    ]
                )
                vault.begin_destruction(targets, text, now)
            # A store that writes finishes what was begun before, and so does this one.
            with self._writing():
                pass
        found = [self._record(draft.id) for draft in drafts]
        return [one for one in found if isinstance(one, Tombstone)]

    def _check_destruction(
        self, vault: Vault, version_id: str, policy: Policy, now: int
    ) -> None:
        """Raise ValueError if section 4.8 does not allow to destroy a content now."""
        version = self._version(version_id)
        name = f"the content of Version {version_id}"
        kept = vault.find(version_id)
        if kept is None:
            raise ValueError(f"the cell does not have {name}")
        if kept.is_destroyed:
            raise ValueError(f"{name} was destroyed before")
        document = self._record(version.document_id)
        assert document is not None, "a Version names its Document"
        labels = self._labels(version)
        for record, found in ((version, labels), (document, self._labels(document))):
            if found.hold:
                message = f"{record.type} {record.id} has a hold"
                raise ValueError(f"{name} stays: {message}, {found.hold[0]}")
        if policy.kind == "retention":
            retention = labels.retention
            if retention is None or retention.policy != policy.reference:
                label = "no retention label" if retention is None else retention.policy
                message = f"the policy is {policy.reference}, and the Version has"
                raise ValueError(f"{name} stays: {message} {label}")
            after = retention.delete_after
            if after is not None and instant(after) - _UNIX_EPOCH > now:
                raise ValueError(f"{name} stays: its retention ends at {after}")

    def _record(self, id: str) -> Record | None:
        row = self._connection.execute(
            "SELECT body FROM mekoria.record WHERE id = %s", [id]
        ).fetchone()
        return None if row is None else read_record(row[0].encode("utf-8"))

    def _version(self, id: str) -> Version:
        record = self._record(id)
        if not isinstance(record, Version):
            raise ValueError(f"the cell has no Version {id}")
        return record

    def _labels(self, record: Record) -> Labels:
        """Return the effective labels of a record (section 3.4)."""
        rows = self._connection.execute(
            """
            SELECT body FROM mekoria.record
            WHERE target_id = %s AND type = 'event' ORDER BY seq
            """,
            [record.id],
        )
        relabels = Relabels()
        for [body] in rows:
            event = read_record(body.encode("utf-8"))
            if isinstance(event, Event) and event.changes:
                relabels.add(event.target_id, event.changes.to_dict())
        return relabels.labels(record)

    @_closing
    def export(
        self,
        directory: str | os.PathLike,
        *,
        content: bool | None = None,
        check: bool = True,
    ) -> Export | None:
        """Write what is new as the next export of the series in a directory, and
        return it, or None if nothing is new.

        directory holds the exports of one series, each in a directory of its own. It
        is made if it does not exist. The first export is a full one, and each later
        one is incremental and has the records that the cell wrote since the one
        before. So keep all of them there, or start a new series in another directory
        at any time.

        content says whether the exports have the content that the cell keeps. It is in
        the clear there. All the exports of a series have it or none has (section 6.3).
        If content is None, an export is like those before it, and the first one has the
        content if the store was opened with its directories.

        Other stores can write meanwhile. The export has the records that the cell has
        when this chooses its `created_at`, and every later record gets a later
        `recorded_at`. No store destroys a content while an export with content is
        written.

        check is that of `mekoria.export.write_export`: the new export is validated
        with all the earlier ones before it gets its name. This reads all of them, and
        takes about 3 kB of memory for each record, if the records are short. Without
        it, the memory is about 400 bytes for each new record, and 220 for each one of
        the export before. Both also hold up to 1,000 whole records at a time.

        One export at a time is written into a directory: see
        `mekoria.export.series_in`. If this raises an error, the directory has no new
        export.

        Raises BlockingIOError if another one is written there; ValueError if the last
        export in the directory is not one that this store wrote, if the hashes in
        the store no longer give its root, if content is not what the series has, or if
        the store was opened without the directories of the content and needs them;
        RuntimeError if a new record does not have the hash that was saved with it, if a
        stored content or its key is damaged, or if the database did not add the row of
        the export; FileNotFoundError if a stored content is gone; and what `series_in`
        and `write_export` raise.

        So this finds damage to the records, but not a change by someone who can also
        change the saved hashes. It does not look at the records of earlier exports.
        """
        directory = Path(directory).absolute()
        with series_in(directory) as series:
            has_content = self._vault is not None if content is None else content
            if series is not None:
                self._refuse_another_series(series)
                before = series.exports[-1].manifest.scope.content == "included"
                if content is not None and content != before:
                    has = "have" if before else "do not have"
                    raise ValueError(f"the exports in {directory} {has} the content")
                has_content = before
            vault = self._kept_content() if has_content else None
            start = 0 if series is None else series.next_seq
            export_id = ids.uuid7()
            # Until the files are written, no store destroys a content (section 7.3).
            with vault.in_use() if vault else nullcontext():
                with self._writing():
                    stop, now = self._next()
                    if start == stop:
                        return None
                    # Before the files are written: from now on, every record is later.
                    # If writing the files fails, this row names an export that is
                    # nowhere, which does no harm.
                    added = self._connection.execute(
                        """
                        INSERT INTO mekoria.export (id, created_ns, size)
                        VALUES (%s, %s, %s)
                        """,
                        [export_id, now, stop],
                    )
                    if added.rowcount != 1:
                        raise RuntimeError("the database did not add the export's row")
                return write_export(
                    directory / export_id,
                    self._intact(start, stop),
                    export_id=export_id,
                    cell_id=self.cell_id,
                    created_at=timestamp(now),
                    content=None if vault is None else self._open_content,
                    previous=series,
                    check=check,
                )

    def _open_content(self, version: Version) -> BinaryIO:
        vault = self._kept_content()
        kept = vault.find(version.id)
        if kept is None:
            # Its pointer record is in the export.
            message = "the tables do not have its content"
            raise RuntimeError(f"Version {version.id} is embedded, and {message}")
        return vault.open(kept)

    def _refuse_another_series(self, series: Series) -> None:
        """Raise ValueError if this store did not write the last export of a series.

        The root of an export depends on the hash of every record before it, so this
        compares the saved hashes of all of them. It does not read the records.
        """
        last = series.exports[-1]
        if series.cell_id != self.cell_id:
            message = f"it is an export of cell {series.cell_id}, not {self.cell_id}"
            raise ValueError(f"{last.path}: {message}")
        row = self._connection.execute(
            "SELECT created_ns, size FROM mekoria.export WHERE id = %s",
            [last.manifest.export_id],
        ).fetchone()
        if row is None:
            raise ValueError(f"{last.path}: this store did not write this export")
        created_ns, size = row
        leaves = self._rows("SELECT seq, leaf_hash FROM mekoria.record", 0, size)
        root = roots((Piece(seq, 1, hash) for seq, hash in leaves), {size}).get(size)
        # There is no root if the store now has fewer records than the export.
        if root is None or last.manifest.checkpoint() != Checkpoint(
            cell_id=self.cell_id,
            created_at=timestamp(created_ns),
            size=size,
            root=to_text(root),
        ):
            message = "it is not as this store wrote it, or the store has changed"
            raise ValueError(f"{last.path}: {message}")

    def _intact(self, start: int, stop: int) -> Iterator[Record]:
        """Yield records, and raise RuntimeError if one does not have the hash that
        was saved with it."""
        query = "SELECT seq, body, leaf_hash FROM mekoria.record"
        for seq, body, saved in self._rows(query, start, stop):
            message = f"the record at position {seq} is not the one that was written"
            try:
                record = read_record(body.encode("utf-8"))
            except ValueError as error:
                raise RuntimeError(f"{message}: {error}") from error
            if leaf_hash(record.to_dict()) != saved:
                raise RuntimeError(f"{message}: its hash is not the one saved with it")
            yield record


def _embedded(record: Record) -> tuple[str, Embedded | None]:
    """Return the id of the Version that a record embeds, and the pointer. The pointer
    is None if the record embeds none."""
    if isinstance(record, Version | Event) and isinstance(record.content, Embedded):
        is_version = isinstance(record, Version)
        return record.id if is_version else record.target_id, record.content
    return record.id, None
