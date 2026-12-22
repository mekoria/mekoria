"""Makes the store of a cell again, from its exports and a copy of its content.

The exports have the records, unchanged and with their positions. So the new store has
the same record tree, and can go on with the series. The directory of the content has
the encrypted files, their keys, and a log of every record. It can be newer than the
last export. The records that no export has come from the log then, also with their old
positions.

This changes no file of the directory. If a writer was killed before the copy was made,
the next store that writes removes what it left, as always.
"""

import os
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from itertools import batched
from pathlib import Path
from uuid import UUID

import psycopg

from mekoria.export import Series, series_in
from mekoria.models import Record, read_record
from mekoria.tree import leaf_hash
from mekoria.validate import validate
from mekoria.values import instant
from mekoria_core.content import ContentStore, Logged
from mekoria_core.keys import RecordsKey
from mekoria_core.store import _UNIX_EPOCH, _embedded, _insert, _make_tables
from mekoria_core.vault import NO_TOMBSTONES, Vault

_PAGE = 1000
"""How many records, keys or objects are handled at a time."""


@dataclass(frozen=True)
class Restored:
    """What `restore_store` did."""

    cell_id: str
    records: int
    """How many records the cell has again."""
    from_log: int = 0
    """How many of them no export has. They come from the directory of the content."""
    unreadable: tuple[str, ...] = ()
    """The ids of the Versions whose content cannot be read, because the stored file or
    its key is damaged or gone. An export that would have the content of one raises an
    error until this one is destroyed. `Store.destroy` refuses until one call names all
    those with a damaged key, so give it all of these.

    If the whole object of a Document is gone, the cell cannot keep the content of a
    newer Version of it either: `Store.run` raises RuntimeError if keeps chooses one. If
    all contents of that Document had been destroyed, nothing here says so."""


def restore_store(
    conninfo: str,
    exports: str | os.PathLike,
    *,
    app_role: str,
    reader_role: str | None = None,
    access_max_age: timedelta = timedelta(hours=24),
    content: str | os.PathLike | None = None,
    keys: str | os.PathLike | None = None,
) -> Restored:
    """Make the store of a cell again in an empty database, to go on with the cell.

    conninfo, app_role, reader_role and access_max_age are those of `create_store`.
    Neither exports nor content have the access_max_age of the old store.

    exports is the directory of a series that `Store.export` wrote, with every export of
    it and no filter. The store goes on with this series. If the cell wrote several,
    give the one whose last export is the newest. A record that only another series has
    is lost, and its position gets another record.

    content and keys are the directories of `Store`. Give them if the cell had them,
    also if it kept no content: the log in content can have records that no export has.
    The new store uses them from then on, so give it copies, and not your only backup.
    keys needs the master key that the first line of `wrapped-keys.jsonl` in content
    names. The records from after the last export come from content. This reads every
    content once, to tell which ones are damaged.

    What the cell wrote after content was copied is lost, and if it kept no content,
    what it wrote after the last export. A content that was destroyed since is there
    again.

    Only one store can go on with a cell. If the old one still writes, both use the same
    positions, and nobody can tell which of them is right.

    No connector has a cursor then, so the next run of each reads all of its source, and
    writes only what the cell does not have. Until that run is complete, a `Reader` sees
    no Document of the source.

    The first write of the new store removes every other master key of the cell from
    keys. If content has the key of a content that was destroyed, this makes a new
    master key. So copy content and keys again after that write, and remove the older
    copies, which can still open what was destroyed.

    Raises ValueError if exports has no export, if they have a filter, or if
    `mekoria.validate` does not call them valid; if they embed content, and content is
    not given; if content does not have the content of the cell; and what `create_store`
    and `Store` raise for their arguments. Raises RuntimeError if the master key is not
    there; if content lacks a content that the exports have, as it is older; if it has
    another record than the exports at the same position; if its log, an inventory or
    `wrapped-keys.jsonl` is missing; or if one of these files, `cell.json` or `changing`
    is damaged. Use another copy of content after such an error. Two kinds of damage
    raise none: a line of the log whose records the exports have, and a line of
    `wrapped-keys.jsonl` after the first, which is the key of one content. That content
    is unreadable then.

    This cannot tell that the end of the log is missing: that looks like an older copy.
    So compare the number of records with what you expect.

    Also raises what `series_in` and `validate` raise, FileNotFoundError if exports is
    not there, and psycopg.errors.DuplicateSchema if the database has a cell already.
    After each of these errors, the database is as it was.
    """
    if (content is None) != (keys is None):
        raise ValueError("give both content and keys, or none of them")
    directory = Path(exports).absolute()
    if not directory.is_dir():
        # `series_in` would make it.
        raise FileNotFoundError(f"{directory} is not a directory")
    with series_in(directory) as series:
        if series is None:
            raise ValueError(f"{directory} has no export")
        _refuse_a_part(series)
        directories = None
        if content is not None and keys is not None:
            directories = Path(content).absolute(), Path(keys).absolute()
        work = _Restoration(series, directories)
        cell = series.cell_id
        _make_tables(conninfo, cell, app_role, reader_role, access_max_age, work.fill)
    exported = series.next_seq
    return Restored(cell, work.size, work.size - exported, tuple(work.unreadable))


def _refuse_a_part(series: Series) -> None:
    """Raise ValueError if a series does not have every record of the cell, or if it is
    not valid."""
    if series.exports[0].manifest.scope.filter is not None:
        message = "the exports have a filter, so they can lack records"
        raise ValueError(f"{message}: a cell needs all of them")
    report = validate([export.path for export in series.exports])
    if report.result != "valid":
        found = [f"{one.name}, {one.export}: {one.message}" for one in report.failed]
        found += [
            f"{one.name}, {one.export}: not checked, {one.reason}"
            for one in report.not_made
        ]
        raise ValueError(f"the exports are {report.result}: {found[0]}")


class _Restoration:
    """Fills the tables of a cell, in the transaction that makes them."""

    def __init__(self, series: Series, directories: tuple[Path, Path] | None) -> None:
        self._series = series
        self._directories = directories
        self._connection: psycopg.Connection
        self.size = series.next_seq
        """How many records the cell has."""
        self.unreadable: list[str] = []
        self._logged = 0
        """How many records the log has, up to the one that was added last."""

    def fill(self, connection: psycopg.Connection) -> None:
        self._connection = connection
        self._add_exports()
        has_content = False
        for export in self._series.exports:
            # The files of an export have the records by their types.
            records = sorted(export.records(), key=lambda record: record.seq)
            has_content |= self._add_records(records)
        if self._directories is None:
            if has_content:
                message = "the cell kept content: give the directories content and keys"
                raise ValueError(message)
            return
        vault = Vault(connection, self._series.cell_id, *self._directories)
        try:
            # Before the lock, which makes files in the directory.
            vault.files.directory_id(self._series.cell_id)
            # In the order in which a store takes the two.
            with vault.files.in_use(alone=True), vault.files.locked():
                self._add_content(vault)
        finally:
            vault.files.close()

    def _add_exports(self) -> None:
        for export in self._series.exports:
            manifest = export.manifest
            self._connection.execute(
                """
                INSERT INTO mekoria.export (id, created_ns, base, size, has_content)
                VALUES (%s, %s, %s, %s, %s)
                """,
                [
                    manifest.export_id,
                    instant(manifest.created_at) - _UNIX_EPOCH,
                    manifest.tree.base,
                    manifest.tree.size,
                    manifest.scope.content == "included",
                ],
            )

    def _add_records(self, records: Iterable[Record]) -> bool:
        """Add records, which are in the order of their positions. Return whether one
        embeds a content."""
        has_content = False
        for page in batched(records, _PAGE, strict=False):
            _insert(self._connection, page)
            has_content |= self._add_places(page)
        return has_content

    def _add_places(self, records: Iterable[Record]) -> bool:
        """Add where the contents are that records embed: each one is the next version
        of its Document. Return whether there is one."""
        pointers = [
            (UUID(target), record.seq)
            for record in records
            for target, pointer in [_embedded(record)]
            if pointer is not None
        ]
        self._connection.execute(
            """
            INSERT INTO mekoria.content (document_id, number, version_id, pointer_seq)
            SELECT document_id,
                (
                    SELECT coalesce(max(number), 0) FROM mekoria.content AS held
                    WHERE held.document_id = version.document_id
                ) + row_number() OVER (PARTITION BY document_id ORDER BY pointer_seq),
                version_id, pointer_seq
            FROM unnest(%s::uuid[], %s::bigint[]) AS new (version_id, pointer_seq)
            JOIN mekoria.record AS version ON version.id = version_id
            """,
            [[id for id, _ in pointers], [seq for _, seq in pointers]],
        )
        return bool(pointers)

    # The content

    def _add_content(self, vault: Vault) -> None:
        self._add_log(vault.files, self._add_keys(vault))
        # PostgreSQL does not do this by itself before the commit, and would plan the
        # next queries as if the tables were small.
        self._connection.execute(
            "ANALYZE mekoria.record, mekoria.content, mekoria.content_key"
        )
        self._check_files(vault.files)
        self._end_destructions(vault)
        # A line of the copy of the keys is damaged. The content is not destroyed, and
        # no master key decrypts this.
        self._connection.execute(
            """
            INSERT INTO mekoria.content_key (version_id, master_key_id, wrapped)
            SELECT version_id, (SELECT master_key_id FROM mekoria.content_store), ''
            FROM mekoria.content LEFT JOIN mekoria.content_key AS key USING (version_id)
            WHERE key.wrapped IS NULL AND NOT EXISTS (
                SELECT FROM mekoria.record
                WHERE target_id = version_id AND type = 'tombstone'
            )
            """
        )
        self.unreadable = list(vault.damaged())

    def _add_keys(self, vault: Vault) -> RecordsKey:
        """Add the copy of the keys, and return the key of the log. A damaged key is
        left out."""
        files = vault.files
        directory_id = files.directory_id(self._series.cell_id)
        saved = files.saved_keys()
        if saved is None:
            raise RuntimeError(f"{files.directory} has no copy of the keys")
        master_key_id, wrapped = saved
        self._connection.execute(
            """
            INSERT INTO mekoria.content_store
                (directory_id, master_key_id, records_key)
            VALUES (%s, %s, %s)
            """,
            [directory_id, master_key_id, wrapped],
        )
        master = vault.keys.open(master_key_id)
        lines = (line for line in files.saved_key_lines() if master.is_right(*line))
        for page in batched(lines, _PAGE, strict=False):
            # The last line of a Version counts.
            keys = dict(page)
            self._connection.execute(
                """
                INSERT INTO mekoria.content_key (version_id, master_key_id, wrapped)
                SELECT version_id, %s, wrapped
                FROM unnest(%s::uuid[], %s::bytea[]) AS new (version_id, wrapped)
                ON CONFLICT (version_id) DO UPDATE SET wrapped = excluded.wrapped
                """,
                [master_key_id, list(keys), list(keys.values())],
            )
        return vault.records_key()

    def _add_log(self, files: ContentStore, key: RecordsKey) -> None:
        """Add the records of the log that no export has.

        Raises RuntimeError if the log is damaged, if it has another record than the
        exports at the same position, or if it is too old to have a content that the
        exports have.
        """
        # The transactions can be many and small.
        self._add_records(self._logged_records(files, key))
        self.size = max(self._series.next_seq, self._logged)
        # A store puts the file and the key of a content on the disk before the log.
        [(lacking,)] = self._connection.execute(
            "SELECT count(*) FROM mekoria.content WHERE pointer_seq >= %s",
            [self._logged],
        )
        if lacking:
            message = f"{files.directory} is older than the last export, and does not"
            raise RuntimeError(
                f"{message} have {lacking} contents that the cell kept: use a newer "
                "copy, or leave out the exports that are newer than this one"
            )

    def _logged_records(self, files: ContentStore, key: RecordsKey) -> Iterator[Record]:
        """Yield the records of the log that no export has."""
        exported = self._series.next_seq
        for one, has_ended in files.logged(exported):
            records = _records_of(files, one, key) if one.stop > exported else []
            if one.start < exported:
                last = min(one.stop, exported) - 1
                leaf = one.leaf
                if records:
                    leaf = leaf_hash(records[last - one.start].to_dict()).hex()
                if not self._has_leaf(last, leaf):
                    if not has_ended:
                        continue  # It was undone. The exports have what came instead.
                    message = f"{files.directory} has another record at position {last}"
                    raise RuntimeError(
                        f"{message} than the exports: two stores went on with this "
                        "cell, or the files are of two backups that do not fit"
                    )
            self._logged = one.stop
            yield from records[max(0, exported - one.start) :]

    def _has_leaf(self, seq: int, leaf: str) -> bool:
        """Tell whether the exports have a record. Each one has a random salt, so all
        those before it are the same too then."""
        [(held,)] = self._connection.execute(
            "SELECT leaf_hash FROM mekoria.record WHERE seq = %s", [seq]
        )
        return held.hex() == leaf

    def _check_files(self, files: ContentStore) -> None:
        """Raise RuntimeError if the directory has a file that no record explains, and
        that no killed writer left, or if it lacks the inventory of an object.

        Another file that is missing is no error here, or a whole object: the contents
        are unreadable.
        """
        changing = files.unfinished()
        for page in batched(files.objects(), _PAGE, strict=False):
            rows = self._connection.execute(
                """
                SELECT document_id::text, array_agg(version_id::text ORDER BY number)
                FROM mekoria.content WHERE document_id = ANY(%s::uuid[])
                GROUP BY document_id
                """,
                [[document for document, _ in page]],
            )
            embedded: dict[str, list[str]] = dict(rows.fetchall())
            for document, stored in page:
                known = embedded.get(document, [])
                if known and not stored:
                    message = f"{files.directory} lacks the inventory of Document"
                    raise RuntimeError(f"{message} {document}")
                if document in changing:
                    stored = stored[: len(known)]
                if stored != known[: len(stored)]:
                    message = f"{files.directory} has files of Document {document}"
                    raise RuntimeError(f"{message} that its log does not explain")

    def _end_destructions(self, vault: Vault) -> None:
        """Remove the keys that the cell does not have, and let the next writer save the
        others and destroy every master key but the current one."""
        # A key can be that of a content that the cell did not keep in the end.
        self._connection.execute(
            """
            DELETE FROM mekoria.content_key AS key WHERE NOT EXISTS (
                SELECT FROM mekoria.content WHERE content.version_id = key.version_id
            )
            """
        )
        destroyed = self._connection.execute(
            """
            SELECT version_id::text FROM mekoria.content_key
            JOIN mekoria.record ON target_id = version_id AND type = 'tombstone'
            """
        ).fetchall()
        # The store was killed after it had logged the Tombstones and before it had
        # destroyed the old master key. Or the copy is older than the destruction, and
        # someone kept that master key.
        if destroyed:
            vault.begin_destruction([id for [id] in destroyed], NO_TOMBSTONES)
        else:
            self._connection.execute(
                "INSERT INTO mekoria.destruction (tombstones) VALUES (%s)",
                [NO_TOMBSTONES],
            )


def _records_of(files: ContentStore, one: Logged, key: RecordsKey) -> list[Record]:
    """Return the records of a line of the log. Raises RuntimeError if it does not have
    those that it says."""
    bodies = None if one.sealed is None else key.unseal(one.sealed)
    records = [read_record(body) for body in bodies or ()]
    if [record.seq for record in records] != list(range(one.start, one.stop)):
        message = f"the log in {files.directory} is damaged where it has the records"
        raise RuntimeError(f"{message} from position {one.start} to {one.stop - 1}")
    return records
