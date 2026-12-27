"""The records of one cell in PostgreSQL.

Sections named here are those of the spec, in `spec/spec.md`.
"""

import json
import os
import socket
import time
from collections.abc import (
    Callable,
    Generator,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import dataclass
from datetime import timedelta
from functools import wraps
from importlib.resources import files
from pathlib import Path
from typing import Any, BinaryIO, Concatenate, LiteralString, Self
from uuid import UUID

import psycopg
from psycopg import IsolationLevel, sql
from psycopg.pq import TransactionStatus

from mekoria import ids
from mekoria.export import (
    Checkpoint,
    Export,
    RecordFilter,
    Series,
    series_in,
    write_export,
)
from mekoria.labels import Relabels
from mekoria.models import (
    AccessEntry,
    Document,
    Embedded,
    Event,
    Fingerprint,
    Labels,
    Person,
    Policy,
    Record,
    Tombstone,
    Version,
    read_record,
)
from mekoria.rules import (
    broken_destruction,
    broken_labels,
    references,
    target_types,
)
from mekoria.sdk import (
    Connector,
    Content,
    Draft,
    FoundVersion,
    Skipped,
    cursor_text,
    make_drafts,
    read_content,
)
from mekoria.tree import Piece, from_text, leaf_hash, roots, to_text
from mekoria.values import timestamp
from mekoria_core.content import Staged
from mekoria_core.vault import NewContent, Vault, holding

_TABLES_VERSION = 8
_SHOWN = ("display_name", "identifiers")
"""The fields of a Person that a reader sees, if a record that they see names the
Person."""
_SECURED = ("record", "content", "content_key")
"""The tables with row-level security: what a reader sees of them depends on who
reads."""
_READABLE = ("cell", "content_store", *_SECURED)
"""The tables that a reader may read."""
_NOW_NS = "SELECT (extract(epoch FROM statement_timestamp()) * 1000000000)::bigint"
"""What the clock of the database says, in nanoseconds since 1970. The access lists
have its times, because the database compares them with its clock."""
_WRITING = int.from_bytes(b"mekoria")
"""The key of the advisory lock that a transaction holds while it adds records or
fixes the records that an export covers."""
_PAGE = 1000
"""How many records are read at a time."""
_BATCH = 200
"""How many records of a connector `run` collects before it writes them. It writes
them in one transaction, with all the records of the last version that it found."""
_PATIENCE = 2.0
"""For how many seconds `run` waits for another run of its Source to end. The server
can need a moment to see that a program was killed."""
_LONGEST_PRINCIPAL = 2000
"""How many bytes a principal of an access list can have. PostgreSQL refuses an entry
of an index that has over 2,704 bytes after it was compressed."""

type _Lists = Mapping[str, tuple[AccessEntry, ...] | None]
"""The access lists of Documents, by the ids of these, as their source gave them. It is
None if the source gave none."""


def _connect(conninfo: str, **options: Any) -> psycopg.Connection:
    # Other encodings do not keep every text: that of PostgreSQL for SJIS writes a
    # yen sign as a backslash. This goes before the settings of the environment, of
    # the database and of the role.
    connection = psycopg.connect(conninfo, client_encoding="UTF8", **options)
    try:
        # Another role can make an operator in a schema such as `public`. If its types
        # fit better, PostgreSQL takes it instead of its own, and it runs with the
        # rights of the role that is connected.
        connection.execute("SET search_path = pg_catalog, pg_temp")
    except BaseException:
        connection.close()
        raise
    return connection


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


def _add_reader(connection: psycopg.Connection, role: str) -> None:
    """Give a role what it needs to read as a person, and the policies that limit it."""
    reader = sql.Identifier(role)
    for permission in (
        "USAGE ON SCHEMA mekoria",
        "SELECT ON mekoria.cell, mekoria.content_store",
        "SELECT ON mekoria.record, mekoria.content, mekoria.content_key",
        "EXECUTE ON FUNCTION mekoria.may_read, mekoria.may_read_all",
        "EXECUTE ON FUNCTION mekoria.may_read_record, mekoria.people",
    ):
        connection.execute(
            sql.SQL("GRANT {} TO {}").format(sql.SQL(permission), reader)
        )
    named = "document_id, other_document_ids, mekoria.principals()"
    # A key is shown with its content, which this role sees with its own policy.
    has_content = "version_id IN (SELECT c.version_id FROM mekoria.content AS c)"
    for table, condition in (
        ("record", f"mekoria.may_read_record({named})"),
        ("content", "mekoria.may_read(document_id, mekoria.principals())"),
        ("content_key", has_content),
    ):
        connection.execute(
            sql.SQL("CREATE POLICY reader ON {} FOR SELECT TO {} USING ({})").format(
                sql.Identifier("mekoria", table), reader, sql.SQL(condition)
            )
        )


def _refuse_a_wide_reader(connection: psycopg.Connection, role: str) -> None:
    """Raise ValueError if a role can see more than the policy of the readers allows,
    or change what it allows.

    It can if row-level security is off for a table, if it is exempt from it, or if
    another policy applies to it, as that of the app does. It can if it may read
    another table of the cell, such as those of the access lists, or change any of
    them: TRUNCATE, REFERENCES and triggers pass by row-level security. It can if it
    may create objects in the schema, or owns one, or owns the schema or the database.
    A role that can replicate reads the files of the database. A role that reaches the
    files or the programs of the server, or that can create roles, can do all of that.
    And a role can do what those can that it is a member of.

    This does not find what the owner, or a superuser, opened to the role in another
    way: a view or a function that reads the tables with the rights of its owner, or a
    function of the server that reads files.
    """
    secured = [f"mekoria.{table}" for table in _SECURED]
    readable = [f"mekoria.{table}" for table in _READABLE]
    [(off,)] = connection.execute(
        """
        SELECT string_agg(oid::regclass::text, ', ' ORDER BY oid::regclass::text)
        FROM pg_class WHERE oid = ANY(%s::regclass[]) AND NOT relrowsecurity
        """,
        [secured],
    )
    if off is not None:
        raise ValueError(f"row-level security is off for {off}")
    [(rights,)] = connection.execute(
        """
        SELECT string_agg(DISTINCT rolname, ', ' ORDER BY rolname)
        FROM (
            SELECT oid, rolname, rolsuper, rolbypassrls, rolcreaterole, rolreplication
            FROM pg_roles
            -- A policy for PUBLIC names the role 0. The functions that tell what a
            -- role may do count what PUBLIC may do for every role.
            UNION ALL SELECT 0, 'PUBLIC', false, false, false, false
        ) AS roles
        WHERE CASE oid WHEN 0 THEN true
            ELSE pg_has_role(%(role)s::name, oid, 'MEMBER') END AND (
            rolsuper
            OR rolbypassrls
            OR rolcreaterole
            OR rolreplication
            OR rolname IN (
                'pg_execute_server_program',
                'pg_read_server_files',
                'pg_write_server_files'
            )
            OR oid IN (
                SELECT unnest(polroles) FROM pg_policy
                WHERE polrelid = ANY(%(secured)s::regclass[]) AND polname <> 'reader'
                UNION ALL
                SELECT relowner FROM pg_class
                WHERE relnamespace = 'mekoria'::regnamespace
                UNION ALL
                SELECT proowner FROM pg_proc
                WHERE pronamespace = 'mekoria'::regnamespace
                UNION ALL
                SELECT nspowner FROM pg_namespace WHERE nspname = 'mekoria'
                UNION ALL
                SELECT datdba FROM pg_database WHERE datname = current_database()
            )
            OR (oid <> 0 AND (
                has_schema_privilege(oid, 'mekoria', 'CREATE')
                OR EXISTS (
                    SELECT FROM pg_class AS t
                    WHERE t.relnamespace = 'mekoria'::regnamespace
                    AND t.relkind IN ('r', 'p', 'v', 'm', 'f')
                    AND (
                        has_table_privilege(
                            roles.oid,
                            t.oid,
                            'INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER'
                        )
                        OR has_any_column_privilege(
                            roles.oid, t.oid, 'INSERT, UPDATE, REFERENCES'
                        )
                        OR (
                            t.oid <> ALL(%(readable)s::regclass[])
                            AND has_any_column_privilege(roles.oid, t.oid, 'SELECT')
                        )
                    )
                )
            ))
        )
        """,
        {"secured": secured, "readable": readable, "role": role},
    )
    if rights is not None:
        message = f"the role {role} can see more than its policy allows"
        raise ValueError(f"{message}, with the rights of: {rights}")


def create_store(
    conninfo: str,
    *,
    app_role: str,
    reader_role: str | None = None,
    access_max_age: timedelta = timedelta(hours=24),
    cell_id: str | None = None,
) -> str:
    """Make the tables of a new cell in a database, and return the cell's id.

    conninfo is that of a role that can create a schema, and that then owns the
    tables. app_role is another role, which must exist: the one that `Store`
    connects with. It can read and add records, and cannot change or remove one.
    A new id is made if cell_id is None.

    reader_role is the role that `Reader` connects with, if there is one. Row-level
    security shows it a Document, its Versions, and the Events and Tombstones about
    them, also an Event about such an Event, only if the access list that the source
    gave last for the Document names the person who reads. An Edge that a person decided
    and a Decision with a stated reason are shown only to someone who sees every record
    that these name, apart from the Persons, and so are the Events about them. It shows
    no other record. A Document is hidden if its source gave no access list, or if no
    run of its Source has read all that the connector gave for longer than
    access_max_age.

    Raises ValueError if cell_id is not a version 7 UUID, if the database does not
    store text as UTF-8, if app_role could change or remove a record, as the
    owner of the tables or of the database could, if reader_role could see more
    than its policy allows, or if access_max_age is not positive. Raises
    psycopg.errors.DuplicateSchema if the database has a cell already. Nothing is
    made then.
    """
    cell_id = ids.uuid7() if cell_id is None else cell_id
    if UUID(cell_id).version != 7 or str(UUID(cell_id)) != cell_id:
        raise ValueError(f"{cell_id} is not a version 7 UUID in its canonical form")
    _make_tables(conninfo, cell_id, app_role, reader_role, access_max_age)
    return cell_id


def _make_tables(
    conninfo: str,
    cell_id: str,
    app_role: str,
    reader_role: str | None,
    access_max_age: timedelta,
    fill: Callable[[psycopg.Connection], None] = lambda connection: None,
) -> None:
    """Make the tables of a cell, as `create_store` says. fill gets the connection of
    their owner, and fills them in the same transaction.

    This is no context manager: if an interrupt came right before the block of its
    `with` statement, the transaction would stay open.
    """
    max_age_ns = access_max_age // timedelta(microseconds=1) * 1000
    if max_age_ns <= 0:
        raise ValueError(f"access_max_age is {access_max_age}, and must be positive")
    connection = _connect(conninfo)
    try:
        encoding = connection.info.parameter_status("server_encoding")
        if encoding != "UTF8":
            raise ValueError(f"the database stores text as {encoding}, not as UTF8")
        tables = files("mekoria_core").joinpath("tables.sql").read_text("utf-8")
        connection.execute(tables.encode())
        connection.execute(
            """
            INSERT INTO mekoria.cell (id, tables_version, access_max_age_ns)
            VALUES (%s, %s, %s)
            """,
            [cell_id, _TABLES_VERSION, max_age_ns],
        )
        app = sql.Identifier(app_role)
        for permission in (
            "USAGE ON SCHEMA mekoria",
            "SELECT ON mekoria.cell",
            "SELECT, INSERT ON mekoria.record, mekoria.export, mekoria.content",
            "SELECT, INSERT, UPDATE ON mekoria.connector_cursor",
            "SELECT, INSERT ON mekoria.content_store",
            "UPDATE (master_key_id, records_key) ON mekoria.content_store",
            "SELECT, INSERT, DELETE ON mekoria.content_key, mekoria.destruction",
            "SELECT, INSERT, UPDATE ON mekoria.access, mekoria.access_check",
            "SELECT, INSERT, DELETE ON mekoria.access_entry",
        ):
            connection.execute(
                sql.SQL("GRANT {} TO {}").format(sql.SQL(permission), app)
            )
        for table in _SECURED:
            connection.execute(
                sql.SQL("CREATE POLICY app ON {} TO {} USING (true)").format(
                    sql.Identifier("mekoria", table), app
                )
            )
        if reader_role is not None:
            _add_reader(connection, reader_role)
        _refuse_a_writer(connection, app_role)
        if reader_role is not None:
            _refuse_a_wide_reader(connection, reader_role)
        fill(connection)
        connection.commit()
    finally:
        # This undoes the transaction if it was not committed. A rollback could wait for
        # ever: see `_writing`.
        connection.close()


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
        backup that has none; and RuntimeError if keys does not have the master key, or
        if content is made ready for the cell and has records that the database lacks.
        """
        if (content is None) != (keys is None):
            raise ValueError("give both content and keys, or none of them")
        self._process = os.getpid()
        self._running: set[object] = set()
        """One object for each method that runs now: see `_closing`."""
        self._sources: set[str] = set()
        """The ids of the Sources that this store runs now: see `_only_run`."""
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
                    with self._writing() as size:
                        self._vault.begin(directory_id, size)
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

    def events(self, version_id: str) -> Iterator[Event]:
        """Yield what people did with the bytes of a Version: the Events about it and
        about every other Version with its digest, of any Source, in the order of `seq`.

        These are the Events that the cell has when the first one is asked for. This
        leaves out the `relabeled` and the `embedded` ones, which are about a record and
        not about its bytes, and those that are withdrawn when they are read. An Event
        whose target is a Document is not among them either. This reads up to 1,000
        Events at a time, as `records` does.

        It checks no access list. An Event shows that a copy of the file was sent or
        approved, also in a Source that a person may not see. So do not show a person
        what this yields: `Reader` shows them the Events that they may see.

        Raises ValueError if the cell has no Version with this id.
        """
        seqs = self._events_with(version_id)
        for start in range(0, len(seqs), _PAGE):
            yield from self._valid_events(seqs[start : start + _PAGE])

    @_closing
    def _events_with(self, version_id: str) -> list[int]:
        """Return the positions of the Events about the Versions that have the digest
        of a Version."""
        stop = self.size()
        digest = from_text(self._version(version_id).content.digest)
        # Two queries, because PostgreSQL then knows the ids that the second one looks
        # for. With one query and old statistics, it can read the whole table.
        rows = self._connection.execute(
            "SELECT id FROM mekoria.record WHERE digest = %s", [digest]
        )
        versions = [id for [id] in rows]
        rows = self._connection.execute(
            """
            SELECT seq FROM mekoria.record
            WHERE target_id = ANY(%s) AND type = 'event' AND seq < %s
            ORDER BY seq
            """,
            [versions, stop],
        )
        return [seq for [seq] in rows]

    @_closing
    def _valid_events(self, seqs: list[int]) -> list[Event]:
        """Return the Events at some positions that say what a person did with a file,
        and that are not withdrawn."""
        rows = self._connection.execute(
            "SELECT body FROM mekoria.record WHERE seq = ANY(%s) ORDER BY seq", [seqs]
        )
        records = [read_record(body.encode("utf-8")) for [body] in rows]
        events = [
            one
            for one in records
            if isinstance(one, Event) and one.changes is None and one.content is None
        ]
        relabels = self._relabels(one.id for one in events)
        return [one for one in events if not relabels.labels(one).withdrawn]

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
                        if vault:
                            vault.log(size)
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
        begun = self._vault.begun_destruction()
        if begun is not None:
            seq, now = self._next()
            tombstones = []
            for number, one in enumerate(json.loads(begun)):
                # Its fields have the time of the destruction as the occurred_at.
                tombstone = Draft(Tombstone, one["id"], one["fields"]).write(
                    cell_id=self.cell_id, recorded_at=timestamp(now), seq=seq + number
                )
                tombstones.append(tombstone)
            _insert(self._connection, tombstones)
        self._vault.repair(size)

    def _kept_content(self) -> Vault:
        if self._vault is None:
            message = "the store was opened without the directories of the content"
            raise ValueError(message)
        return self._vault

    @_closing
    def append(self, drafts: Iterable[Draft]) -> list[Record]:
        """Write records, and return those that were added.

        Either all of them are written or none. They get the next positions of the
        record tree, in the order given, and the same `recorded_at`: what the clock says
        now, also if the clock went back (section 3.5).

        A draft with the id of a record that the cell has is left out, whatever
        else it says. So the same drafts can be given again, for example if the
        connection was lost and it is not known whether they were written.

        Raises ValueError if a record breaks a rule of the spec, or if it embeds or
        destroys content, which `run`, `embed` and `destroy` do; LimitReached if a
        reader with the default limits could not read it; and RuntimeError if the
        database left one out, as a trigger can make it do, or if the directory of the
        content has records that the database lacks. The database is from an older
        backup then: see `restore_store`.

        This changes no access list that a `Reader` goes by, also if a Version has
        `access`: only `run` does.
        """
        return self._append(drafts, {})

    def _append(
        self,
        drafts: Iterable[Draft],
        staged: Mapping[str, Staged],
        *,
        run: tuple[str, _Lists] | None = None,
    ) -> list[Record]:
        """Write records, and put the contents of those that embed a Version into the
        content store.

        staged has these contents by the id of the Version. If a run gave the drafts,
        run is the id of its Source and the last access list that it has for each
        Document. The Document of each new record gets its list in the same transaction,
        so nobody sees a new Version or a new Event by a list from before the run.
        """
        drafts = list(drafts)
        wanted = [UUID(draft.id) for draft in drafts]
        with self._writing():
            seq, now = self._next()
            recorded_at = timestamp(now)
            held = self._types(wanted)
            records = []
            for draft in drafts:
                if draft.id in held:
                    name = draft.model.model_fields["type"].default
                    if held[draft.id] != name:
                        message = f"{draft.id} is the id of a {held[draft.id]}"
                        raise ValueError(f"{message}, and cannot be that of a {name}")
                    continue
                record = draft.write(
                    cell_id=self.cell_id, recorded_at=recorded_at, seq=seq
                )
                held[record.id] = record.type
                records.append(record)
                seq += 1
            self._check(records)
            versions = {one.id: one for one in records if isinstance(one, Version)}
            contents = []
            for record in records:
                target, pointer = _embedded(record)
                if isinstance(record, Tombstone) or (pointer and target not in staged):
                    message = "only run, embed and destroy change the content"
                    raise ValueError(f"{record.type} {record.id}: {message}")
                if pointer:
                    version = versions.get(target) or self._version(target)
                    one = NewContent(
                        pointer_seq=record.seq,
                        document_id=version.document_id,
                        version_id=target,
                        created=record.recorded_at,
                        staged=staged[target],
                    )
                    contents.append(one)
            documents = _insert(self._connection, records)
            if run is not None:
                source_id, lists = run
                self._replace_lists(source_id, {one: lists[one] for one in documents})
            if contents:
                self._kept_content().add(contents)
        return records

    def _next(self) -> tuple[int, int]:
        """Return the position of the next record, and what the clock says now, in
        nanoseconds since 1970.

        The time can be earlier than that of a record before (section 3.5).
        """
        [size] = self._one("SELECT coalesce(max(seq) + 1, 0) FROM mekoria.record")
        return size, time.time_ns()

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
        relabeled = self._relabeled(bodies)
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
            if "changes" in body:
                for _, message in broken_labels(body, relabeled[body["target_id"]]):
                    raise ValueError(f"{place}: {message}")
            types[record.id] = record.type
            relabeled[record.id] = body

    def _relabeled(self, bodies: list[dict]) -> dict[str, dict]:
        """Return what `broken_labels` reads of the records that the cell has and that
        `relabeled` Events in bodies target, by their ids.

        That is the type, and the action of an Event. Other records can be large, so
        this does not read them.
        """
        wanted = [UUID(body["target_id"]) for body in bodies if "changes" in body]
        if not wanted:
            return {}
        rows = self._connection.execute(
            """
            SELECT id, type, CASE type WHEN 'event' THEN body END
            FROM mekoria.record WHERE id = ANY(%s)
            """,
            [wanted],
        )
        return {
            str(id): {"type": type} if body is None else json.loads(body)
            for id, type, body in rows
        }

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
        Version, whose `occurred_at` it has, and a new Version with the Events that the
        connector gave with it. The cursor is saved after the last batch, and only if no
        version was skipped: otherwise the next run gets the same cursor again.

        A Source has one run at a time, also if several programs write to the cell.
        Otherwise a run could put back an access list that its source has replaced, or
        save a cursor that is past a change which another run undid. If another store
        has a run of the Source, this waits for two seconds, and then raises
        RuntimeError. If this store has one, as when `sync` calls this, it raises at
        once.

        The `access` of each version that the connector gives, new or not, becomes the
        access list of its Document, which a `Reader` goes by. If the connector gives
        several versions of a Document, the last one that it gives counts, also if it
        is not the newest one; `access=None` leaves the Document with no list. A batch
        that has a new Version, or a new Event about a Version, also writes the last
        list that the connector has given for the Document by then. After the last
        batch, this asks the connector's `lists_of` for the list of each Document that
        the cell has of the Source, also of one that `sync` did not give or whose
        version was skipped. A list from there counts instead of the one that `sync`
        gave. Then the lists are written. From then on, those of the Source count as
        those of the moment before `sync` was called, also if a version was skipped. So
        a connector that gives `access` must give a version again when the access list
        of its Document changes, or return the list of each Document in `lists_of`. A
        run that fails changes only the lists of the Documents whose Versions or Events
        it has written. A principal with the character U+0000 or with more than 2,000
        bytes is left out of the list.

        Before this calls `sync`, the connector can refuse the directories content and
        keys, and those in them, with `check_directory`. An `FsConnector` refuses a
        folder with one of them in it, whose files it would read as new ones. The store
        does not know where the exports of the cell are, so do not keep those in the
        folder either.

        Raises what the connector and keeps raise; TypeError if `sync` returns
        something else than `FoundVersion` objects, or a cursor that is not a JSON
        value; ValueError if keeps is given and the store was opened without the
        directories of the content; what `append` raises; and RuntimeError if another
        run of the Source goes on, or if an object of the content does not have the
        versions that the database has for it.
        """
        vault = None if keeps is None else self._kept_content()
        if self._vault is not None:
            for directory in self._vault.directories():
                connector.check_directory(directory)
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
            return Embedded(digest=content.digest)

        def write(batch: list[Draft]) -> int:
            written = self._append(batch, staged, run=(source, lists))
            discard()
            return len(written)

        def discard() -> None:
            """Remove what was not written, as another store had written it before."""
            while staged:
                _, content = staged.popitem()
                if vault is not None:
                    vault.files.discard(content)

        lists: dict[str, tuple[AccessEntry, ...] | None] = {}
        """The access list of each Document that the connector gave, by its id."""

        def noting(found: Iterable[FoundVersion]) -> Iterator[FoundVersion]:
            for one in found:
                # make_drafts refuses anything else.
                if isinstance(one, FoundVersion):
                    lists[ids.document_id(source, one.document)] = one.access
                yield one

        source = ids.source_id(self.cell_id, connector.kind, connector.account)
        with self._only_run(source):
            [began_ns] = self._one(_NOW_NS)
            found, cursor = connector.sync(self._cursor(source))
            text = cursor_text(cursor)
            drafts = make_drafts(
                connector, source, noting(found), holds=self._holds, keep=keep
            )
            written, batch, skipped = 0, [], []
            try:
                for one in drafts:
                    if isinstance(one, Skipped):
                        skipped.append(one)
                        continue
                    batch.append(one)
                    # Not later: the content of the next version would be in staged.
                    if len(batch) >= _BATCH and one.ends_version:
                        written += write(batch)
                        batch = []
                written += write(batch)
            finally:
                discard()
            current = connector.lists_of(self._documents_of(source))
            for document, access in current.items():
                lists[ids.document_id(source, document)] = access
            self._end_run(source, began_ns, lists, None if skipped else text)
        return RunResult(written, tuple(skipped))

    @contextmanager
    def _only_run(self, source_id: str) -> Generator[None]:
        """Let no other run of a Source go on meanwhile.

        The lock belongs to the connection. If that is lost, another run can begin, and
        this one cannot write any more.
        """
        message = f"another run of the Source {source_id} goes on"
        # The database would give the lock to this connection a second time.
        if source_id in self._sources:
            raise RuntimeError(message)
        # An id of version 5 is never one of the other keys: the digit of its version
        # is in these 8 bytes, and they have another one there.
        key = int.from_bytes(UUID(source_id).bytes[:8], signed=True)
        end = time.monotonic() + _PATIENCE
        while True:
            with holding(
                self._connection, key, "pg_try_advisory_lock", "pg_advisory_unlock"
            ) as is_held:
                if is_held:
                    self._sources.add(source_id)
                    try:
                        yield
                    finally:
                        self._sources.discard(source_id)
                    return
            if time.monotonic() >= end:
                raise RuntimeError(message)
            time.sleep(0.05)

    def _holds(self, id: str) -> bool:
        return bool(self._types([UUID(id)]))

    def _documents_of(self, source_id: str) -> Iterator[str]:
        """Yield the `native_id` of each Document of a Source. A connector that does not
        ask for the first one costs no query."""
        start = 0
        # The id is in the body of each Document that this wants, and of few others.
        while rows := self._connection.execute(
            """
            SELECT seq, body FROM mekoria.record
            WHERE type = 'document' AND strpos(body, %s) > 0 AND seq >= %s
            ORDER BY seq LIMIT %s
            """,
            [source_id, start, _PAGE],
        ).fetchall():
            for _, body in rows:
                document = json.loads(body)
                if document["source_id"] == source_id:
                    yield document["native_id"]
            start = rows[-1][0] + 1

    def _cursor(self, source_id: str) -> Any:
        row = self._connection.execute(
            "SELECT value FROM mekoria.connector_cursor WHERE source_id = %s",
            [source_id],
        ).fetchone()
        return None if row is None else json.loads(row[0])

    def _end_run(
        self,
        source_id: str,
        began_ns: int,
        lists: _Lists,
        cursor: str | None,
    ) -> None:
        """Replace the access lists of Documents, note that those of their Source are
        as of began_ns, and save the cursor if it is not None, all in one transaction.

        began_ns is when the run began, by the clock of the database. It can be before
        the time of the last run, if the clock went back.
        """
        with self._writing():
            self._replace_lists(source_id, lists)
            self._connection.execute(
                """
                INSERT INTO mekoria.access_check (source_id, checked_ns)
                VALUES (%s, %s)
                ON CONFLICT (source_id) DO UPDATE SET checked_ns = excluded.checked_ns
                """,
                [source_id, began_ns],
            )
            if cursor is not None:
                self._connection.execute(
                    """
                    INSERT INTO mekoria.connector_cursor (source_id, value)
                    VALUES (%s, %s)
                    ON CONFLICT (source_id) DO UPDATE SET value = excluded.value
                    """,
                    [source_id, cursor],
                )

    def _replace_lists(self, source_id: str, lists: _Lists) -> None:
        """Replace the access lists of Documents of a Source, in the transaction that is
        open. A Document that has no record gets none: its versions were skipped.

        This writes only the entries that change. A run can give the lists of all the
        Documents of its Source, and most of them are those of the run before.
        """
        given = [UUID(document) for document in lists]
        self._connection.execute(
            """
            INSERT INTO mekoria.access (document_id, source_id)
            SELECT id, %s FROM mekoria.record
            WHERE id = ANY(%s) AND type = 'document'
            ON CONFLICT (document_id) DO NOTHING
            """,
            [source_id, given],
        )
        rows = self._connection.execute(
            """
            SELECT document_id::text, principal_kind, principal
            FROM mekoria.access LEFT JOIN mekoria.access_entry USING (document_id)
            WHERE document_id = ANY(%s)
            """,
            [given],
        ).fetchall()
        before = {row for row in rows if row[1] is not None}
        after = {
            (document, entry.principal_kind, principal)
            for document in {document for document, _, _ in rows}
            for entry in lists[document] or ()
            # PostgreSQL cannot store this character. To leave an entry out can hide the
            # Document, and an error would stop every run of the Source.
            if "\x00" not in (principal := entry.principal or "")
            and len(principal.encode("utf-8")) <= _LONGEST_PRINCIPAL
        }
        with self._connection.cursor() as cursor:
            cursor.executemany(
                """
                DELETE FROM mekoria.access_entry
                WHERE document_id = %s AND principal_kind = %s AND principal = %s
                """,
                sorted(before - after),
            )
            cursor.executemany(
                """
                INSERT INTO mekoria.access_entry
                    (document_id, principal_kind, principal)
                VALUES (%s, %s, %s)
                """,
                sorted(after - before),
            )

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
            fields = {
                "action": "embedded",
                "actor_id": actor_id,
                "target_id": version_id,
                "content": Embedded(digest=staged.digest),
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
            return vault.read(version, vault.find(version_id))

    @_closing
    def destroy(
        self, version_ids: Iterable[str], *, actor_id: str, policy: Policy
    ) -> list[Tombstone]:
        """Destroy the content of Versions, and return their Tombstones (section 4.8).

        The cell destroys the key of each content, and all its copies, and keeps the
        encrypted bytes, which nobody can read then. An export that has the content
        still has it: `exports_with` names those.

        actor_id is the Person who ordered this, or the one who is responsible for the
        policy. With a policy of the kind `retention`, each Version needs a `retention`
        label with the policy's reference, and its `delete_after` must be over.

        This writes the keys of all the other contents again, so destroy many at once
        if you can. On a laptop, 1,000,000 of them took 10 to 15 seconds. It waits for
        the exports with content that are being written, and other stores wait for it.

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
        # Section 3.1: a retention job is software, and a person asks for the other.
        is_retention = policy.kind == "retention"
        tombstone_ids = [
            ids.tombstone_id(self.cell_id, "key_deleted", target)
            if is_retention
            else ids.uuid7()
            for target in targets
        ]
        with vault.alone():
            # If a destruction was begun before, this writes its Tombstones. An error
            # below must not undo that, such as that this content is destroyed already.
            with self._writing():
                pass
            with self._writing():
                seq, now = self._next()
                versions = [self._undestroyed(vault, target) for target in targets]
                # The retention was checked at this time, so it is the occurred_at, also
                # if the Tombstones are written later or the clock goes back.
                fields = {
                    "method": "key_deleted",
                    "actor_id": actor_id,
                    "policy": policy.to_dict(),
                    "occurred_at": timestamp(now),
                }
                drafts = [
                    Draft(Tombstone, id, {**fields, "target_id": target})
                    for id, target in zip(tombstone_ids, targets, strict=True)
                ]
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
                for tombstone, version in zip(tombstones, versions, strict=True):
                    self._check_destruction(tombstone, version)
                    read_record(tombstone.to_json().encode("utf-8"))
                text = json.dumps(
                    [{"id": draft.id, "fields": draft.fields} for draft in drafts]
                )
                vault.begin_destruction(targets, text)
            # A store that writes finishes what was begun before, and so does this one.
            with self._writing():
                pass
        found = [self._record(draft.id) for draft in drafts]
        return [one for one in found if isinstance(one, Tombstone)]

    @_closing
    def exports_with(self, version_ids: Iterable[str]) -> list[str]:
        """Return the ids of the exports that can have the content of a Version, in the
        clear, the oldest first. The directory of an export has its id as the name.

        After `destroy`, remove these exports. A series needs all of its exports, so
        write a new one first, and remove the whole series.

        The store knows each export that it began to write, and not whether the export
        still exists, nor whether a filter left the Version out. A store that
        `restore_store` made knows only the exports of the series that it was given.
        """
        rows = self._connection.execute(
            """
            SELECT id::text FROM mekoria.export WHERE has_content AND EXISTS (
                SELECT FROM mekoria.content
                WHERE version_id = ANY(%s) AND pointer_seq >= base
                AND pointer_seq < size AND NOT EXISTS (
                    SELECT FROM mekoria.record
                    WHERE target_id = version_id AND type = 'tombstone' AND seq < size
                )
            )
            ORDER BY created_ns, id
            """,
            [[UUID(id) for id in version_ids]],
        )
        return [id for [id] in rows]

    def _undestroyed(self, vault: Vault, version_id: str) -> Version:
        """Return a Version whose content the cell has. Raises ValueError for another
        one."""
        version = self._version(version_id)
        name = f"the content of Version {version_id}"
        kept = vault.find(version_id)
        if kept is None:
            raise ValueError(f"the cell does not have {name}")
        if kept.is_destroyed:
            raise ValueError(f"{name} was destroyed before")
        return version

    def _check_destruction(self, tombstone: Record, version: Version) -> None:
        """Raise ValueError if a hold or a retention does not allow a Tombstone that the
        cell has not written yet (section 4.8). version is its target."""
        document = self._record(version.document_id)
        assert document is not None, "a Version names its Document"
        broken = broken_destruction(
            tombstone.to_dict(),
            version.to_dict(),
            self._labels(version).to_dict(),
            self._labels(document).to_dict(),
        )
        for _, message in broken:
            raise ValueError(f"the content of Version {version.id} stays: {message}")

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

    def _labels(self, record: Record, stop: int = 2**63 - 1) -> Labels:
        """Return the effective labels of a record before position stop (section
        3.4)."""
        return self._relabels([record.id], stop).labels(record)

    def _relabels(self, targets: Iterable[str], stop: int = 2**63 - 1) -> Relabels:
        """Return what the `relabeled` Events before position stop changed of some
        records, which are given by their ids."""
        rows = self._connection.execute(
            """
            SELECT body FROM mekoria.record
            WHERE target_id = ANY(%s) AND type = 'event' AND seq < %s
            """,
            [[UUID(target) for target in targets], stop],
        )
        relabels = Relabels()
        for [body] in rows:
            relabels.add(read_record(body.encode("utf-8")))
        return relabels

    @_closing
    def export(
        self,
        directory: str | os.PathLike,
        *,
        content: bool | None = None,
        filter: RecordFilter | None = None,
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
        content if the store was opened with its directories. A store that was opened
        without them exports only a cell that keeps no content, as it writes only then.

        filter makes the exports filtered, as in `mekoria.export.write_export`: each
        one holds the records that the filter keeps, asked with their labels at the
        time of the export, and those that section 6.3 requires with them. Give the
        same filter to every export of a series: the store compares the description,
        and not what the filter keeps. A record that one export left out is in none of
        the series.

        A series goes on after a record of it was relabeled. The next export would hold
        the content of a new Version of a Document of the series, and that of an older
        Version which got an `embedded` Event. If the filter leaves out the Version, its
        Document or its Source by then, this raises ValueError: start a new series in
        another directory. That goes for contents only. A Version does not get the
        labels of its Document (section 3.4). So if the Document is in the series, the
        export has the record of each new Version that the filter keeps, also if the
        filter leaves out the Document by then.

        Other stores can write meanwhile. The export has the records that the cell has
        when this begins, and its `created_at` is what the clock said then. A record
        that a store writes later comes after the export, whatever its `recorded_at`
        (section 6.3). No store destroys a content while an export with content is
        written.

        check is that of `mekoria.export.write_export`: the new export is validated
        with all the earlier ones before it gets its name. This reads all of them, and
        takes about 3 kB of memory for each record, if the records are short. Without
        it, the memory is about 300 bytes for each new record, 11 kB more for each new
        content, and 230 bytes for each record of the export before. Both also hold up
        to 1,000 whole records at a time.

        One export at a time is written into a directory: see
        `mekoria.export.series_in`. If this raises an error, the directory has no new
        export.

        Raises BlockingIOError if another one is written there; ValueError if the last
        export in the directory is not one that this store wrote, if the hashes in
        the store no longer give its root, if content or filter is not what the series
        has, if the export would hold the content of a Version and the filter leaves out
        the Version, its Document or its Source, or if the store was opened without the
        directories of the content and needs them; RuntimeError if a new record does not
        have the hash that was saved with it, if a stored content or its key is damaged,
        or if the database did not add the row of the export; FileNotFoundError if a
        stored content is gone; and what `series_in`, `write_export` and filter raise.

        So this finds damage to the records, but not a change by someone who can also
        change the saved hashes. Without a filter, it does not read the records of
        earlier exports. With one, it reads all of them, to tell which records the
        series has.
        """
        directory = Path(directory).absolute()
        if filter is not None and not isinstance(filter, RecordFilter):
            raise TypeError(f"filter is a {type(filter).__name__}, not a RecordFilter")
        with series_in(directory) as series:
            has_content = self._vault is not None if content is None else content
            if series is not None:
                self._refuse_another_series(series)
                scope = series.exports[-1].manifest.scope
                before = scope.content == "included"
                if content is not None and content != before:
                    has = "have" if before else "do not have"
                    raise ValueError(f"the exports in {directory} {has} the content")
                has_content = before
                if (filter is None) != (scope.filter is None):
                    has = "do not have" if scope.filter is None else "have"
                    raise ValueError(f"the exports in {directory} {has} a filter")
                if (
                    filter
                    and scope.filter
                    and filter.description != scope.filter.description
                ):
                    message = f"the exports in {directory} have another filter"
                    raise ValueError(f"{message}: {scope.filter.description!r}")
            vault = self._kept_content() if has_content else None
            start = 0 if series is None else series.next_seq
            export_id = ids.uuid7()
            # Until the files are written, no store destroys a content (section 7.3).
            with vault.in_use() if vault else nullcontext():
                with self._writing():
                    stop, now = self._next()
                    if start == stop:
                        return None
                    # Before the files are written, so that the store knows the export
                    # if they are. If writing them fails, this row names an export that
                    # is nowhere, which does no harm.
                    added = self._connection.execute(
                        """
                        INSERT INTO mekoria.export
                            (id, created_ns, base, size, has_content)
                        VALUES (%s, %s, %s, %s, %s)
                        """,
                        [export_id, now, start, stop, has_content],
                    )
                    if added.rowcount != 1:
                        raise RuntimeError("the database did not add the export's row")
                if filter and vault and series:
                    # After the transaction, which keeps other stores from writing.
                    self._refuse_hidden_content(series, filter, start, stop)
                return write_export(
                    directory / export_id,
                    self._intact(start, stop),
                    export_id=export_id,
                    cell_id=self.cell_id,
                    created_at=timestamp(now),
                    content=None if vault is None else self._open_content,
                    previous=series,
                    filter=filter,
                    check=check,
                )

    def _refuse_hidden_content(
        self, series: Series, filter: RecordFilter, start: int, stop: int
    ) -> None:
        """Raise ValueError if an export from position start to stop would hold a
        content that the first export of a new series would leave out.

        A new series has a Version only if the filter keeps the Version, its Document
        and its Source (section 6.3). Those that this series holds already stay in it,
        whatever the filter says of them now.
        """
        rows = self._connection.execute(
            """
            SELECT v.body, d.body FROM mekoria.content AS c
            JOIN mekoria.record AS v ON v.id = c.version_id
            JOIN mekoria.record AS d ON d.id = c.document_id
            WHERE c.pointer_seq >= %(start)s AND c.pointer_seq < %(stop)s
            AND NOT EXISTS (
                SELECT FROM mekoria.record AS t
                WHERE t.target_id = c.version_id AND t.type = 'tombstone'
                AND t.seq < %(stop)s
            )
            ORDER BY c.pointer_seq
            """,
            {"start": start, "stop": stop},
        ).fetchall()
        answers: dict[str, bool] = {}

        def is_kept(record: Record) -> bool:
            if record.id not in answers:
                answer = filter.keeps(record, self._labels(record, stop))
                if not isinstance(answer, bool):
                    given = type(answer).__name__
                    message = f"the filter gave a {given}, not True or False"
                    raise TypeError(f"{record.type} {record.id}: {message}")
                answers[record.id] = answer
            return answers[record.id]

        sources: dict[str, Record | None] = {}
        hidden: list[tuple[str, Record, Record]] = []
        for bodies in rows:
            version, document = (read_record(body.encode("utf-8")) for body in bodies)
            assert isinstance(document, Document)
            if document.source_id not in sources:
                sources[document.source_id] = self._record(document.source_id)
            source = sources[document.source_id]
            assert source is not None, "a Document names its Source"
            # Each one names the next one, which therefore has the lower `seq`.
            chain = [version, document, source]
            earlier = [one for one in chain if one.seq < start]
            left_out = next((one for one in earlier if not is_kept(one)), None)
            if left_out is not None and all(
                is_kept(one) for one in chain if one.seq >= start
            ):
                hidden.append((earlier[0].id, left_out, version))
        if not hidden:
            return
        # If an earlier export left out what the new ones belong to, this one leaves
        # them out too.
        wanted = {id for id, _, _ in hidden}
        held = {one.id for one in series.records() if one.id in wanted}
        for id, left_out, version in hidden:
            if id in held:
                name = f"{left_out.type.capitalize()} {left_out.id}"
                message = f"{name} is in the series, and the filter leaves it out now"
                raise ValueError(
                    f"{message}. The export would hold the content of Version"
                    f" {version.id} (section 6.3): start a new series in another"
                    " directory"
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


def _insert(connection: psycopg.Connection, records: Sequence[Record]) -> set[str]:
    """Add records, which are in the order of their positions. Return the ids of the
    Documents through which a reader can see one of them."""
    bodies = [record.to_dict() for record in records]
    named = _named(connection, bodies)
    rows = []
    for record, body, (documents, persons) in zip(records, bodies, named, strict=True):
        text = record.to_json()
        # The records are read again with these limits.
        read_record(text.encode("utf-8"))
        target = body.get("target_id", body.get("subject_id"))
        [document, *others] = documents or [None]
        shown = digest = None
        if isinstance(record, Person):
            shown = json.dumps({name: body[name] for name in _SHOWN})
        if isinstance(record, Version):
            digest = from_text(record.content.digest)
        row = (record.seq, record.id, record.type, text, leaf_hash(body))
        row += (target, body.get("object_id"), document, others or None)
        rows.append((*row, persons or None, shown, digest))
    with connection.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO mekoria.record
                (seq, id, type, body, leaf_hash, target_id, object_id, document_id,
                other_document_ids, person_ids, shown, digest)
            VALUES
                (%s, %s, %s, %s, %s, %s, %s, %s, %s::uuid[], %s::uuid[], %s, %s)
            """,
            rows,
        )
        if rows and cursor.rowcount != len(rows):
            message = f"the database added {cursor.rowcount} of {len(rows)} records"
            raise RuntimeError(message)
    return {document for documents, _ in named for document in documents}


def _named(
    connection: psycopg.Connection, bodies: Sequence[dict]
) -> list[tuple[list[str], list[str]]]:
    """Return two lists for each record: the ids of the Documents that a reader must be
    able to read to see it, and those of the Persons that it names. The records that it
    names come before it, in the table or in bodies.

    Without a Document, nobody sees the record. That is so for a Source and a Person. It
    is so for a claim of a rule or of other software too, because it can be made from
    files that the reader may not see: such a claim, or a missing one, would tell of
    them. And it is so for each record that is about one of these, or that a person
    decided with one of these as evidence. Only a Person can be evidence without hiding
    the claim.
    """
    named = [list(references(body)) for body in bodies]
    wanted = {
        UUID(id)
        for body, names in zip(bodies, named, strict=True)
        if body["type"] in ("event", "tombstone", "edge", "decision")
        for path, id in names
        if target_types(body, path) not in (("person",), ("source",))
    }
    rows = connection.execute(
        """
        SELECT id::text, type, document_id::text, other_document_ids::text[]
        FROM mekoria.record WHERE id = ANY(%s)
        """,
        [list(wanted)],
    )
    types: dict[str, str] = {}
    needed: dict[str, list[str]] = {}
    """The Documents of each record that is named, and then of each new one."""
    for id, type, document, others in rows:
        types[id] = type
        needed[id] = [] if document is None else [document, *(others or [])]
    found = []
    for body, names in zip(bodies, named, strict=True):
        types[body["id"]] = body["type"]
        # Each one once, in this order.
        persons = dict.fromkeys(
            id
            for path, id in names
            if target_types(body, path) == ("person",) or types.get(id) == "person"
        )
        match body:
            case {"type": "document", "id": id}:
                documents = [id]
            case {"type": "version", "document_id": id}:
                documents = [id]
            case {"type": "event" | "tombstone", "target_id": id}:
                documents = needed[id]
            case {"decided_by": {"kind": "person"}} | {"reason": {"kind": "stated"}}:
                # An Edge or a Decision. The subject is the first one.
                of_each = [needed[id] for _, id in names if id not in persons]
                if not all(of_each):
                    of_each = []
                documents = [id for of_one in of_each for id in of_one]
            case _:
                documents = []
        needed[body["id"]] = documents = list(dict.fromkeys(documents))
        found.append((documents, list(persons)))
    return found


def _embedded(record: Record) -> tuple[str, Embedded | None]:
    """Return the id of the Version that a record embeds, and the pointer. The pointer
    is None if the record embeds none."""
    if isinstance(record, Version | Event) and isinstance(record.content, Embedded):
        is_version = isinstance(record, Version)
        return record.id if is_version else record.target_id, record.content
    return record.id, None
