"""Records go into the store once, in an order with no gap, and stay as they are."""

import contextlib
import errno
import os
import random
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import psycopg
import pytest
from conftest import APP, CELL, OTHER, OWNER, READER, conninfo
from drafts import (
    check_store,
    decision,
    document,
    edge,
    event,
    person,
    relabel,
    scene,
    source,
    tombstone,
    version,
)
from psycopg import errors

from mekoria import ids
from mekoria.errors import LimitReached
from mekoria.models import Document, Embedded, Labels, Person
from mekoria.sdk import Draft
from mekoria.tree import from_text, to_text
from mekoria.values import instant, timestamp
from mekoria_core import Store, create_store
from mekoria_core import store as store_module

# What the store writes


def test_a_new_store_has_no_record(store):
    assert store.cell_id == CELL
    assert store.size() == 0
    assert list(store.records()) == []


def test_the_store_gives_each_record_its_place(store, tmp_path):
    before = time.time_ns()
    first = store.append(scene())
    second = store.append([version(document(source(CELL)), "2")])

    assert [record.seq for record in first + second] == [0, 1, 2, 3, 4]
    assert len({record.recorded_at for record in first}) == 1
    assert len({record.salt for record in first + second}) == 5
    assert before <= instant(first[0].recorded_at) <= time.time_ns()
    assert check_store(store, tmp_path) == first + second


def test_every_type_of_record_but_a_tombstone(store, tmp_path):
    share, someone, file, one = scene()
    two = version(file, "2", b"2")
    sent = event(someone, one, "sent_external", recipients=[someone.id])
    link = edge(CELL, two, one, [sent, share])
    why = decision(someone, sent)

    store.append([share, someone, file, one, two, sent, link, why])

    kinds = {record.type for record in check_store(store, tmp_path)}
    expected = {"source", "person", "document", "version", "event", "edge", "decision"}
    assert kinds == expected


def test_a_text_comes_back_as_it_was(store, tmp_path):
    text = 'a\x00b\x1f\u2028\u00e9e\u0301 最新版_修正 😀 "\\u0000" \\ \r\n'
    share = source(CELL)
    someone = person(share, text)

    store.append([share, someone])

    [_, found] = check_store(store, tmp_path)
    assert isinstance(found, Person)
    assert found.display_name == found.identifiers[0].value == text


@pytest.mark.parametrize("encoding", ["SJIS", "EUC_JP", "SQL_ASCII", "LATIN1"])
def test_another_encoding_of_the_client(encoding, owner, database, app, tmp_path):
    """These read other characters, or none, for some of the text."""
    owner.execute(f"ALTER DATABASE {database} SET client_encoding = '{encoding}'")
    share = source(CELL)
    text = "請求書 ¥1,200‾ ¢£¬ ～－.txt"

    with Store(f"{app} client_encoding={encoding}") as store:
        written = store.append([share, person(share, text), document(share, text)])
        assert check_store(store, tmp_path) == written

    assert written[2].to_dict()["native_id"] == text


def test_the_salts_of_two_stores(store, server, new_database):
    other = conninfo(server, new_database("TEMPLATE prepared"), APP)
    with Store(other) as second:
        salts = [one.salt for each in (store, second) for one in each.append(scene())]
    assert len(set(salts)) == 8


def test_the_records_of_a_range(store, monkeypatch):
    monkeypatch.setattr("mekoria_core.store._PAGE", 3)
    written = store.append(scene(people=6))

    assert len(written) == 9
    assert list(store.records()) == written
    assert list(store.records(2, 8)) == written[2:8]
    assert list(store.records(8, 100)) == written[8:]
    assert list(store.records(5, 5)) == list(store.records(9)) == []
    with pytest.raises(ValueError, match="start is -1"):
        next(store.records(-1))


def test_records_added_while_they_are_read(store, monkeypatch):
    monkeypatch.setattr("mekoria_core.store._PAGE", 1)
    written = store.append(scene())
    reading = store.records()

    first = next(reading)
    store.append([version(document(source(CELL)), "2")])

    assert [first, *reading] == written
    assert store.size() == 5


# The events about the same bytes


def test_the_events_about_the_same_bytes(store):
    share, someone, file, one = scene()
    mail = source(CELL, "mail")
    sender = person(mail)
    attached = document(mail, "1/attachment/2")
    # The other source has the same bytes, and the next version of the file has not.
    copy, two = version(attached, "a"), version(file, "2", b"2")
    store.append([share, someone, file, one, mail, sender, attached, copy, two])
    sent = event(sender, copy, "sent_external", recipients=[sender.id])
    approved, received = event(someone, one), event(sender, copy, "received")
    others = [event(someone, two), event(someone, file)]
    hold = relabel(someone, one, set={"hold": ["case 7"]})
    written = store.append([sent, others[0], approved, hold, others[1], received])

    expected = [written[0], written[2], written[5]]
    assert list(store.events(one.id)) == list(store.events(copy.id)) == expected
    assert list(store.events(two.id)) == [written[1]]


def test_an_event_that_is_withdrawn(store):
    share, someone, file, one = scene()
    sent, approved = event(someone, one, "sent_external"), event(someone, one)
    [*_, first, second] = store.append([share, someone, file, one, sent, approved])
    withdrawn = {"withdrawn": True}

    store.append([relabel(someone, sent, set=withdrawn)])
    assert list(store.events(one.id)) == [second]
    store.append([relabel(someone, approved, set=withdrawn)])
    assert list(store.events(one.id)) == []
    store.append([relabel(someone, sent, unset=["withdrawn"])])
    assert list(store.events(one.id)) == [first]


def test_more_events_than_one_page(store, monkeypatch):
    monkeypatch.setattr("mekoria_core.store._PAGE", 3)
    share, someone, file, one = scene()
    store.append([share, someone, file, one])
    written = store.append([event(someone, one) for _ in range(10)])
    # A whole page is withdrawn, and the next one is not the last.
    withdrawn = [event(someone, one, "created") for _ in range(6)]
    store.append(withdrawn)
    store.append(
        [relabel(someone, each, set={"withdrawn": True}) for each in withdrawn]
    )
    written += store.append([event(someone, one, "modified") for _ in range(2)])
    reading = store.events(one.id)

    first = next(reading)
    # Those that are added meanwhile are not among them, as with `records`.
    store.append([event(someone, one)])

    assert [first, *reading] == written
    assert len(list(store.events(one.id))) == 13


def test_an_event_that_is_added_during_the_search(store, monkeypatch):
    share, someone, file, one = scene()
    [*_, written] = store.append([share, someone, file, one, event(someone, one)])

    def add_first(text: str) -> bytes:
        monkeypatch.undo()
        store.append([event(someone, one)])
        return from_text(text)

    monkeypatch.setattr("mekoria_core.store.from_text", add_first)
    assert list(store.events(one.id)) == [written]
    assert len(list(store.events(one.id))) == 2


@pytest.mark.parametrize("name", ["from_text", "Relabels"])
def test_an_interrupt_during_the_search(name, store, monkeypatch):
    """It comes while the events are searched, or while they are read."""
    share, someone, file, one = scene()
    store.append([share, someone, file, one, event(someone, one)])

    def stop(*_) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(f"mekoria_core.store.{name}", stop)
    with pytest.raises(KeyboardInterrupt):
        next(store.events(one.id))
    assert store._connection.closed


def test_the_events_of_a_version_that_is_not_there(store):
    share, someone, file, one = scene()
    store.append([share, someone, file, one])
    assert list(store.events(one.id)) == []
    for id in (file.id, version(file, "2").id):
        with pytest.raises(ValueError, match=f"the cell has no Version {id}"):
            next(store.events(id))


def test_the_clock_goes_back(store, tmp_path, monkeypatch):
    """A record has the time of the clock, also if it is earlier (section 3.5)."""
    store.append(scene())
    earlier = time.time_ns() - 10**15
    monkeypatch.setattr(time, "time_ns", lambda: earlier)

    [late] = store.append([version(document(source(CELL)), "2")])

    assert late.recorded_at == timestamp(earlier)
    check_store(store, tmp_path)


# What it leaves out


def test_a_record_is_written_once(store):
    drafts = scene()
    written = store.append(drafts)
    changed = version(document(source(CELL)), data=b"other bytes")

    assert store.append(drafts) == []
    assert store.append([changed]) == []
    assert store.append([]) == []
    assert list(store.records()) == written


def test_a_draft_given_twice_is_written_once(store, tmp_path):
    share, someone, *_ = scene()
    written = store.append([share, share, someone, someone, share])

    assert [record.type for record in written] == ["source", "person"]
    check_store(store, tmp_path)


def test_the_connection_is_lost_before_the_end(store, owner, app, monkeypatch):
    insert = store_module._insert

    def insert_and_lose(connection, records):
        insert(connection, records)
        process = connection.info.backend_pid
        owner.execute("SELECT pg_terminate_backend(%s, 10000)", [process])

    monkeypatch.setattr(store_module, "_insert", insert_and_lose)
    drafts = scene()
    with pytest.raises(psycopg.OperationalError):
        store.append(drafts)
    monkeypatch.undo()

    with Store(app) as other:
        assert other.size() == 0
        assert len(other.append(drafts)) == 4
        assert other.append(drafts) == []


@pytest.mark.parametrize(
    ("close", "message"),
    [
        (Store.close, "The store was closed"),
        # The driver gives no error then.
        (lambda store: store._connection.close(), "the last write may have failed"),
    ],
)
def test_the_store_is_closed_before_the_end(close, message, store, app, monkeypatch):
    insert = store_module._insert

    def insert_and_close(connection, records):
        insert(connection, records)
        close(store)

    monkeypatch.setattr(store_module, "_insert", insert_and_close)
    drafts = scene()
    with pytest.raises(psycopg.OperationalError, match=message):
        store.append(drafts)
    assert store._connection.closed
    monkeypatch.undo()

    with Store(app) as other:
        assert other.size() == 0
        assert len(other.append(drafts)) == 4


@pytest.mark.parametrize("gets_it", ["nothing", "a socket", "a pipe"])
def test_the_number_of_the_socket_is_free_again(gets_it, store, monkeypatch):
    """The method can close the connection while another thread closes the store, and
    another file can get the number. It stays as it is, and no copy of it stays."""
    if gets_it == "a pipe":
        reader, writer = os.pipe()
    else:
        reader, writer = (one.detach() for one in socket.socketpair())
    number, dup = store._connection.fileno(), os.dup

    def late(wanted: int) -> int:
        store._connection.close()
        if gets_it != "nothing":
            os.dup2(writer, wanted)
        return dup(wanted)

    with monkeypatch.context() as patch:
        patch.setattr(os, "dup", late)
        store._hang_up()
    if gets_it != "nothing":
        os.close(number)
    os.write(writer, b"still open")
    os.close(writer)
    # Without this, the second read would wait for ever if a copy is open.
    os.set_blocking(reader, False)
    assert [os.read(reader, 100), os.read(reader, 100)] == [b"still open", b""]
    os.close(reader)
    store._hang_up()


def use_and_wait(store: Store, owner: psycopg.Connection) -> threading.Thread:
    """Start a thread that waits in `append` for a lock that the owner has."""

    def use() -> None:
        with contextlib.suppress(psycopg.OperationalError):
            store.append(scene())

    owner.execute("SELECT pg_advisory_lock(%s)", [int.from_bytes(b"mekoria")])
    thread = threading.Thread(target=use, daemon=True)
    thread.start()
    waiting = "SELECT count(*) FROM pg_locks WHERE NOT granted"
    while owner.execute(waiting).fetchone() == (0,):
        assert thread.is_alive()
        time.sleep(0.01)
    return thread


def test_a_store_is_closed_without_a_free_descriptor(store, owner, monkeypatch):
    thread = use_and_wait(store, owner)

    def full(number: int) -> int:
        raise OSError(errno.EMFILE, os.strerror(errno.EMFILE))

    with monkeypatch.context() as patch:
        patch.setattr(os, "dup", full)
        with pytest.raises(OSError, match="Too many open files"):
            store.close()
    assert thread.is_alive()
    store.close()
    thread.join(10)
    assert not thread.is_alive()
    assert store._connection.closed


def test_a_second_thread_writes_while_the_first_one_waits(store, owner, monkeypatch):
    """This is not allowed. But the driver must not lose its socket during a wait: the
    next connection of the program can get the same number."""
    connection, was_waiting = store._connection, []
    close = connection.close

    def look() -> None:
        # The driver has its lock while it waits for an answer.
        was_waiting.append(connection.lock.locked())
        close()

    monkeypatch.setattr(connection, "close", look)
    thread = use_and_wait(store, owner)
    with pytest.raises(psycopg.OperationalError, match="the connection is closed"):
        store.append(scene())
    thread.join(10)
    assert not thread.is_alive()
    assert connection.closed and not any(was_waiting)


def test_an_interrupt_between_two_records(store):
    store.append(scene())
    records = store.records()
    next(records)
    with pytest.raises(KeyboardInterrupt):
        records.throw(KeyboardInterrupt)
    assert store.size() == 4


@pytest.mark.parametrize("is_busy", [False, True])
@pytest.mark.parametrize("error", [KeyboardInterrupt, psycopg.OperationalError])
def test_an_error_right_before_the_commit(error, is_busy, store, app, monkeypatch):
    """The transaction is still open then, or the connection waits for an answer. What
    the store wrote next would be lost when it is closed. The driver can report an
    interrupt as an error of its own."""

    def stop(transaction, *_):
        if is_busy:
            transaction.connection.pgconn.send_query(b"SELECT 1")
        raise error

    drafts = scene()
    with monkeypatch.context() as patch:
        patch.setattr(psycopg.Transaction, "__exit__", stop)
        with pytest.raises(error):
            store.append(drafts)
    for again in (store.size, lambda: store.append(drafts)):
        with pytest.raises(psycopg.OperationalError, match="the connection is closed"):
            again()

    with Store(app) as other:
        assert other.size() == 0
        assert len(other.append(drafts)) == 4


def test_a_transaction_that_does_not_begin(store, monkeypatch):
    """The driver reports an interrupt then as an error of its own. It can have a wrong
    count of the open transactions after that, and refuse each later one."""

    def stop(transaction):
        raise psycopg.transaction.OutOfOrderTransactionNesting

    with monkeypatch.context() as patch:
        patch.setattr(psycopg.Transaction, "__enter__", stop)
        with pytest.raises(psycopg.Error):
            store.append(scene())
    with pytest.raises(psycopg.OperationalError, match="the connection is closed"):
        store.append(scene())


# What it refuses


def refused(store: Store, drafts: list[Draft], message: str) -> None:
    """Check that the store refuses all the drafts, and goes on after it."""
    size = store.size()
    with pytest.raises(ValueError, match=message):
        store.append(drafts)
    assert store.size() == size
    [added] = store.append([person(source(CELL), ids.uuid7())])
    assert added.seq == size


def test_a_name_of_a_record_that_is_not_there(store):
    share, someone, file, one = scene()
    store.append([share])

    refused(store, [file, version(document(share, "b.txt"))], "document_id names")
    # The one that it names comes later.
    refused(store, [one, file], "document_id names")
    refused(store, [file, one, event(someone, one)], "actor_id names")


def test_a_name_of_a_record_of_another_type(store):
    share, someone, file, one = scene()
    store.append([share, someone, file, one])

    refused(store, [event(file, one)], "actor_id names a record of type document")
    refused(store, [event(someone, someone)], "target_id names a record of type person")
    refused(store, [edge(CELL, one, file, [one])], "object_id names a record of type")


def test_a_relabeled_event_can_name_any_record(store, tmp_path):
    drafts = [share, someone, file, one] = scene()
    internal = {"confidentiality": "internal"}

    store.append(drafts + [relabel(someone, target, set=internal) for target in drafts])

    check_store(store, tmp_path)


def test_only_a_version_or_a_document_gets_a_hold(store, tmp_path):
    share, someone, file, one = scene()
    two = version(file, "2", b"2")
    sent = event(someone, one, "sent_external", recipients=[someone.id])
    link = edge(CELL, two, one, [sent])
    why = decision(someone, sent)
    store.append([share, someone, file, one, two, sent, link, why])
    hold = {"hold": ["case 7"]}

    for target in (share, someone, sent, link, why):
        message = "it gives a hold to a record of type"
        refused(store, [relabel(someone, target, set=hold)], message)
    for target in (file, one):
        store.append([relabel(someone, target, set=hold)])
    store.append([relabel(someone, share, unset=["hold"])])
    check_store(store, tmp_path)


def test_only_some_records_can_be_withdrawn(store, tmp_path):
    """An Edge, a Decision, or an Event that is neither relabeled nor embedded, and only
    through a relabeled Event (section 3.4)."""
    share, someone, file, one = scene()
    two = version(file, "2", b"2")
    sent = event(someone, one, "sent_external", recipients=[someone.id])
    link = edge(CELL, two, one, [sent])
    why = decision(someone, sent)
    held = relabel(someone, one, set={"hold": ["case 7"]})
    store.append([share, someone, file, one, two, sent, link, why, held])
    withdrawn = {"withdrawn": True}
    pointer = Embedded(digest=two.fields["content"].digest)
    embedded = Draft(
        event(someone, two).model,
        ids.embedded_id(CELL, two.id),
        {**event(someone, two, "embedded").fields, "content": pointer},
    )

    for target in (share, someone, file, one):
        name = target.model.model_fields["type"].default
        message = f"it withdraws a record of type {name}$"
        refused(store, [relabel(someone, target, set=withdrawn)], message)
    message = "it withdraws a record of type event with the action"
    refused(store, [relabel(someone, held, set=withdrawn)], f"{message} relabeled")
    # The target can come before the Event in the same call.
    message = f"{message} embedded"
    refused(store, [embedded, relabel(someone, embedded, set=withdrawn)], message)
    as_written = version(file, "3", labels=Labels(withdrawn=True))
    refused(store, [as_written], "only a relabeled Event can give the label withdrawn")

    for target in (link, why, sent):
        store.append([relabel(someone, target, set=withdrawn)])
    approved = event(someone, two)
    store.append([approved, relabel(someone, approved, set=withdrawn)])
    store.append([relabel(someone, link, unset=["withdrawn"])])
    store.append([relabel(someone, share, unset=["withdrawn"])])
    check_store(store, tmp_path)


def test_an_id_that_a_record_of_another_type_has(store):
    share, someone, *_ = scene()
    store.append([share, someone])
    document = Draft(Document, someone.id, {"source_id": share.id, "native_id": "a"})

    refused(store, [document], "is the id of a person")


def test_append_does_not_change_the_content(store):
    share, someone, file, one = scene()
    store.append([share, someone, file, one])
    pointer = Embedded(digest=one.fields["content"].digest)
    embedded = Draft(
        event(someone, one).model,
        ids.embedded_id(CELL, one.id),
        {**event(someone, one, "embedded").fields, "content": pointer},
    )

    for draft in (
        version(file, "2", content=pointer),
        embedded,
        tombstone(someone, one),
    ):
        refused(store, [draft], "only run, embed and destroy change the content")


def test_a_record_that_the_models_refuse(store):
    share, someone, file, one = scene()
    store.append([share, someone, file])

    refused(store, [one, version(file, "2", location=None)], "location")
    refused(store, [Draft(one.model, ids.uuid5(CELL, "x"), one.fields)], "id")
    refused(store, [Draft(one.model, "no id", one.fields)], "UUID")


def test_a_record_over_the_limits(store):
    share, _, file, _ = scene()
    store.append([share, file])
    labels = Labels.model_validate({"x-many": [0] * 100_001})

    with pytest.raises(LimitReached):
        store.append([version(file, labels=labels)])
    assert store.size() == 2


# Several writers


def test_several_stores_write_at_the_same_time(store, app, tmp_path):
    store.append(scene())
    file = document(source(CELL))

    def write(writer: int) -> None:
        with Store(app) as other:
            for number in range(15):
                name = f"{writer}-{number}"
                # Each writer also writes one that all of them write.
                other.append([version(file, name), version(file, f"all-{number}")])
                with pytest.raises(ValueError, match="names"):
                    other.append([version(document(source(CELL), "none"), name)])

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(write, range(8)))

    assert len(check_store(store, tmp_path)) == 4 + 8 * 15 + 15


def test_a_role_that_has_another_isolation_level(store, owner, app, tmp_path):
    owner.execute(f"ALTER ROLE {APP} SET default_transaction_isolation = serializable")
    try:
        test_several_stores_write_at_the_same_time(store, app, tmp_path)
    finally:
        owner.execute(f"ALTER ROLE {APP} RESET default_transaction_isolation")


# The database


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE mekoria.record SET body = '{}'",
        "UPDATE mekoria.record SET seq = 9 WHERE seq = 1",
        "DELETE FROM mekoria.record",
        "TRUNCATE mekoria.record",
        "DROP TABLE mekoria.record",
        "ALTER TABLE mekoria.record DISABLE TRIGGER ALL",
        "CREATE TABLE mekoria.other ()",
        "UPDATE mekoria.cell SET id = gen_random_uuid()",
        "DELETE FROM mekoria.cell",
        "DELETE FROM mekoria.connector_cursor",
    ],
)
def test_the_app_cannot_change_a_record(statement, store, app):
    store.append(scene())
    with psycopg.connect(app) as connection:
        with pytest.raises(errors.InsufficientPrivilege):
            connection.execute(statement)


def test_the_hash_of_each_leaf_is_saved(store, owner):
    written = store.append(scene())

    rows = owner.execute("SELECT leaf_hash FROM mekoria.record ORDER BY seq")

    assert [to_text(hash) for [hash] in rows] == [one.leaf_hash() for one in written]


def test_the_database_refuses_a_second_record_with_an_id(store, app):
    [share, *_] = store.append(scene())
    with psycopg.connect(app) as connection:
        with pytest.raises(errors.UniqueViolation, match="record_id_key"):
            connection.execute(
                """
                INSERT INTO mekoria.record (seq, id, type, body, leaf_hash)
                SELECT 4, id, type, body, leaf_hash FROM mekoria.record WHERE id = %s
                """,
                [share.id],
            )


def test_the_database_refuses_a_gap(store, app):
    store.append(scene())
    with psycopg.connect(app, autocommit=True) as connection:
        for seq, error in (
            (5, errors.ForeignKeyViolation),
            (3, errors.UniqueViolation),
            (-1, errors.CheckViolation),
        ):
            with pytest.raises(error):
                connection.execute(
                    """
                    INSERT INTO mekoria.record (seq, id, type, body, leaf_hash)
                    VALUES (%s, gen_random_uuid(), 'source', '{}', %s)
                    """,
                    [seq, b"0" * 64],
                )


def test_a_record_that_the_database_leaves_out(store, owner):
    owner.execute(
        """
        CREATE FUNCTION skip() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN
            IF new.seq = 3 THEN RETURN NULL; END IF;
            RETURN new;
        END'
        """
    )
    owner.execute(
        """
        CREATE TRIGGER skip BEFORE INSERT ON mekoria.record
        FOR EACH ROW EXECUTE FUNCTION skip()
        """
    )
    with pytest.raises(RuntimeError, match="added 3 of 4 records"):
        store.append(scene())
    assert store.size() == 0


def test_the_permissions_of_the_app_and_the_reader(owner):
    rows = owner.execute(
        """
        SELECT coalesce(rolname, 'PUBLIC'), name, privilege_type
        FROM (
            SELECT relname, relacl FROM pg_class
            WHERE relnamespace = 'mekoria'::regnamespace
            UNION ALL
            SELECT relname || '.' || attname, attacl
            FROM pg_attribute JOIN pg_class ON attrelid = pg_class.oid
            WHERE relnamespace = 'mekoria'::regnamespace
            UNION ALL
            SELECT nspname, nspacl FROM pg_namespace WHERE nspname = 'mekoria'
            UNION ALL
            SELECT proname || '()', coalesce(proacl, acldefault('f', proowner))
            FROM pg_proc WHERE pronamespace = 'mekoria'::regnamespace
        ) AS of (name, acl), aclexplode(acl)
        LEFT JOIN pg_roles ON pg_roles.oid = grantee
        WHERE grantee <> (SELECT oid FROM pg_roles WHERE rolname = %s)
        """,
        [OWNER],
    )
    assert set(rows) == {
        (APP, "mekoria", "USAGE"),
        (APP, "cell", "SELECT"),
        (APP, "record", "SELECT"),
        (APP, "record", "INSERT"),
        (APP, "export", "SELECT"),
        (APP, "export", "INSERT"),
        (APP, "connector_cursor", "SELECT"),
        (APP, "connector_cursor", "INSERT"),
        (APP, "connector_cursor", "UPDATE"),
        (APP, "content", "SELECT"),
        (APP, "content", "INSERT"),
        (APP, "content_store", "SELECT"),
        (APP, "content_store", "INSERT"),
        (APP, "content_store.master_key_id", "UPDATE"),
        (APP, "content_store.records_key", "UPDATE"),
        (APP, "content_key", "SELECT"),
        (APP, "content_key", "INSERT"),
        (APP, "content_key", "DELETE"),
        (APP, "destruction", "SELECT"),
        (APP, "destruction", "INSERT"),
        (APP, "destruction", "DELETE"),
        (APP, "access", "SELECT"),
        (APP, "access", "INSERT"),
        (APP, "access", "UPDATE"),
        (APP, "access_check", "SELECT"),
        (APP, "access_check", "INSERT"),
        (APP, "access_check", "UPDATE"),
        (APP, "access_entry", "SELECT"),
        (APP, "access_entry", "INSERT"),
        (APP, "access_entry", "DELETE"),
        (READER, "mekoria", "USAGE"),
        (READER, "cell", "SELECT"),
        (READER, "record", "SELECT"),
        (READER, "content", "SELECT"),
        (READER, "content_store", "SELECT"),
        (READER, "content_key", "SELECT"),
        (READER, "may_read()", "EXECUTE"),
        (READER, "may_read_all()", "EXECUTE"),
        (READER, "may_read_record()", "EXECUTE"),
        (READER, "people()", "EXECUTE"),
        # It gives the setting of the caller's own transaction.
        ("PUBLIC", "principals()", "EXECUTE"),
    }


def test_the_policies_of_row_level_security(owner):
    rows = owner.execute(
        """
        SELECT polrelid::regclass::text, polname, polcmd, rolname,
            pg_get_expr(polqual, polrelid)
        FROM pg_policy, unnest(polroles) AS role JOIN pg_roles ON pg_roles.oid = role
        """
    )
    may_read = "mekoria.may_read(document_id, mekoria.principals())"
    named = "document_id, other_document_ids, mekoria.principals()"
    may_read_record = f"mekoria.may_read_record({named})"
    assert sorted(rows) == [
        ("mekoria.content", "app", "*", APP, "true"),
        ("mekoria.content", "reader", "r", READER, may_read),
        ("mekoria.content_key", "app", "*", APP, "true"),
        (
            "mekoria.content_key",
            "reader",
            "r",
            READER,
            "(version_id IN ( SELECT c.version_id\n   FROM mekoria.content c))",
        ),
        ("mekoria.record", "app", "*", APP, "true"),
        ("mekoria.record", "reader", "r", READER, may_read_record),
    ]
    [(secured,)] = owner.execute(
        """
        SELECT array_agg(relname::text ORDER BY relname) FROM pg_class
        WHERE relnamespace = 'mekoria'::regnamespace AND relrowsecurity
        """
    ).fetchall()
    assert secured == ["content", "content_key", "record"]


def test_the_policy_of_the_records_is_part_of_the_query(server, database):
    """If PostgreSQL called the function for each row, a read would take six times as
    long."""
    with psycopg.connect(conninfo(server, database, READER)) as connection:
        plan = connection.execute("EXPLAIN SELECT seq FROM mekoria.record").fetchall()
    text = "\n".join(line for [line] in plan)
    assert "mekoria.may_read(document_id" in text and "may_read_record" not in text


# What makes a role able to change or remove a record, for the role app.
TOO_MUCH = {
    "update": ["GRANT UPDATE ON mekoria.record TO app"],
    "update of a column": ["GRANT UPDATE (body) ON mekoria.record TO app"],
    "delete": ["GRANT DELETE ON mekoria.record TO app"],
    "truncate": ["GRANT TRUNCATE ON mekoria.record TO app"],
    "trigger": ["GRANT TRIGGER ON mekoria.record TO app"],
    "for everyone": ["GRANT DELETE ON mekoria.record TO PUBLIC"],
    "delete of an export": ["GRANT DELETE ON mekoria.export TO app"],
    "update of an export": ["GRANT UPDATE (size) ON mekoria.export TO app"],
    "delete of an embedded Version": ["GRANT DELETE ON mekoria.content TO app"],
    "owner of the table of exports": [
        "ALTER TABLE mekoria.export OWNER TO app",
        "REVOKE ALL ON mekoria.export FROM app",
    ],
    "owner of the table": [
        "ALTER TABLE mekoria.record OWNER TO app",
        "REVOKE ALL ON mekoria.record FROM app",
        "GRANT SELECT, INSERT ON mekoria.record TO app",
    ],
    "owner of the schema": ["ALTER SCHEMA mekoria OWNER TO app"],
    "owner of the database": ["ALTER DATABASE {database} OWNER TO app"],
    "creator of roles": ["ALTER ROLE app CREATEROLE"],
    "superuser": ["ALTER ROLE app SUPERUSER"],
    "member of another role": [
        "GRANT DELETE ON mekoria.record TO other",
        "ALTER ROLE app NOINHERIT",
        "GRANT other TO app",
    ],
    "programs of the server": ["GRANT pg_execute_server_program TO app"],
    "reads files of the server": ["GRANT pg_read_server_files TO app"],
    "writes files of the server": ["GRANT pg_write_server_files TO app"],
}


@pytest.mark.parametrize("statements", TOO_MUCH.values(), ids=TOO_MUCH)
def test_a_role_that_can_change_a_record(statements, owner, database, app):
    try:
        for statement in statements:
            owner.execute(statement.format(database=database))
        with pytest.raises(ValueError, match="role app can change or remove a record"):
            Store(app)
    finally:
        owner.execute("ALTER ROLE app NOSUPERUSER NOCREATEROLE INHERIT")
        owner.execute(
            """
            REVOKE other, pg_execute_server_program, pg_read_server_files,
                pg_write_server_files FROM app
            """
        )


@pytest.mark.parametrize("setting", ["role", "session_authorization"])
def test_the_owner_that_acts_as_the_app(setting, server, database):
    owner = conninfo(server, database)
    with pytest.raises(ValueError, match="can change or remove a record"):
        Store(f"{owner} options='-c {setting}=app'")


def test_a_member_of_the_role_of_the_app(owner, server, database, tmp_path):
    owner.execute(f"GRANT {APP} TO {OTHER}")
    try:
        with Store(conninfo(server, database, OTHER)) as store:
            store.append(scene())
            check_store(store, tmp_path)
    finally:
        owner.execute(f"REVOKE {APP} FROM {OTHER}")


def test_a_store_that_does_not_open_closes_its_connection(owner, app, monkeypatch):
    opened = []
    connect = psycopg.connect
    monkeypatch.setattr(
        psycopg, "connect", lambda *a, **b: opened.append(connect(*a, **b)) or opened[0]
    )
    owner.execute(f"GRANT DELETE ON mekoria.record TO {APP}")
    with pytest.raises(ValueError):
        Store(app)
    assert [connection.closed for connection in opened] == [True]


def test_no_search_reads_the_whole_table(store, owner):
    """The table grows after PostgreSQL has looked at it. It was small then, and all of
    its Events were about one Version."""
    [_, someone, file, one] = drafts = scene()
    store.append(drafts + [event(someone, one) for _ in range(100)])
    owner.execute("VACUUM ANALYZE mekoria.record")
    for start in range(1000, 3000, 100):
        names = [str(start + number) for number in range(100)]
        versions = [version(file, name, name.encode()) for name in names]
        store.append([*versions, *(event(someone, one) for one in versions[:10])])

    def rows_read() -> tuple[int, int]:
        """Return how many rows were read without an index, and with one."""
        store._connection.execute("SELECT pg_stat_force_next_flush()")
        return owner.execute(
            """
            SELECT seq_tup_read, idx_tup_fetch FROM pg_stat_user_tables
            WHERE relname = 'record'
            """
        ).fetchone()

    # PostgreSQL can read all of a small table to look for many ids at once, so this
    # is about 10 rows for each record. With one plan for all it is about 1,000.
    before = rows_read()
    assert before[0] < 100 * store.size()
    # The cell has 300 Events, and one about this Version.
    assert len(list(store.events(versions[0].id))) == 1
    assert sum(rows_read()) - sum(before) < 10


def test_a_store_does_not_open_tables_of_another_version(owner, app):
    owner.execute("UPDATE mekoria.cell SET tables_version = 3")
    with pytest.raises(ValueError, match="version 3, not 8"):
        Store(app)


def test_a_store_that_is_closed(app):
    with Store(app) as store:
        pass
    with pytest.raises(psycopg.OperationalError):
        store.size()


# The tables


def test_a_cell_gets_a_new_id(server, new_database):
    name = new_database()
    cell = create_store(conninfo(server, name), app_role=APP)
    with Store(conninfo(server, name, APP)) as store:
        assert store.cell_id == cell != CELL
        share, *_ = store.append([source(cell)])
        assert share.cell_id == cell


def test_a_database_has_one_cell(server, database, owner):
    with pytest.raises(errors.DuplicateSchema):
        create_store(conninfo(server, database), app_role=APP)
    with pytest.raises(errors.UniqueViolation):
        owner.execute(
            """
            INSERT INTO mekoria.cell (id, tables_version, access_max_age_ns)
            VALUES (%s, 1, 1)
            """,
            [CELL],
        )


def test_nothing_is_made_if_the_tables_cannot_be(server, new_database):
    latin = new_database("ENCODING 'LATIN1' TEMPLATE template0")
    utf8 = new_database()
    for name, options, error in (
        (latin, {"app_role": APP}, ValueError),
        (utf8, {"app_role": "nobody"}, errors.UndefinedObject),
        (utf8, {"app_role": "public"}, errors.UndefinedObject),
        (utf8, {"app_role": OWNER}, ValueError),
        (utf8, {"app_role": APP, "reader_role": APP}, ValueError),
        (utf8, {"app_role": APP, "reader_role": OWNER}, ValueError),
        (utf8, {"app_role": APP, "reader_role": "nobody"}, errors.UndefinedObject),
        (utf8, {"app_role": APP, "access_max_age": timedelta(0)}, ValueError),
        (utf8, {"app_role": APP, "cell_id": ids.uuid5(CELL, "x")}, ValueError),
        (utf8, {"app_role": APP, "cell_id": CELL.replace("d", "D")}, ValueError),
    ):
        with pytest.raises(error):
            create_store(conninfo(server, name), **options)
        with psycopg.connect(conninfo(server, name)) as connection:
            [found] = connection.execute("SELECT to_regnamespace('mekoria')").fetchone()
            assert found is None


# All together


@pytest.mark.parametrize("seed", range(20))
def test_a_store_that_follows_the_rules_exports_a_valid_series(seed, store, tmp_path):
    rng = random.Random(seed)
    share = source(CELL)
    people, files = [person(share)], [document(share)]
    versions = [version(files[0], "0")]
    waiting: list[Draft] = [share, *people, *files, *versions]
    for number in range(1, rng.randrange(20, 80)):
        someone, file, one = map(rng.choice, (people, files, versions))
        kind = rng.randrange(8)
        if kind == 0:
            people.append(person(share, f"{number}@example.com"))
            waiting.append(people[-1])
        elif kind == 1:
            files.append(document(share, f"{number}.txt"))
            waiting.append(files[-1])
        elif kind in (2, 3):
            versions.append(version(file, str(number), rng.randbytes(2)))
            waiting.append(versions[-1])
        elif kind == 4:
            waiting.append(event(someone, rng.choice([file, one])))
        elif kind == 5:
            waiting.append(decision(someone, rng.choice([file, one])))
        elif kind == 6:
            labels = {"confidentiality": rng.choice(["public", "restricted"])}
            waiting.append(relabel(someone, rng.choice([share, someone]), set=labels))
        elif len(versions) > 1:
            waiting.append(edge(CELL, *rng.sample(versions, 2), [someone, file]))
        if rng.random() < 0.3:
            store.append(waiting)
            # Some are given again later.
            waiting = rng.sample(waiting, min(2, len(waiting)))
    store.append(waiting)

    check_store(store, tmp_path)
