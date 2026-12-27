"""What a person sees of the links, the reasons and the people."""

import json
import random
from dataclasses import replace
from typing import Any
from uuid import UUID

import psycopg
import pytest
import test_access
import test_triage
from conftest import APP, CELL, READER, conninfo
from test_access import (
    ALICE,
    BOB,
    DAY_NS,
    REQUEST,
    SOURCE,
    decision,
    document_of,
    event,
    given,
    person,
    version_of,
)
from test_run import Fixed, someone
from test_series import move, send_two
from test_texts import day, quote

from mekoria import ids
from mekoria.labels import Relabels
from mekoria.models import (
    Decision,
    Document,
    Edge,
    Event,
    Identifier,
    Person,
    Record,
    Tombstone,
    Version,
)
from mekoria.sdk import Draft, FoundEvent, FoundPerson
from mekoria.values import sha512
from mekoria_core import (
    FileQuestion,
    NamedPerson,
    Reader,
    Store,
    report,
    restore_store,
)

desk, reader = test_triage.desk, test_access.reader
PEOPLE = {"alice": ALICE, "bob": BOB}


# The rules, compared with a model of them


def claim(
    rng: random.Random,
    who: str,
    files: list[str],
    subjects: list[str],
    names: list[str],
) -> Draft:
    """An Edge or a Decision of a person, of a rule or of other software. files are the
    ids of Versions, subjects those of what a Decision can be about, and names those of
    any records, for the evidence."""
    evidence = [{"record_id": rng.choice(names)} for _ in range(rng.randrange(3))]
    if rng.random() < 0.5:
        reason: dict[str, Any] = {"kind": "stated", "text": "x", "stated_by": who}
        if evidence:
            reason = {"kind": "inferred", "text": "x", "confidence": "low"}
            reason["evidence"] = evidence
        fields = {"subject_id": rng.choice(subjects), "statement": "x"}
        return Draft(Decision, ids.uuid7(), fields | {"reason": reason})
    [subject, object] = rng.sample(files, 2)
    fields = {
        "relation": "derived_from",
        "subject_id": subject,
        "object_id": object,
        "decided_by": {"kind": "person", "person_id": who},
        "evidence": evidence or [{"description": "x"}],
    }
    if rng.random() < 0.7:
        return Draft(Edge, ids.uuid7(), fields)
    fields["decided_by"] = {"kind": "rule", "rule": "name", "rule_version": "1"}
    id = ids.edge_id(CELL, "derived_from", subject, object, "name")
    return Draft(Edge, id, fields)


def shared_reason(file: str, sent: str, who: str) -> list[Draft]:
    """The two Decisions of a reason that a person shared."""
    shared = decision(file, who)
    labels: dict[str, dict[str, Any]] = {
        file: {"x-shared-reason": True},
        sent: {"x-shared-as": shared.id},
    }
    return [
        replace(one, fields={**one.fields, "labels": labels[one.fields["subject_id"]]})
        for one in (shared, decision(sent, who))
    ]


def seen_by(who: str, records: list[Record], lists: dict[str, list[str]]) -> set[str]:
    """The ids of the records that a person sees. lists has who can read each file."""
    documents = {document_of(name) for name, people in lists.items() if who in people}
    persons = {one.id for one in records if isinstance(one, Person)}
    found: set[str] = set()
    for one in records:
        match one:
            case Document():
                is_seen = one.id in documents
            case Version():
                is_seen = one.document_id in documents
            case Event() | Tombstone():
                is_seen = one.target_id in found
            case Edge():
                named = {each.record_id for each in one.evidence} - {None} - persons
                is_seen = {one.subject_id, one.object_id, *named} <= found
                is_seen = is_seen and one.decided_by.kind == "person"
            case Decision():
                is_seen = one.subject_id in found and one.reason.kind == "stated"
            case _:
                is_seen = False
        if is_seen:
            found.add(one.id)
    return found


def check_reader(
    rng: random.Random, store: Store, reader: Reader, lists: dict[str, list[str]]
) -> None:
    """Compare each method of a reader with the model."""
    records = list(store.records())
    relabels = Relabels()
    for one in records:
        relabels.add(one)
    withdrawn = {one.id for one in records if relabels.labels(one).withdrawn}
    names = {
        one.id: NamedPerson(one.display_name, one.identifiers)
        for one in records
        if isinstance(one, Person)
    }
    everything = [one.id for one in records]
    for who, principals in PEOPLE.items():
        seen = seen_by(who, records, lists)
        valid = [one for one in records if one.id in seen - withdrawn]

        assert [one.id for one in reader.records(principals)] == [
            id for id in everything if id in seen
        ]
        assert reader.get(principals, everything) == {one.id: one for one in valid}
        reasons = [one for one in reversed(valid) if isinstance(one, Decision)]
        shared = {one.labels.custom.get("x-shared-as") for one in reasons}
        assert list(reader.decisions(principals)) == [
            one for one in reasons if one.id not in shared
        ]
        asked = set(rng.sample(everything, 9))
        fields = ("target_id", "subject_id", "object_id")
        assert reader.about(principals, asked) == [
            one
            for one in valid
            if asked & {getattr(one, field, None) for field in fields}
            or (isinstance(one, Version) and one.document_id in asked)
        ]
        bodies = [one.to_json() for one in records if one.id in seen]
        assert reader.people(principals, seen) == {
            id: name for id, name in names.items() if any(id in body for body in bodies)
        }
        assert reader.people(principals, set(everything) - seen) == {}


def tables(server: str, database: str) -> list[tuple[Any, ...]]:
    with psycopg.connect(conninfo(server, database)) as connection:
        return connection.execute(
            "SELECT * FROM mekoria.record ORDER BY seq"
        ).fetchall()


@pytest.mark.parametrize("seed", range(20))
def test_a_reader_follows_the_rules(
    seed, app, server, database, new_database, tmp_path, monkeypatch
):
    monkeypatch.setattr("mekoria_core.restore._PAGE", 7)
    monkeypatch.setattr("mekoria_core.reader._FEW", 3)
    rng = random.Random(seed)
    kept = {"content": tmp_path / "content", "keys": tmp_path / "keys"}
    connector = Fixed()

    def run() -> dict[str, list[str]]:
        """Give each file a list of its own, and return the lists."""
        lists = {
            f"{number}.txt": [who for who in PEOPLE if rng.random() < 0.7]
            for number in range(5)
        }
        connector.found = [given(name, *who) for name, who in lists.items()]
        store.run(connector, keeps=lambda _: True)
        return lists

    with (
        Store(app, **kept) as store,
        Reader(conninfo(server, database, READER)) as reader,
    ):
        lists = run()
        some = [person(f"{number}@example.com") for number in range(3)]
        store.append(some[:2])
        files = [version_of(name) for name in lists]
        [gone] = store.destroy([files[0]], actor_id=some[0].id, policy=REQUEST)
        # What an Event or a Decision can be about.
        subjects = [*files, *map(document_of, lists)]
        names = [*subjects, *files, gone.id, SOURCE, *(one.id for one in some[:2])]
        events: list[str] = []
        claims: list[str] = []
        withdrawn: list[str] = []
        waiting = some[2:]
        for turn in range(60):
            who = rng.choice(some).id
            kind = rng.random()
            if turn % 10 == 5:
                one = person(f"{turn}@example.com")
                names += [one.id] * 5
            elif kind < 0.25:
                one = event(who, rng.choice(subjects), "approved")
                events.append(one.id)
            elif withdrawn and kind < 0.3:
                # Someone took the label off again.
                fields = {"action": "relabeled", "actor_id": who}
                fields["target_id"] = rng.choice(withdrawn)
                fields["changes"] = {"unset": ["withdrawn"]}
                one = Draft(Event, ids.uuid7(), fields)
            elif withdrawn and kind < 0.35:
                # Another label changes nothing about this one.
                target = rng.choice(withdrawn)
                one = event(who, target, "relabeled", confidentiality="internal")
            elif claims and kind < 0.5:
                withdrawn.append(rng.choice(claims + events))
                one = event(who, withdrawn[-1], "relabeled", withdrawn=True)
                names.append(one.id)
            elif events and kind < 0.6:
                # A reason that a person shared: about a file, and about an Event.
                [shared, one] = shared_reason(
                    rng.choice(files), rng.choice(events), who
                )
                waiting.append(shared)
                claims += [shared.id, one.id]
            else:
                named = names + events + claims
                one = claim(rng, who, files, subjects + events, named)
                claims.append(one.id)
            waiting.append(one)
            if rng.random() < 0.4:
                store.append(waiting)
                waiting = []
        store.append(waiting)

        check_reader(rng, store, reader, lists)
        check_reader(rng, store, reader, run())
        store.export(tmp_path / "exports")
        # Only the log of the content has this one.
        store.append([decision(files[1], some[0].id)])

    restored = new_database("TEMPLATE template0")
    options = {"app_role": APP, "reader_role": READER, **kept}
    restore_store(conninfo(server, restored), tmp_path / "exports", **options)
    assert tables(server, restored) == tables(server, database)


def test_a_person_and_a_claim_in_one_call(desk):
    file = desk.save("q.xlsx", quote(1), 3)
    sent = desk.send("q.xlsx", quote(1, "x"), 9)
    me, witness = desk.person("alice"), person("new@example.com")
    fields = {
        "relation": "derived_from",
        "subject_id": sent.target_id,
        "object_id": file,
        "decided_by": {"kind": "person", "person_id": me},
        "evidence": [{"record_id": witness.id}],
    }
    [_, edge] = desk.store.append([witness, Draft(Edge, ids.uuid7(), fields)])

    alice = desk.principals("alice")
    assert desk.reader.get(alice, [edge.id]) == {edge.id: edge}
    assert desk.reader.people(alice, [edge.id]).keys() == {me, witness.id}


# What nobody sees, because it would tell of a hidden file


@pytest.mark.parametrize("has_hidden_file", [False, True])
def test_no_claim_of_a_rule_or_of_software(desk, has_hidden_file):
    """The Edge of the rule names the file that the cell got first. If alice saw it when
    she can read both files, a missing Edge would tell of a file that she cannot open. A
    reason that software worked out from that file is no better."""
    if has_hidden_file:
        desk.save("hr.xlsx", quote(1, style=2), 2, who=("bob",))
    file = desk.save("q.xlsx", quote(1, style=1), 3)
    sent = desk.send("q.xlsx", quote(1), 9)
    [edge] = desk.edges()
    assert (file in (edge.subject_id, edge.object_id)) is not has_hidden_file
    [found] = {edge.subject_id, edge.object_id} - {sent.target_id}
    reason = {"kind": "inferred", "text": "x", "confidence": "high"}
    reason["evidence"] = [{"record_id": found}]
    fields = {"subject_id": sent.id, "statement": "x", "reason": reason}
    [inferred] = desk.store.append([Draft(Decision, ids.uuid7(), fields)])
    # A person can name one of the two as evidence. This hides the claim from everyone.
    named = [
        desk.write_edge(
            "derived_from", sent.target_id, file, evidence=[{"record_id": id}]
        )
        for id in (edge.id, inferred.id)
    ]
    desk.withdraw(inferred)

    alice = desk.principals("alice")
    claims = [edge.id, inferred.id, *(one.id for one in named)]
    asked = [sent.id, sent.target_id, file, *claims]
    assert desk.reader.about(alice, asked) == [sent]
    assert desk.reader.get(alice, claims) == {}
    assert desk.reader.people(alice, claims) == {}
    assert list(desk.reader.decisions(alice)) == []
    # The answer that is worked out from what she can read is the same in both cells.
    [one] = report(desk.texts, desk.reader, alice).sent
    assert (one.state, [each.id for each in one.files]) == ("known", [file])


def test_the_time_of_a_person_is_not_shown(store, reader):
    customer = someone("yamada@out.example")
    phone = Identifier(scheme="phone", value="+81 90 0000 0000")
    with_phone = replace(customer, identifiers=(*customer.identifiers, phone))

    def sent(at: str, recipient: FoundPerson) -> tuple[FoundEvent, ...]:
        event = FoundEvent(
            action="sent_external",
            key="sent",
            actor=someone("me@example.com"),
            occurred_at=at,
            recipients=(recipient,),
        )
        return (event,)

    connector = Fixed()
    connector.found = [
        given("hidden.txt", "bob", events=sent(day(1), with_phone)),
        given("a.txt", "alice", events=sent(day(20), customer)),
    ]
    store.run(connector)

    persons = {
        one.display_name: one for one in store.records() if isinstance(one, Person)
    }
    yamada = persons["yamada@out.example"]
    # It has the time of a message that alice does not know.
    assert yamada.occurred_at == day(1)
    [event] = [one for one in reader.records(ALICE) if isinstance(one, Event)]
    people = reader.people(ALICE, [event.id])
    assert people.keys() == {event.actor_id, yamada.id}
    # Decision 0012 accepts that she sees all identifiers of that message.
    assert people[yamada.id] == NamedPerson(
        "yamada@out.example", with_phone.identifiers
    )
    assert reader.get(ALICE, people) == {}
    # The ids are those of records, and not of Persons.
    assert reader.people(ALICE, people) == {}

    # The role of the reader gets no more with SQL of its own.
    with reader._as(ALICE):
        rows = reader._connection.execute(
            "SELECT * FROM mekoria.people(%s, mekoria.principals())", [[UUID(event.id)]]
        ).fetchall()
    for _, shown in rows:
        assert json.loads(shown).keys() == {"display_name", "identifiers"}


def test_the_persons_on_an_access_list(store, reader):
    connector = Fixed()
    connector.found = [given("a.txt", "alice")]
    store.run(connector)
    who, document = person("b@example.com"), document_of("a.txt")
    entry = {"principal_kind": "user", "principal": "b", "person_id": who.id}
    fields = {
        "document_id": document,
        "native_id": "2",
        "location": "/",
        "content": {"kind": "fingerprint", "digest": sha512(b"b")},
        "access": [entry],
    }
    [_, one] = store.append(
        [who, Draft(Version, ids.version_id(document, "2"), fields)]
    )

    assert reader.people(ALICE, [one.id]).keys() == {who.id}


@pytest.mark.parametrize("moved_by", [-DAY_NS, DAY_NS])
def test_no_names_by_a_list_that_is_too_old_or_from_the_future(
    moved_by, store, reader, owner
):
    connector = Fixed()
    connector.found = [given("a.txt", "alice")]
    store.run(connector)
    who = person("a@example.com")
    [_, one] = store.append([who, decision(version_of("a.txt"), who.id)])
    assert reader.people(ALICE, [one.id]).keys() == {who.id}

    owner.execute(
        "UPDATE mekoria.access_check SET checked_ns = checked_ns + %s", [moved_by]
    )
    assert reader.people(ALICE, [one.id]) == reader.get(ALICE, [one.id]) == {}


def test_a_name_that_postgresql_cannot_read_from_json(store, reader):
    who = person("a@example.com")
    who = Draft(Person, who.id, {**who.fields, "display_name": "山田\x00 \\u0000"})
    connector = Fixed()
    connector.found = [given("a.txt", "alice")]
    store.run(connector)
    [_, one] = store.append([who, decision(version_of("a.txt"), who.id)])

    assert reader.people(ALICE, [one.id])[who.id].display_name == "山田\x00 \\u0000"


# Reasons


def test_who_sees_a_reason(desk):
    both = ("alice", "bob")
    desk.save("q_v2.xlsx", quote(1), 2, who=both)
    first = desk.send("q_v2.xlsx", quote(1), 3)
    desk.save("q_v3.xlsx", quote(1, "x"), 8, who=both)
    second = desk.send("q_v3.xlsx", quote(1, "x"), 9)
    [reason, edge] = desk.store.append(
        desk.ask_reason().because("New price.", desk.person("alice"))
    )

    [alice, bob] = map(desk.principals, both)
    assert set(desk.reader.get(alice, [reason.id, edge.id])) == {reason.id, edge.id}
    # Bob can open both files. The Edge names the two messages, which he cannot read.
    assert desk.reader.about(bob, [first.id, second.id, edge.object_id]) == []
    assert {one.type for one in desk.reader.records(bob)} == {"document", "version"}


def test_a_reason_in_a_shared_mailbox_tells_of_an_earlier_send(desk):
    """Decision 0012 accepts this."""
    both = ("alice", "bob")
    desk.save("q.xlsx", quote(1), 2, who=both)
    first = desk.send("q.xlsx", quote(1), 3)
    desk.save("q.xlsx", quote(1, "x"), 8, who=both)
    second = desk.send("q.xlsx", quote(1, "x"), 9, who=both)
    [reason] = desk.store.append(
        desk.ask_reason().because("New price.", desk.person("alice"))
    )

    bob = desk.principals("bob")
    assert desk.reader.get(bob, [first.id, second.id]).keys() == {second.id}
    assert list(desk.reader.decisions(bob)) == [reason]


def test_a_send_that_was_taken_back(desk):
    desk.save("q.xlsx", quote(1), 2)
    desk.send("q.xlsx", quote(1), 3)
    file = desk.save("q.xlsx", quote(1, "x"), 8)
    sent = desk.send("q.xlsx", quote(1, "x"), 9)
    me = desk.person("alice")
    [reason] = desk.store.append(desk.ask_reason().because("New price.", me))
    edge = desk.write_edge("derived_from", sent.target_id, file)
    alice = desk.principals("alice")
    assert desk.reader.get(alice, [sent.id, edge.id]).keys() == {sent.id, edge.id}

    desk.withdraw(sent)
    desk.withdraw(edge)

    # The reason stays, and has no send any more. An Event says who took that back.
    assert list(desk.reader.decisions(alice)) == [reason]
    assert reason.subject_id == sent.id
    assert desk.reader.get(alice, [sent.id, edge.id]) == {}
    assert edge not in desk.reader.about(alice, [file])
    [_, back] = desk.reader.about(alice, [sent.id])
    assert (back.action, back.actor_id) == ("relabeled", me)


def test_the_last_decisions_come_first_and_in_pages(store, reader, monkeypatch):
    connector = Fixed()
    connector.found = [given("a.txt", "alice"), given("b.txt", "bob")]
    store.run(connector)
    who = person("a@example.com")
    files = [version_of("a.txt"), version_of("b.txt")]
    [_, *written] = store.append(
        [who, *(decision(files[number % 4 == 3], who.id) for number in range(24))]
    )
    mine = [one for one in written if one.subject_id == files[0]]
    # More of them than a page has.
    withdrawn = mine[4:12]
    store.append(
        event(who.id, one.id, "relabeled", withdrawn=True) for one in withdrawn
    )
    monkeypatch.setattr("mekoria_core.reader._FEW", 5)

    wanted = [one for one in reversed(mine) if one not in withdrawn]
    assert list(reader.decisions(ALICE)) == wanted
    assert list(reader.decisions([])) == []
    found = reader.decisions(ALICE)
    assert [next(found), next(found)] == wanted[:2]
    # A new one comes before all that this has given.
    store.append([decision(files[0], who.id)])
    assert list(found) == wanted[2:]


def test_a_list_that_changes_during_a_call(store, reader, monkeypatch):
    """A run hides the file, and with it the Event that withdraws the reason. The reason
    must not come without that Event."""
    connector = Fixed()
    connector.found = [given("a.txt", "alice")]
    store.run(connector)
    file, who = version_of("a.txt"), person("a@example.com")
    [_, reason] = store.append([who, decision(file, who.id)])
    store.append([event(who.id, reason.id, "relabeled", withdrawn=True)])

    class Slow:
        """The connection of the reader. A run ends after each query for records."""

        def __init__(self, connection: psycopg.Connection) -> None:
            self._connection = connection

        def __getattr__(self, name: str) -> Any:
            return getattr(self._connection, name)

        def execute(self, query: Any, values: Any = None) -> Any:
            rows = self._connection.execute(query, values)
            if "mekoria.record" in str(query):
                connector.found = [given("a.txt", "bob")]
                store.run(connector)
            return rows

    monkeypatch.setattr(reader, "_connection", Slow(reader._connection))
    for ask in (
        lambda: list(reader.decisions(ALICE)),
        lambda: list(reader.get(ALICE, [reason.id])),
        lambda: [one for one in reader.about(ALICE, [file]) if one.type == "decision"],
    ):
        connector.found = [given("a.txt", "alice")]
        store.run(connector)
        assert ask() == []
        assert reader.visible(ALICE, [file]) == set()


# Files that are moved, or are there twice


def test_a_file_that_is_moved(desk):
    """The link names the file at its old path, which nobody can read any more."""
    [before, _] = send_two(desk)
    me = desk.person("alice")
    [reason, edge] = desk.store.append(desk.ask_reason().because("New price.", me))
    alice = desk.principals("alice")
    assert edge in desk.reader.about(alice, [before])

    move(desk, "s/q_v2.xlsx", "s/旧/q_v2.xlsx", quote(1))

    assert desk.reader.get(alice, [reason.id, edge.id]) == {reason.id: reason}
    desk.texts.update()
    [_, first] = report(desk.texts, desk.reader, alice).sent
    assert [(one.location, one.filename) for one in first.files] == [
        ("/s/旧", "q_v2.xlsx")
    ]


@pytest.mark.parametrize("is_about_the_hidden_one", [False, True])
def test_a_known_file_without_a_link(desk, is_about_the_hidden_one):
    """Alice and bob read one mailbox. Bob can also open another file with the same
    bytes. If he says that this one was sent, alice can tell that there is one. Decision
    0012 accepts this."""
    both = ("alice", "bob")
    desk.today(day(15))
    desk.save("other.xlsx", quote(2), 1, who=both)
    desk.send("hello.txt", b"hello", 1, owner="bob", is_kept=False)
    if is_about_the_hidden_one:
        desk.save("board/q.xlsx", quote(1), 4, who=("bob",))
    desk.save("sales/q.xlsx", quote(1), 5, who=both)
    sent = desk.send("q.xlsx", quote(1, "x"), 9, who=both)
    [one] = [one for one in desk.ask_all("bob") if isinstance(one, FileQuestion)]
    folder = "/board" if is_about_the_hidden_one else "/sales"
    assert one.file.location == folder
    desk.store.append(one.yes(desk.person("bob")))

    alice = desk.principals("alice")
    [line] = report(desk.texts, desk.reader, alice).sent
    assert (line.state, [file.location for file in line.files]) == ("known", ["/sales"])
    about = desk.reader.about(alice, [sent.target_id])
    has_link = any(isinstance(one, Edge) for one in about)
    assert has_link is not is_about_the_hidden_one


# What an app can show


def test_a_decision_log(desk):
    """Made with the methods of the reader only."""
    desk.today(day(15))
    desk.save("q.xlsx", quote(1), 2)
    desk.send("q.xlsx", quote(1), 3)
    desk.save("q.xlsx", quote(1, "x"), 5)
    desk.send("見積.xlsx", quote(1, "x"), 6)
    me = desk.person("alice")
    desk.store.append(desk.ask_reason().because("New price.", me))

    reader, alice = desk.reader, desk.principals("alice")
    lines = []
    for one in reader.decisions(alice):
        [sent] = reader.get(alice, [one.subject_id]).values()
        [copy] = reader.get(alice, [sent.target_id]).values()
        people = reader.people(alice, [one.id, sent.id])
        lines.append(
            {
                "why": one.reason.text,
                "said by": people[one.reason.stated_by].display_name,
                "file": copy.filename,
                "sent": sent.occurred_at,
                "by": people[sent.actor_id].display_name,
                "to": [people[id].identifiers[0].value for id in sent.recipients],
            }
        )
    assert lines == [
        {
            "why": "New price.",
            "said by": "alice",
            "file": "見積.xlsx",
            "sent": day(6),
            "by": "alice",
            "to": ["x@out.example"],
        }
    ]
