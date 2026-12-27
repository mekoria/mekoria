"""Reasons that a person shares with everyone who can open the file. Alice answers the
questions, and sends from a mailbox of her own. Bob can open her files, and not her
mailbox."""

import pickle
from collections.abc import Callable
from dataclasses import replace

import pytest
import test_triage
from conftest import APP, CELL, READER, conninfo
from drafts import check_store
from test_access import decision
from test_claims import tables
from test_series import closed, remove, say_no, send_two
from test_texts import day, quote
from test_triage import Desk

from mekoria import ids
from mekoria.export import RecordFilter
from mekoria.models import Decision, Edge, Labels, Record
from mekoria_core import restore_store

desk = test_triage.desk
BOTH = ("alice", "bob")


def send_versions(desk: Desk) -> None:
    """Save and send two versions of one file."""
    for number, data in enumerate((quote(1), quote(1, "x"))):
        desk.save("s/q.xlsx", data, 2 + 6 * number, who=BOTH)
        desk.send("q.xlsx", data, 3 + 6 * number)


def share(
    desk: Desk, words: str = "New price.", who: str = "alice"
) -> tuple[Decision, Decision]:
    """Answer the only question with a shared reason. Return the Decision about the
    file, and the one about the send."""
    drafts = desk.ask_reason(who).because(words, desk.person(who), is_shared=True)
    [shared, reason, *_] = desk.store.append(drafts)
    assert isinstance(shared, Decision) and isinstance(reason, Decision)
    return shared, reason


def reasons(desk: Desk, who: str) -> list[tuple[str, ...]]:
    """The words of each reason that a person gets, and the type of what it is about, if
    they see that."""
    given = desk.principals(who)
    return [
        (one.reason.text, *(each.type for each in found.values()))
        for one in desk.reader.decisions(given)
        for found in [desk.reader.get(given, [one.subject_id])]
    ]


# Who sees a shared reason


def test_a_shared_reason(desk, tmp_path):
    send_versions(desk)
    question = desk.ask_reason()
    [shared, reason] = share(desk)

    assert shared.subject_id == question.file.id
    assert reason.subject_id == question.event.id
    assert shared.reason == reason.reason
    assert shared.occurred_at == reason.occurred_at == day(9)
    assert shared.statement == (
        "This version, or a file that was made from it or is nearly the same, was sent "
        "outside for the stated reason."
    )
    assert reason.statement == "This version was sent for the stated reason."
    assert shared.labels.custom == {"x-shared-reason": True}
    assert reason.labels.custom == {"x-shared-as": shared.id}

    assert reasons(desk, "alice") == [("New price.", "event")]
    assert reasons(desk, "bob") == [("New price.", "version")]
    [alice, bob] = map(desk.principals, BOTH)
    both = {shared.id: shared, reason.id: reason}
    assert desk.reader.get(alice, both) == both
    # Bob sees neither the send nor its reason, and so not to whom it went.
    assert desk.reader.get(bob, [*both, question.event.id]) == {shared.id: shared}
    assert desk.reader.about(bob, [question.file.id]) == [shared]
    seen = [one.id for one in desk.reader.records(bob)]
    names = desk.reader.people(bob, seen).values()
    assert [one.display_name for one in names] == ["alice"]
    assert desk.ask_all("alice") == desk.ask_all("bob") == []
    check_store(desk.store, tmp_path)


def test_a_reason_is_not_shared_by_default(desk):
    send_versions(desk)
    [draft] = desk.ask_reason().because("New price.", desk.person("alice"))
    [reason] = desk.store.append([draft])
    assert reason.labels == Labels()
    assert reasons(desk, "alice") == [("New price.", "event")]
    assert reasons(desk, "bob") == []


def test_a_reader_of_the_mailbox_who_cannot_open_the_file(desk):
    for number, data in enumerate((quote(1), quote(1, "x"))):
        desk.save("q.xlsx", data, 2 + 6 * number)
        desk.send("q.xlsx", data, 3 + 6 * number, who=BOTH)
    [shared, reason] = share(desk)
    assert reasons(desk, "bob") == [("New price.", "event")]
    found = desk.reader.get(desk.principals("bob"), [shared.id, reason.id])
    # Decision 0013 accepts that the label tells him that it was shared.
    assert found == {reason.id: reason}


def test_a_colleague_who_sends_the_file_too_gets_a_question(desk):
    """The shared reason is about the file. Only one about the send ends a question."""
    send_versions(desk)
    share(desk)
    desk.send("q.xlsx", quote(1), 10, owner="bob")
    sent = desk.send("q.xlsx", quote(1, "x"), 11, owner="bob")
    assert desk.about("bob") == [("reason", sent.id)]


@pytest.mark.parametrize(
    ("name", "copy", "saved", "relation"),
    [
        ("q_v3.pdf", b"%PDF 1", 8, "derived_from"),
        ("q_v3.xlsx", quote(1, "x", "y"), 8, "derived_from"),
        # The file was saved only after the send.
        ("q_v3.xlsx", quote(1, "x", "y"), 11, "near_duplicate_of"),
    ],
)
def test_the_file_is_not_what_was_sent(desk, name, copy, saved, relation):
    """The statement of the shared reason has to be true for each of them."""
    desk.save("s/q_v2.xlsx", quote(2), 2, who=BOTH)
    desk.send("q_v2.xlsx", quote(2), 3)
    file = desk.save("s/q_v3.xlsx", quote(1, "x"), saved, who=BOTH)
    desk.send(name, copy, 9)
    [yes] = desk.store.append(desk.ask_file().yes(desk.person("alice")))
    assert (yes.relation, yes.object_id) == (relation, file)
    [shared, _] = share(desk)
    assert shared.subject_id == file
    assert reasons(desk, "bob") == [("New price.", "version")]


def test_a_file_that_was_moved(desk):
    """The shared reason names the file at its old path. A later file at this path is of
    the same Document, so whoever can open that one sees the reason."""
    send_versions(desk)
    share(desk)
    desk.save("s/旧/q.xlsx", quote(1, "x"), 8, who=BOTH)
    remove(desk, "s/q.xlsx", 10)
    assert reasons(desk, "bob") == []
    assert reasons(desk, "alice") == [("New price.", "event")]

    desk.save("s/q.xlsx", quote(2), 12, who=("carol",))
    assert reasons(desk, "carol") == [("New price.", "version")]
    assert reasons(desk, "bob") == []


def test_each_reason_comes_once(desk, monkeypatch):
    """Three people answer at the same time, and another program writes about the
    file."""
    monkeypatch.setattr("mekoria_core.reader._FEW", 2)
    send_versions(desk)
    asked = [desk.ask_reason() for _ in range(3)]
    [file, sent] = asked[0].file.id, asked[0].event.id
    me = desk.person("alice")
    for number, one in enumerate(asked):
        desk.store.append(one.because(f"{number}", me, is_shared=True))
        desk.store.append([decision(file, me)])

    other = ("Cheaper.", "version")
    for who, type in (("alice", "event"), ("bob", "version")):
        wanted = [each for text in "210" for each in (other, (text, type))]
        assert reasons(desk, who) == wanted
    # The other methods give all of them.
    alice = desk.principals("alice")
    assert len(desk.reader.about(alice, [file])) == 6
    assert len(desk.reader.about(alice, [sent])) == 3


def test_the_one_about_the_send_was_withdrawn_alone(desk):
    """Another program did it. Alice has to see what is left."""
    send_versions(desk)
    [_, reason] = share(desk)
    desk.withdraw(reason)
    assert reasons(desk, "alice") == [("New price.", "version")]


@pytest.mark.parametrize("value", [None, 1, ["x"], {"a": 1}, "reason"])
def test_a_label_of_another_program(desk, value):
    """It hides no Decision that nobody shared."""
    send_versions(desk)
    [event, me] = desk.ask_reason().event, desk.person("alice")
    first, second = decision(event.id, me), decision(event.id, me)
    label = first.id if value == "reason" else value
    fields = {**second.fields, "labels": {"x-shared-as": label}}
    written = desk.store.append([first, replace(second, fields=fields)])
    assert list(desk.reader.decisions(desk.principals("alice"))) == written[::-1]


# Writing the answer


def test_a_shared_answer_is_written_once(desk):
    send_versions(desk)
    [question, me] = desk.ask_reason(), desk.person("alice")
    drafts = question.because("New price.", me, is_shared=True)
    assert len(desk.store.append(drafts)) == 2
    for one in (question, pickle.loads(pickle.dumps(question))):
        again = one.because("New price.", me, is_shared=True)
        assert again == drafts and desk.store.append(again) == []
        # Whether it is shared is a part of the answer.
        with pytest.raises(ValueError, match="another answer already"):
            one.because("New price.", me)


@pytest.mark.parametrize("is_closed", [False, True])
def test_a_shared_reason_about_two_files(desk, is_closed):
    [_, file] = send_two(desk)
    question = desk.ask_reason()
    if is_closed:
        say_no(desk)
        question = closed(desk, "q_v3.xlsx")
    me = desk.person("alice")
    drafts = question.because("New price.", me, is_shared=True)
    [shared, reason, edge] = desk.store.append(drafts)
    assert [one.type for one in (shared, reason)] == ["decision"] * 2
    assert (shared.subject_id, reason.subject_id) == (file, question.event.id)
    assert isinstance(edge, Edge) and edge.subject_id == file


def test_a_question_that_an_older_version_pickled(desk):
    """It has two ids. A person can still answer it, and not share the reason."""
    send_versions(desk)
    [question, me] = desk.ask_reason(), desk.person("alice")
    object.__setattr__(question, "_ids", question._ids[:2])
    with pytest.raises(ValueError, match="get it again"):
        question.because("New price.", me, is_shared=True)
    assert len(desk.store.append(question.because("New price.", me))) == 1


# Exports


def test_a_restored_cell(desk, server, database, new_database, tmp_path):
    send_versions(desk)
    share(desk)
    desk.store.export(tmp_path / "exports", content=False)
    name = new_database("TEMPLATE template0")
    kept = {"content": tmp_path / "content", "keys": tmp_path / "keys"}
    options = {"app_role": APP, "reader_role": READER, **kept}
    restore_store(conninfo(server, name), tmp_path / "exports", **options)
    assert tables(server, name) == tables(server, database)


MAILBOX = ids.source_id(CELL, "imap", "alice")
OUTSIDE = ids.person_id(MAILBOX, "email", "x@out.example")


@pytest.mark.parametrize("is_left_out", [False, True])
@pytest.mark.parametrize(
    "is_hidden",
    [
        lambda one: one.type == "event",
        lambda one: one.type != "person" and MAILBOX == getattr(one, "source_id", ""),
        # An Event with a recipient who is not in the export is not in it either.
        lambda one: one.id == OUTSIDE,
    ],
)
def test_an_export_without_the_send(
    desk, tmp_path, is_hidden: Callable[[Record], bool], is_left_out
):
    """It still has a shared reason, unless the filter looks at the label."""
    send_versions(desk)
    [shared, _] = share(desk)

    def keeps(one: Record, labels: Labels) -> bool:
        is_shared = "x-shared-reason" in labels.custom
        return not (is_hidden(one) or (is_shared and is_left_out))

    what = RecordFilter("Without the send", keeps)
    export = desk.store.export(tmp_path / "exports", content=False, filter=what)
    records = list(export.records())
    found = [one for one in records if isinstance(one, Decision)]
    assert found == ([] if is_left_out else [shared])
    assert "event" not in {one.type for one in records}
