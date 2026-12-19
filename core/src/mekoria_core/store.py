"""The records of one cell in PostgreSQL.

Sections named here are those of the spec, in `spec/spec.md`.
"""

import json
import os
import time
from collections.abc import Generator, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any, LiteralString, Self
from uuid import UUID

import psycopg
from psycopg import IsolationLevel, sql

from mekoria import ids
from mekoria.export import Checkpoint, Export, Series, series_in, write_export
from mekoria.models import (
    Embedded,
    Event,
    Fingerprint,
    Record,
    Tombstone,
    Version,
    read_record,
)
from mekoria.rules import references, target_types
from mekoria.sdk import (
    Connector,
    Draft,
    FoundVersion,
    Skipped,
    cursor_text,
    make_drafts,
    read_content,
)
from mekoria.tree import Piece, leaf_hash, roots, to_text
from mekoria.values import instant, timestamp

_TABLES_VERSION = 2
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
    grow: those of the records and of the exports.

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
        FROM pg_roles, (VALUES ('mekoria.record'), ('mekoria.export')) AS grows (name)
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
    with _connect(conninfo) as connection:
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
            "SELECT, INSERT ON mekoria.record, mekoria.export",
            "SELECT, INSERT, UPDATE ON mekoria.connector_cursor",
        ):
            connection.execute(
                sql.SQL("GRANT {} TO {}").format(
                    sql.SQL(permission), sql.Identifier(app_role)
                )
            )
        _refuse_a_writer(connection, app_role)
    return cell_id


@dataclass(frozen=True)
class RunResult:
    """What one run of a connector did."""

    written: int
    """How many records the run added."""
    skipped: tuple[Skipped, ...] = ()
    """The versions whose content could not be read. If there is one, the cursor
    was not saved, so the next `sync` gets the same cursor again."""


class Store:
    """The records of one cell, in a database that `create_store` prepared.

    The store gives each record its `seq`, with no gap, also if several stores
    write to the database at the same time. It refuses a record that breaks a rule
    of the spec. It keeps no content yet: a Version has the digest of its content,
    or a reference to it.

    A store has one connection. Use it in one thread at a time, and close it, or
    use it in a `with` statement.
    """

    cell_id: str

    def __init__(self, conninfo: str) -> None:
        """Connect as the role that `create_store` gave the permissions to.

        Raises ValueError if the tables are of another version, or if the role could
        change or remove a record. These are refused: a superuser; the owner of the
        tables, of their schema or of the database; a role that can create roles;
        one with the permission UPDATE, DELETE, TRUNCATE or TRIGGER on the records or
        on the list of exports; `pg_execute_server_program`, `pg_read_server_files` and
        `pg_write_server_files`; and a member of one of these.
        """
        self._connection = _connect(conninfo, autocommit=True)
        # With another level, a transaction that waited for the lock would not see
        # the records that the one before it added.
        self._connection.isolation_level = IsolationLevel.READ_COMMITTED
        try:
            # Otherwise PostgreSQL can make a plan while the table is small, which
            # reads all of it, and keep that plan while the table grows.
            self._connection.execute("SET plan_cache_mode = force_custom_plan")
            self.cell_id = self._open()
        except BaseException:
            self._connection.close()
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
        self._connection.close()

    def _one(self, query: LiteralString) -> tuple[Any, ...]:
        row = self._connection.execute(query).fetchone()
        if row is None:
            raise ValueError("the database has no cell")
        return row

    def size(self) -> int:
        """Return the number of records of the cell."""
        [size] = self._one("SELECT coalesce(max(seq) + 1, 0) FROM mekoria.record")
        return size

    def records(self, start: int = 0, stop: int | None = None) -> Iterator[Record]:
        """Yield the records from position start up to stop, in the order of `seq`.

        Without stop, these are the records that the cell has when the first one
        is asked for. Records can be added meanwhile, also with this store.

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
        while start < stop:
            rows = self._connection.execute(
                query + " WHERE seq >= %s AND seq < %s ORDER BY seq LIMIT %s",
                [start, stop, _PAGE],
            ).fetchall()
            if not rows:
                return
            yield from rows
            start += len(rows)

    @contextmanager
    def _writing(self) -> Generator[None]:
        """Work in a transaction, and let no other store write until it ends.

        It waits here, so what it reads then has all that the others have written.
        """
        with self._connection.transaction():
            self._connection.execute("SELECT pg_advisory_xact_lock(%s)", [_WRITING])
            yield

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
        destroys content, which the store does not keep yet; LimitReached if a reader
        with the default limits could not read it; and RuntimeError if the database
        left one out, as a trigger can make it do.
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
            self._insert(records)
        return records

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
            if isinstance(record, Tombstone) or (
                isinstance(record, Version | Event)
                and isinstance(record.content, Embedded)
            ):
                raise ValueError(f"{place}: the store does not keep content yet")
            types[record.id] = record.type

    def _insert(self, records: list[Record]) -> None:
        rows = []
        for record in records:
            body = record.to_json()
            # The records are read again with these limits.
            read_record(body.encode("utf-8"))
            leaf = leaf_hash(record.to_dict())
            rows.append((record.seq, record.id, record.type, body, leaf))
        with self._connection.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO mekoria.record (seq, id, type, body, leaf_hash)
                VALUES (%s, %s, %s, %s, %s)
                """,
                rows,
            )
            if rows and cursor.rowcount != len(rows):
                message = f"the database added {cursor.rowcount} of {len(rows)} records"
                raise RuntimeError(message)

    def run(self, connector: Connector) -> RunResult:
        """Read the source of a connector once, and write what is new.

        `connector.run` writes the same records into a directory, with two
        differences. Here, a Version has the digest of its content, because the store
        does not keep the content yet. And the records are written in batches, and
        each batch has its own `recorded_at`.

        The content of a new version is read once. A run that fails keeps the batches
        that it has written. A new Document is always in one batch with its first
        Version, whose `occurred_at` it has. The cursor is saved after the last
        batch, and only if no version was skipped: otherwise the next run gets the
        same cursor again.

        Raises what the connector raises; TypeError if `sync` returns something
        else than `FoundVersion` objects, or a cursor that is not a JSON value; and
        what `append` raises.
        """
        source = ids.source_id(self.cell_id, connector.kind, connector.account)
        found, cursor = connector.sync(self._cursor(source))
        text = cursor_text(cursor)
        drafts = make_drafts(
            connector, source, found, holds=self._holds, keep=_fingerprint
        )
        written, batch, skipped = 0, [], []
        for one in drafts:
            if isinstance(one, Skipped):
                skipped.append(one)
                continue
            batch.append(one)
            if len(batch) >= _BATCH and one.model is Version:
                written += len(self.append(batch))
                batch = []
        written += len(self.append(batch))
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

    def export(
        self, directory: str | os.PathLike, *, check: bool = True
    ) -> Export | None:
        """Write what is new as the next export of the series in a directory, and
        return it, or None if nothing is new.

        directory holds the exports of one series, each in a directory of its own. It
        is made if it does not exist. The first export is a full one, and each later
        one is incremental and has the records that the cell wrote since the one
        before. So keep all of them there, or start a new series in another directory
        at any time. The exports have no content, because the store does not keep the
        content yet.

        Other stores can write meanwhile. The export has the records that the cell has
        when this chooses its `created_at`, and every later record gets a later
        `recorded_at`.

        check is that of `mekoria.export.write_export`: the new export is validated
        with all the earlier ones before it gets its name. This reads all of them, and
        takes about 3 kB of memory for each record, if the records are short. Without
        it, the memory is about 400 bytes for each new record, and 220 for each one of
        the export before. Both also hold up to 1,000 whole records at a time.

        One export at a time is written into a directory: see
        `mekoria.export.series_in`. If this raises an error, the directory has no new
        export.

        Raises BlockingIOError if another one is written there; ValueError if the last
        export in the directory is not one that this store wrote, or if the hashes in
        the store no longer give its root; RuntimeError if a new record does not have
        the hash that was saved with it, or if the database did not add the row of the
        export; and what `series_in` and `write_export` raise.

        So this finds damage to the records, but not a change by someone who can also
        change the saved hashes. It does not look at the records of earlier exports.
        """
        directory = Path(directory).absolute()
        with series_in(directory) as series:
            if series is not None:
                self._refuse_another_series(series)
            start = 0 if series is None else series.next_seq
            export_id = ids.uuid7()
            with self._writing():
                stop, now = self._next()
                if start == stop:
                    return None
                # Before the files are written: from now on, every record is later. If
                # writing the files fails, this row names an export that is nowhere,
                # which does no harm.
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
                content=None,
                previous=series,
                check=check,
            )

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


def _fingerprint(
    one: FoundVersion, document: str, version: str
) -> Fingerprint | OSError:
    digest = read_content(one.content)
    return digest if isinstance(digest, OSError) else Fingerprint(digest=digest)
