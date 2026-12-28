"""The records and contents of a cell, as one person may see them.

The database decides what a reader sees, with row-level security, so a query that
forgets a condition shows nothing more. It goes by the access list that the source
of each Document gave last: `Store.run` keeps them.

Sections named here are those of the spec, in `spec/spec.md`.
"""

import json
import os
from collections.abc import Callable, Generator, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import wraps
from pathlib import Path
from typing import Any, Concatenate, Literal, LiteralString, Self
from uuid import UUID

import psycopg
from psycopg import IsolationLevel
from psycopg.pq import TransactionStatus

from mekoria.labels import Relabels
from mekoria.models import Decision, Identifier, Record, Version, read_record
from mekoria_core.reasons import SHARED_AS, SHARED_REASON
from mekoria_core.store import (
    _PAGE,
    _TABLES_VERSION,
    _connect,
    _refuse_a_wide_reader,
)
from mekoria_core.vault import Vault

_FEW = 100
"""How many Decisions are read at a time. An app mostly shows the last ones."""


@dataclass(frozen=True)
class Principal:
    """One principal of the person who reads, as a source names it in its access lists
    (section 4.3). The app finds them when the person logs in: the person as a user,
    the groups and the domain, in each source."""

    source_id: str
    """The id of the Source whose access lists name the principal."""
    kind: Literal["user", "group", "domain"]
    principal: str
    """The source's identifier of the principal, as its access lists give it. It is
    compared character for character."""

    def __post_init__(self) -> None:
        if str(UUID(self.source_id)) != self.source_id:
            raise ValueError(f"{self.source_id} is not a UUID in its canonical form")
        if self.kind not in ("user", "group", "domain"):
            raise ValueError(f"{self.kind} is not a kind of principal of a reader")
        if not isinstance(self.principal, str) or not self.principal:
            raise ValueError("a principal is a text of one character or more")
        if "\x00" in self.principal:
            raise ValueError("a principal has no character U+0000")


@dataclass(frozen=True)
class NamedPerson:
    """What a reader sees of a Person whom a record names (section 4.6)."""

    display_name: str
    identifiers: tuple[Identifier, ...]
    """How the sources identify them, such as by the address."""


def _named_person(shown: str) -> NamedPerson:
    """Return a Person from what the tables keep for the readers."""
    fields = json.loads(shown)
    identifiers = tuple(map(Identifier.model_validate, fields["identifiers"]))
    return NamedPerson(fields["display_name"], identifiers)


def _closing[**P, T](
    method: Callable[Concatenate[Reader, P], T],
) -> Callable[Concatenate[Reader, P], T]:
    """Let a method close its reader if Ctrl-C or the like stops the method.

    An interrupt can come while a `with` statement begins or ends. The lock of the
    content then stays taken as long as the program keeps the exception, as an
    interactive Python does, and every destruction waits for it.
    """

    @wraps(method)
    def call(reader: Reader, *arguments: P.args, **options: P.kwargs) -> T:
        if reader._connection.closed:
            # If the interrupt came when the driver had just taken its own lock, the
            # driver would wait for that for ever before it says this.
            raise psycopg.OperationalError("the connection is closed")
        try:
            return method(reader, *arguments, **options)
        except BaseException as error:
            if not isinstance(error, Exception):
                reader.close()
            raise

    return call


class Reader:
    """The records and contents of a cell, as one person may see them.

    It connects as the reader role of `create_store`. A person sees a Document, its
    Versions, and the Events and Tombstones about them, also an Event about such an
    Event, if the access list of the Document names one of the person's principals, or
    `anyone`, and if a run of its Source has read all that the connector gave within
    the maximum age of `create_store`.

    A person sees an Edge if a person decided it, and a Decision if a person stated its
    reason, and only if they see every record that it names: both Versions, the subject
    and the evidence. The Persons that it names do not count. They see an Event about
    an Edge or a Decision if they see this one.

    They see no other record. An Edge of a rule, or a reason that software worked out,
    can be made from files that they may not see, so nobody sees it: `report` says what
    is known about a sent file, from what the person may read. `people` gives the names
    of the Persons, and no method gives their records or a Source.

    The app tells the database the principals of the person with each call. The
    database cannot check them, so this stops a query that leaves out a condition, and
    not an app that gives the wrong principals.

    A reader has one connection. Use it in one thread at a time and in the process that
    opened it, and close it, or use it in a `with` statement. A reader that is closed
    raises psycopg.OperationalError. A method that ends with KeyboardInterrupt or the
    like closes the reader, so open a new one then. The driver can also report Ctrl-C
    as a psycopg.Error, which closes the reader too. Ctrl-C between two reads of
    `records` or `decisions` leaves it open.
    """

    cell_id: str

    def __init__(
        self,
        conninfo: str,
        *,
        content: str | os.PathLike | None = None,
        keys: str | os.PathLike | None = None,
    ) -> None:
        """Connect as the reader role of `create_store`.

        content and keys are the directories of `Store`, which `read_content` needs.
        Give both or none.

        Raises ValueError if the tables are of another version, if the role that logs
        in could see more than the policy of the readers allows or change what it
        allows, as the role of the app or a superuser could, or if one of the two
        directories is in the other.
        """
        if (content is None) != (keys is None):
            raise ValueError("give both content and keys, or none of them")
        self._process = os.getpid()
        self._vault: Vault | None = None
        self._connection = _connect(conninfo, autocommit=True)
        self._connection.isolation_level = IsolationLevel.READ_COMMITTED
        try:
            row = self._connection.execute(
                "SELECT id, tables_version, session_user FROM mekoria.cell"
            ).fetchone()
            if row is None:
                raise ValueError("the database has no cell")
            cell_id, tables_version, role = row
            if tables_version != _TABLES_VERSION:
                message = f"the tables have version {tables_version}"
                raise ValueError(f"{message}, not {_TABLES_VERSION}")
            _refuse_a_wide_reader(self._connection, role)
            self.cell_id = str(cell_id)
            if content is not None and keys is not None:
                directories = Path(content).absolute(), Path(keys).absolute()
                self._vault = Vault(self._connection, self.cell_id, *directories)
        except BaseException:
            self.close()
            raise

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *error: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the connection, and release the locks. This can be done again.

        In a child process made with fork, this does nothing: the connection and the
        locks are those of the parent.
        """
        if os.getpid() != self._process:
            return
        self._connection.close()
        if self._vault is not None:
            self._vault.files.close()

    @contextmanager
    def _as(self, principals: Iterable[Principal]) -> Generator[None]:
        """Work in a transaction in which the database knows the principals."""
        given = list(principals)
        for one in given:
            if not isinstance(one, Principal):
                raise TypeError(f"a {type(one).__name__} is not a Principal")
        setting = json.dumps(
            [
                {
                    "source_id": one.source_id,
                    "kind": one.kind,
                    "principal": one.principal,
                }
                for one in given
            ]
        )
        is_begun = False
        try:
            with self._connection.transaction():
                is_begun = True
                try:
                    # Only for this transaction.
                    self._connection.execute(
                        "SELECT set_config('mekoria.principals', %s, true)", [setting]
                    )
                    yield
                except BaseException as error:
                    if not isinstance(error, Exception):
                        # A rollback could wait for a lock of the driver that the
                        # interrupt left taken.
                        self._connection.close()
                    raise
        finally:
            # The driver can report an interrupt as an error of its own. Then the
            # transaction can still be open. Or if it did not begin, the driver can have
            # a wrong count of them, and refuse each later one.
            status = self._connection.info.transaction_status
            if not is_begun or status != TransactionStatus.IDLE:
                self._connection.close()

    def records(
        self, principals: Iterable[Principal], start: int = 0
    ) -> Iterator[Record]:
        """Yield the records that a person may see, from position start, in the order
        of `seq`.

        principals are those of the person. This reads up to 1,000 records at a time,
        each time with the access lists of that moment, until it gets fewer. So if a
        list changes between two reads, an Edge, a Decision or an Event can come without
        the later Event that withdraws it. To show one of these, take it from `get`,
        `about` or `decisions`.

        Raises ValueError if start is negative.
        """
        if start < 0:
            raise ValueError(f"start is {start}, and the first position is 0")
        given = list(principals)
        while True:
            rows = self._page(given, start)
            for _, body in rows:
                yield read_record(body.encode("utf-8"))
            if len(rows) < _PAGE:
                return
            start = rows[-1][0] + 1

    @_closing
    def _page(self, principals: list[Principal], start: int) -> list[tuple[Any, ...]]:
        with self._as(principals):
            return self._connection.execute(
                """
                SELECT seq, body FROM mekoria.record
                WHERE seq >= %s ORDER BY seq LIMIT %s
                """,
                [start, _PAGE],
            ).fetchall()

    def get(
        self, principals: Iterable[Principal], ids: Iterable[str]
    ) -> dict[str, Record]:
        """Return the records with some ids that a person may see, by their ids.

        An id that is left out can be that of a hidden record, of a withdrawn one or of
        none. Whoever sees a Decision can see the Event that it is about. So if this
        leaves out that Event, someone has withdrawn it because the message never left,
        or the person can no longer see either of the two. `about` with the id of the
        Event tells which: it gives the Event that says who withdrew it, or nothing.
        """
        found = self._valid(
            principals,
            "SELECT id, seq, body FROM mekoria.record WHERE id = ANY(%(ids)s)",
            {"ids": [UUID(id) for id in ids]},
        )
        return {one.id: one for one, is_withdrawn in found if not is_withdrawn}

    def about(
        self, principals: Iterable[Principal], ids: Iterable[str]
    ) -> list[Record]:
        """Return the records about some others that a person may see, in the order of
        `seq`: the Versions of a Document, the Events and Tombstones about a record, the
        Edges from and to a Version, and the Decisions about a Version, a Document or an
        Event.

        ids are those of the others. This leaves out the withdrawn records.
        """
        found = self._valid(
            principals,
            """
            SELECT id, seq, body FROM mekoria.record
            WHERE target_id = ANY(%(ids)s) OR object_id = ANY(%(ids)s)
                OR (document_id = ANY(%(ids)s) AND type = 'version')
            """,
            {"ids": [UUID(id) for id in ids]},
        )
        return [one for one, is_withdrawn in found if not is_withdrawn]

    def decisions(self, principals: Iterable[Principal]) -> Iterator[Decision]:
        """Yield the Decisions that a person may see, the one that was written last
        first. This leaves out the withdrawn ones.

        A reason that someone shared is in the cell as two Decisions, one about the send
        and one about the file. A person who may see both gets only the first one here.
        `get`, `about` and `records` give both.

        The `recorded_at` of a Decision says when it was written. This reads up to 100
        of them at a time, each time with the access lists of that moment.
        """
        given = list(principals)
        before = 2**63 - 1
        # The one about the send comes after the one about the file, so this meets it
        # first.
        shared: set[str] = set()
        while True:
            found = self._valid(
                given,
                """
                SELECT id, seq, body FROM mekoria.record
                WHERE type = 'decision' AND seq < %(before)s
                ORDER BY seq DESC LIMIT %(size)s
                """,
                {"before": before, "size": _FEW},
            )
            for one, is_withdrawn in reversed(found):
                if isinstance(one, Decision) and not is_withdrawn:
                    labels = one.labels.custom
                    if one.id not in shared or SHARED_REASON not in labels:
                        yield one
                    # Another program can give the label any value.
                    if isinstance(id := labels.get(SHARED_AS), str):
                        shared.add(id)
            if len(found) < _FEW:
                return
            before = found[0][0].seq

    @_closing
    def _valid(
        self,
        principals: Iterable[Principal],
        query: LiteralString,
        values: dict[str, Any],
    ) -> list[tuple[Record, bool]]:
        """Return the records of a query in the order of `seq`, each with whether it is
        withdrawn.

        One statement reads them and the Events that withdraw them, so both are read by
        the access lists of one moment. Between two statements, a run could hide the
        records and their Events, and a withdrawn record would look valid.
        """
        statement = (
            "WITH found AS MATERIALIZED (" + query + ")"
            """
            SELECT seq, body, true FROM found
            UNION ALL
            SELECT seq, body, false FROM mekoria.record
            WHERE type = 'event' AND target_id IN (SELECT id FROM found)
            ORDER BY seq
            """
        )
        with self._as(principals):
            rows = self._connection.execute(statement, values).fetchall()
        relabels = Relabels()
        found = []
        for _, body, is_found in rows:
            record = read_record(body.encode("utf-8"))
            if is_found:
                found.append(record)
            else:
                relabels.add(record)
        return [(one, bool(relabels.labels(one).withdrawn)) for one in found]

    @_closing
    def people(
        self, principals: Iterable[Principal], ids: Iterable[str]
    ) -> dict[str, NamedPerson]:
        """Return the Persons that some records name, by their ids: who did something,
        who received it, who gave a reason, who is on an access list.

        ids are those of the records, and not of the Persons. A record that the person
        may not see adds nobody. Nobody sees the record of a Person itself, because it
        has the time of the first item that named them, which can be a hidden one. The
        name and the identifiers are those of that item too.
        """
        wanted = [UUID(id) for id in ids]
        with self._as(principals):
            rows = self._connection.execute(
                "SELECT id, shown FROM mekoria.people(%s, mekoria.principals())",
                [wanted],
            ).fetchall()
        return {str(id): _named_person(shown) for id, shown in rows}

    @_closing
    def visible(self, principals: Iterable[Principal], ids: Iterable[str]) -> set[str]:
        """Return those of some ids that are the id of a record that a person may see.

        An id that is left out can be that of a hidden record or of none. PostgreSQL
        looks at the access list of each record, which takes about 60 microseconds, so
        ask for the Documents and not for all their Versions.
        """
        wanted = [UUID(id) for id in ids]
        with self._as(principals):
            rows = self._connection.execute(
                "SELECT id FROM mekoria.record WHERE id = ANY(%s)", [wanted]
            ).fetchall()
        return {str(id) for [id] in rows}

    @_closing
    def read_content(self, principals: Iterable[Principal], version_id: str) -> bytes:
        """Return the content of a Version that a person may see, after a check of its
        digest.

        Raises ContentUnavailable if the cell does not have the right bytes: its
        `state` says why (section 6.6). Raises ValueError if the person may see no
        Version with this id, whether the cell has it or not, or if the reader was
        opened without the directories of the content.
        """
        vault = self._vault
        if vault is None:
            message = "the reader was opened without the directories of the content"
            raise ValueError(message)
        given = list(principals)
        if not vault.is_begun():
            # The cell keeps no content, and the directory need not exist.
            with self._as(given):
                version = self._version(version_id)
            return vault.read(version, None)
        with vault.in_use():
            with self._as(given):
                version = self._version(version_id)
                kept = vault.find(version_id)
                if kept is None:
                    # A run can have replaced the list between the two statements, which
                    # hides the content too. Then this raises.
                    self._version(version_id)
            return vault.read(version, kept)

    def _version(self, id: str) -> Version:
        row = self._connection.execute(
            "SELECT body FROM mekoria.record WHERE id = %s", [UUID(id)]
        ).fetchone()
        record = None if row is None else read_record(row[0].encode("utf-8"))
        if not isinstance(record, Version):
            raise ValueError(f"the person may see no Version {id}")
        return record
