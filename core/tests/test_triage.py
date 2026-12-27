"""Questions to a person about the files that they sent, and their answers."""

import pickle
import random
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import CELL, READER, conninfo
from drafts import check_store, event, relabel
from office_files import docx, xlsx
from test_run import Fixed, found, someone
from test_texts import REQUEST, Office, day, quote

from mekoria import ids
from mekoria.models import (
    AccessEntry,
    Decision,
    Edge,
    Event,
    Person,
    Record,
    Version,
)
from mekoria.sdk import Draft, FoundEvent
from mekoria.values import instant
from mekoria_core import (
    FileQuestion,
    Reader,
    ReasonQuestion,
    Store,
    questions,
    report,
    triage,
)


class Desk(Office):
    """A cell on one day, and people who get questions."""

    def __init__(
        self, store: Store, reader: Reader, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        super().__init__(store, reader)
        self._patch = monkeypatch
        self.today(day(20))

    def today(self, time: str) -> None:
        self._patch.setattr(triage.time, "time_ns", lambda: instant(time))

    def ask_all(
        self, who: str = "alice", **options: Any
    ) -> list[FileQuestion | ReasonQuestion]:
        self.texts.update()
        return questions(self.texts, self.reader, self.principals(who), **options)

    def ask_file(self, who: str = "alice") -> FileQuestion:
        [one] = self.ask_all(who)
        assert isinstance(one, FileQuestion)
        return one

    def ask_reason(self, who: str = "alice") -> ReasonQuestion:
        [one] = self.ask_all(who)
        assert isinstance(one, ReasonQuestion)
        return one

    def about(self, who: str = "alice", **options: Any) -> list[tuple[str, str]]:
        """The kind of each question, and the Event that it is about."""
        return [(one.kind, one.event.id) for one in self.ask_all(who, **options)]

    def states(self, who: str = "alice") -> list[tuple[str, str, str | None]]:
        self.texts.update()
        result = report(self.texts, self.reader, self.principals(who))
        return [(one.event.id, one.state, one.why) for one in result.sent]

    def withdraw(self, record: Record) -> None:
        target = Draft(type(record), record.id, {})
        actor = Draft(Event, self.person("alice"), {})
        self.store.append([relabel(actor, target, set={"withdrawn": True})])

    def person(self, name: str) -> str:
        """The id of the Person who owns a mailbox."""
        return ids.person_id(ids.source_id(CELL, "imap", name), "email", name)

    def write_edge(self, relation: str, subject: str, object: str, **more: Any) -> Edge:
        """Write an Edge that a person decided."""
        fields = {
            "relation": relation,
            "subject_id": subject,
            "object_id": object,
            "evidence": [{"description": "I made it."}],
            "decided_by": {"kind": "person", "person_id": self.person("alice")},
        }
        id = ids.uuid7()
        by = more.get("decided_by", {})
        if by.get("kind") == "rule":
            id = ids.edge_id(CELL, relation, subject, object, by["rule"])
        [one] = self.store.append([Draft(Edge, id, fields | more)])
        assert isinstance(one, Edge)
        return one


@pytest.fixture
def desk(
    app: str,
    server: str,
    database: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Desk]:
    with (
        Store(app, content=tmp_path / "content", keys=tmp_path / "keys") as store,
        Reader(conninfo(server, database, READER)) as reader,
    ):
        yield Desk(store, reader, monkeypatch)


# Is this the file that you sent?


def test_a_question_about_a_file_and_yes(desk, tmp_path):
    desk.save("other.xlsx", quote(2), 1)
    file = desk.save("dir/q.xlsx", quote(1), 5)
    sent = desk.send("q.xlsx", quote(1, "x"), 9)
    one = desk.ask_file()
    assert (one.kind, one.event, one.version.id) == ("file", sent, sent.target_id)
    assert (one.file.id, one.file.filename) == (file, "q.xlsx")
    assert one.candidate.rule == "near-text"
    assert (one.candidate.common, one.candidate.different) == (29, 31)

    [edge] = desk.store.append(one.yes(desk.person("alice")))
    assert isinstance(edge, Edge)
    assert (edge.relation, edge.similarity) == ("derived_from", None)
    assert (edge.subject_id, edge.object_id) == (sent.target_id, file)
    assert [each.to_dict() for each in edge.evidence] == [
        {"record_id": sent.id},
        {"description": "Both files have 29 of their 31 different values."},
    ]
    assert edge.decided_by.to_dict() == {
        "kind": "person",
        "person_id": desk.person("alice"),
    }
    assert edge.occurred_at == day(9)
    # The answer counts at once.
    assert not questions(desk.texts, desk.reader, desk.principals("alice"))
    check_store(desk.store, tmp_path)


def test_yes_for_a_file_that_was_saved_after_the_send(desk, tmp_path):
    desk.save("other.xlsx", quote(2), 1)
    sent = desk.send("q.xlsx", quote(1), 9)
    file = desk.save("q.xlsx", quote(1, "x", "y"), 11)
    one = desk.ask_file()
    [edge] = desk.store.append(one.yes(desk.person("alice")))
    assert isinstance(edge, Edge)
    assert (edge.relation, edge.similarity) == ("near_duplicate_of", 28 / 32)
    assert (edge.subject_id, edge.object_id) == (sent.target_id, file)
    assert edge.occurred_at == day(11)
    assert desk.ask_all() == []
    check_store(desk.store, tmp_path)


def test_no(desk, tmp_path):
    file = desk.save("q.xlsx", quote(1), 5)
    desk.save("other.xlsx", quote(2), 1)
    sent = desk.send("q.xlsx", quote(1, "x", "y"), 9)
    edge, event = desk.store.append(desk.ask_file().no(desk.person("alice")))
    assert isinstance(edge, Edge) and isinstance(event, Event)
    assert (edge.relation, edge.similarity) == ("derived_from", None)
    assert (edge.subject_id, edge.object_id) == (sent.target_id, file)
    assert edge.decided_by.to_dict() == {
        "kind": "rule",
        "rule": "near-text",
        "rule_version": "1",
    }
    assert edge.evidence[1].description == (
        "Both files have 28 of their 32 different values."
    )
    assert (event.action, event.target_id) == ("relabeled", edge.id)
    assert event.actor_id == desk.person("alice")
    assert event.changes and event.changes.to_dict() == {"set": {"withdrawn": True}}
    assert desk.ask_all() == []
    # The same bytes in another message, and another version of the file.
    desk.send("again.xlsx", quote(1, "x", "y"), 10)
    desk.save("q.xlsx", quote(1, "z"), 6)
    assert desk.ask_all() == []
    # A better file is another question.
    better = desk.save("better.xlsx", quote(1, "x", "y", "z"), 4)
    assert desk.ask_file().file.id == better
    check_store(desk.store, tmp_path)


def test_a_document_and_a_pdf(desk):
    word = desk.save("letter.docx", docx(["a", "b", "c", "d", "e", "f"]), 2)
    desk.save("else.docx", docx(["1", "2"]), 2)
    first = desk.send("letter.docx", docx(["a", "b", "c", "d", "e", "x"]), 8)
    book = desk.save("見積書.xlsx", quote(1), 5)
    second = desk.send("見積書.pdf", b"%PDF", 9)
    pdf, letter = desk.ask_all()
    assert (pdf.event, pdf.file.id) == (second, book)
    assert (letter.event, letter.file.id) == (first, word)
    told = []
    for one in (pdf, letter):
        assert isinstance(one, FileQuestion)
        [edge] = desk.store.append(one.yes(desk.person("alice")))
        assert isinstance(edge, Edge) and edge.relation == "derived_from"
        told.append(edge.evidence[1].description)
    assert told == [
        "Both files have the same name without the ending.",
        "Both files have 5 of their 7 different paragraphs.",
    ]


def test_no_for_a_file_with_the_name(desk):
    desk.save("q.xlsx", quote(1), 5)
    desk.send("q.pdf", b"%PDF", 9)
    edge, _ = desk.store.append(desk.ask_file().no(desk.person("alice")))
    assert isinstance(edge, Edge)
    assert edge.decided_by.to_dict()["rule"] == "same-name"
    assert desk.ask_all() == []
    assert [state for _, state, _ in desk.states()] == ["answered"]


@pytest.mark.parametrize("is_kept", [True, False])
def test_a_file_with_the_same_bytes_is_known(desk, is_kept):
    desk.save("near.xlsx", quote(1, "x"), 5)
    desk.save("q.xlsx", quote(1), 5, is_kept=is_kept)
    desk.send("q.xlsx", quote(1), 9)
    assert desk.ask_all() == []


def test_a_pdf_with_the_same_bytes_is_known(desk):
    """It has no text that could say so."""
    desk.save("other.pdf", b"%PDF 1", 5)
    sent = desk.send("q.pdf", b"%PDF 1", 9)
    assert desk.states() == [(sent.id, "known", None)]


def test_a_file_that_was_not_kept_has_the_text_of_an_older_send(desk):
    """The old one has the bytes of the file, and the text of the new one."""
    desk.save("q.xlsx", quote(1, style=1), 1, is_kept=False)
    desk.send("q.xlsx", quote(1, style=1), 2)
    sent = desk.send("q.xlsx", quote(1), 19)
    assert desk.states() == [(sent.id, "known", None)]


def test_a_file_with_the_same_text_is_known(desk):
    """The Edge can be to a file that the person may not read."""
    hidden = desk.save("hr.xlsx", quote(1, style=2), 3, who=("bob",))
    sent = desk.send("q.xlsx", quote(1), 9)
    near = desk.save("near.xlsx", quote(1, "x"), 5)
    [edge] = desk.edges()
    assert {edge.subject_id, edge.object_id} == {hidden, sent.target_id}
    assert desk.ask_file().file.id == near
    desk.save("q.xlsx", quote(1, style=1), 6)
    assert desk.ask_all() == []


@pytest.mark.parametrize("hidden_style", [None, 0, 2])
@pytest.mark.parametrize("gone", ["file", "copy"])
def test_a_file_that_was_destroyed(desk, gone, hidden_style):
    """Then only the Edge of the rule says that the two had the same text. It can name a
    hidden file, or be missing if a hidden one has the bytes. So it never counts."""
    if hidden_style is not None:
        desk.save("hr.xlsx", quote(1, style=hidden_style), 1, who=("bob",))
    file = desk.save("q.xlsx", quote(1, style=1), 5)
    near = desk.save("q.xlsx", quote(1, "x"), 6)
    sent = desk.send("q.xlsx", quote(1), 9)
    assert desk.states() == [(sent.id, "known", None)]
    assert len(desk.edges()) == (hidden_style != 0)
    id = file if gone == "file" else sent.target_id
    desk.store.destroy([id], actor_id=desk.person("alice"), policy=REQUEST)
    assert desk.ask_file().file.id == near
    # To withdraw the Edge is no "no" to the other versions of the file.
    for edge in desk.edges():
        desk.withdraw(edge)
    assert desk.ask_file().file.id == near


@pytest.mark.parametrize(
    ("relation", "is_copy_first", "is_known"),
    [
        ("derived_from", True, True),
        # The file was made from the copy, which does not say what the copy is.
        ("derived_from", False, False),
        ("duplicate_of", True, True),
        ("duplicate_of", False, True),
        ("near_duplicate_of", True, True),
        ("near_duplicate_of", False, True),
    ],
)
def test_the_edge_of_a_person(desk, relation, is_copy_first, is_known):
    desk.save("near.xlsx", quote(1, "x"), 5)
    file = desk.save("plan.xlsx", quote(7), 5)
    sent = desk.send("q.xlsx", quote(1), 9)
    ends = [sent.target_id, file]
    more = {"similarity": 0.5} if relation == "near_duplicate_of" else {}
    assert len(desk.ask_all()) == 1
    if not is_copy_first:
        ends.reverse()
    edge = desk.write_edge(relation, *ends, **more)
    assert len(desk.ask_all()) == (not is_known)
    desk.withdraw(edge)
    assert len(desk.ask_all()) == 1


def test_the_edge_of_another_rule_says_nothing(desk):
    desk.save("near.xlsx", quote(1, "x"), 5)
    file = desk.save("plan.xlsx", quote(7), 5)
    sent = desk.send("q.xlsx", quote(1), 9)
    rule = {"kind": "rule", "rule": "numbers", "rule_version": "1"}
    desk.write_edge("derived_from", sent.target_id, file, decided_by=rule)
    assert desk.ask_file().file.filename == "near.xlsx"


def test_an_edge_with_another_sent_copy(desk):
    """It says which file it is as soon as there is one with these bytes."""
    desk.save("near.xlsx", quote(1, "x"), 5)
    first = desk.send("q.xlsx", quote(1), 9)
    second = desk.send("other.xlsx", quote(7), 2)
    desk.write_edge("derived_from", first.target_id, second.target_id)
    assert desk.ask_file().event == first
    desk.save("other.xlsx", quote(7), 1)
    assert desk.states() == [(first.id, "known", None)]


def test_a_withdrawn_edge_of_a_person_is_no_answer(desk):
    """The person took a wrong yes back."""
    desk.save("q.xlsx", quote(1), 5)
    desk.send("q.xlsx", quote(1, "x"), 9)
    [edge] = desk.store.append(desk.ask_file().yes(desk.person("alice")))
    assert desk.ask_all() == []
    desk.withdraw(edge)
    one = desk.ask_file()
    desk.store.append(one.no(desk.person("alice")))
    assert desk.ask_all() == []


def test_a_no_that_was_a_mistake(desk, tmp_path):
    """The Edge of the rule stays withdrawn, because nobody else decided it."""
    file = desk.save("q.xlsx", quote(1), 5)
    sent = desk.send("q.xlsx", quote(1, "x"), 9)
    [left, _] = desk.store.append(desk.ask_file().no(desk.person("alice")))
    principals = desk.principals("alice")
    [told] = report(desk.texts, desk.reader, principals).sent
    assert told.state == "answered" and told.question
    # Whoever says no again writes only another Event.
    [event] = desk.store.append(told.question.no(desk.person("alice")))
    assert event.type == "event"
    [told] = report(desk.texts, desk.reader, principals).sent
    assert told.question and told.question.file.id == file
    [edge] = desk.store.append(told.question.yes(desk.person("alice")))
    assert isinstance(edge, Edge) and edge.relation == "derived_from"
    assert desk.states() == [(sent.id, "known", None)]
    assert triage._withdrawn(desk.store, [left, edge]) == {left.id}
    check_store(desk.store, tmp_path)


def test_a_no_to_a_file_that_another_one_was_copied_from(desk):
    """Both had the same bytes. The right one is not the one that the person refused."""
    desk.save("a.xlsx", quote(1), 2)
    desk.save("b.xlsx", quote(1), 1)
    desk.send("b.xlsx", quote(1, "x", "y", "z"), 9)
    one = desk.ask_file()
    assert one.file.filename == "a.xlsx"
    desk.store.append(one.no(desk.person("alice")))
    # The other file with these bytes is refused too, but not its next version.
    assert desk.ask_all() == []
    desk.store.destroy([one.file.id], actor_id=desk.person("alice"), policy=REQUEST)
    assert [state for _, state, _ in desk.states()] == ["answered"]
    assert desk.ask_all() == []
    right = desk.save("b.xlsx", quote(1, "x", "y", "w"), 8)
    assert desk.ask_file().file.id == right


def test_a_no_to_a_file_that_is_moved_and_changed(desk):
    """The new Document has a version with the bytes that the person refused."""
    desk.save("q.xlsx", quote(1), 5)
    desk.send("q.xlsx", quote(1, "x", "y", "z"), 9)
    desk.store.append(desk.ask_file().no(desk.person("alice")))
    desk.save("q.xlsx", quote(1), 5, who=())
    desk.save("sent/q.xlsx", quote(1), 5)
    desk.save("sent/q.xlsx", quote(1, "w"), 6)
    assert [state for _, state, _ in desk.states()] == ["answered"]
    assert desk.ask_all() == []
    # A file that never had these bytes is another one.
    other = desk.save("other.xlsx", quote(1, "x", "y", "w"), 7)
    assert desk.ask_file().file.id == other


def test_a_yes_to_a_file_that_another_one_was_copied_from(desk):
    """Both have the same bytes, and the person named one of them."""
    desk.save("A.xlsx", quote(1), 1)
    desk.save("B.xlsx", quote(1), 2)
    first = desk.send("final.xlsx", quote(1, "x"), 7)
    one = desk.ask_file()
    assert one.file.filename == "A.xlsx"
    desk.store.append(one.yes(desk.person("alice")))
    desk.save("B.xlsx", quote(1, "b", "c", "d"), 8)
    second = desk.send("B.xlsx", quote(1, "b", "c", "d"), 9)
    assert desk.ask_all() == []
    assert {state for _, state, _ in desk.states()} == {"known"}
    # If nobody can read the one that they named, it can have become the other one.
    desk.save("A.xlsx", quote(1), 1, who=())
    reason = desk.ask_reason()
    assert (reason.event, reason.earlier) == (second, first)


def test_the_label_of_a_no_that_was_taken_off(desk):
    desk.save("q.xlsx", quote(1), 5)
    desk.send("q.xlsx", quote(1, "x"), 9)
    edge, _ = desk.store.append(desk.ask_file().no(desk.person("alice")))
    target, actor = Draft(Edge, edge.id, {}), Draft(Event, desk.person("alice"), {})
    desk.store.append([relabel(actor, target, unset=["withdrawn"])])
    # The Edge of the rule is there already, and the Event withdraws it again.
    drafts = desk.ask_file().no(desk.person("alice"))
    [event] = desk.store.append(drafts)
    assert event.type == "event"
    assert desk.ask_all() == []


def test_one_question_for_the_same_file(desk):
    """About the last send, also if the bytes differ and the text does not."""
    desk.save("q.xlsx", quote(1), 5)
    desk.send("q.xlsx", quote(1, "x"), 9)
    desk.send("q.xlsx", quote(1, "x", style=1), 12)
    last = desk.send("other name.xlsx", quote(1, "x"), 13)
    desk.send("q.xlsx", quote(1, "x"), 10)
    one = desk.ask_file()
    assert (one.event, one.version.id) == (last, last.target_id)
    [edge] = desk.store.append(one.yes(desk.person("alice")))
    assert isinstance(edge, Edge) and edge.subject_id == last.target_id
    assert edge.evidence[0].record_id == last.id
    assert desk.ask_all() == []
    # It is known for a later send too.
    desk.send("q.xlsx", quote(1, "x"), 14)
    desk.send("q.xlsx", quote(1, "x", style=2), 15)
    assert desk.ask_all() == []


def test_the_same_bytes_that_were_kept_only_once(desk):
    """Bytes without a text belong to those with one."""
    desk.save("q.xlsx", quote(1), 5)
    desk.send("a.xlsx", quote(1, "x"), 9, is_kept=False)
    desk.send("b.xlsx", quote(1, "x"), 10)
    desk.send("c.xlsx", quote(1, "x", style=1), 11, is_kept=False)
    last = desk.send("d.xlsx", quote(1, "x", style=1), 12)
    assert desk.about() == [("file", last.id)]


def test_two_mailboxes_with_the_same_file(desk):
    """Each owner is asked, and the answer of one tells the other one nothing."""
    desk.save("q.xlsx", quote(1), 5, who=("alice", "bob"))
    first = desk.send("q.xlsx", quote(1, "x"), 9)
    second = desk.send("q.xlsx", quote(1, "x"), 10, owner="bob")
    assert desk.about("alice") == [("file", first.id)]
    assert desk.about("bob") == [("file", second.id)]
    desk.store.append(desk.ask_file("alice").yes(desk.person("alice")))
    assert desk.about("bob") == [("file", second.id)]
    desk.store.append(desk.ask_file("bob").no(desk.person("bob")))
    assert not desk.about("alice") and not desk.about("bob")
    assert [state for _, state, _ in desk.states("alice")] == ["known"]
    assert [state for _, state, _ in desk.states("bob")] == ["answered"]


@pytest.mark.parametrize("answer", ["yes", "no"])
def test_a_file_that_is_moved_after_the_answer(desk, answer):
    """The new Document has the same bytes, and nobody may read the old one."""
    desk.save("q.xlsx", quote(1, "a"), 5)
    desk.send("q.pdf", b"%PDF 1", 9)
    one = desk.ask_file()
    desk.store.append(getattr(one, answer)(desk.person("alice")))
    desk.save("q.xlsx", quote(1, "a"), 5, who=())
    desk.save("sent/q.xlsx", quote(1, "a"), 5)
    assert desk.ask_all() == []
    states = [state for _, state, _ in desk.states()]
    assert states == ["known" if answer == "yes" else "answered"]
    if answer == "no":
        return
    # The next version of it was sent too.
    desk.save("sent/q.xlsx", quote(1, "b"), 10)
    desk.send("q.xlsx", quote(1, "b"), 12)
    reason = desk.ask_reason()
    assert reason.earlier == one.event
    assert reason.earlier_file.occurred_at == day(5)


def test_the_edge_of_the_rule_to_a_hidden_file_with_the_same_bytes(desk):
    """The Edge would tell that the cell keeps the bytes of a hidden file."""
    desk.save("hr.xlsx", quote(1, style=1), 3, who=("bob",))
    desk.save("q.xlsx", quote(1, style=1), 4, is_kept=False)
    near = desk.save("near.xlsx", quote(1, "x"), 5)
    sent = desk.send("q.xlsx", quote(1), 9)
    assert len(desk.edges()) == 1
    assert desk.ask_file().file.id == near
    # The answer of a person counts for the same bytes in a file that alice may read.
    hidden = desk.save("plan.xlsx", quote(7), 3, who=("bob",))
    desk.write_edge("derived_from", sent.target_id, hidden)
    assert desk.about() == [("file", sent.id)]
    # Another sent copy with these bytes is not a file.
    desk.send("plan.xlsx", quote(7), 2)
    assert desk.about() == [("file", sent.id)]
    desk.save("copy.xlsx", quote(7), 6)
    assert desk.states() == [(sent.id, "known", None)]


def test_the_no_of_someone_else(desk):
    desk.save("q.xlsx", quote(1), 5, who=("alice", "bob"))
    first = desk.send("q.xlsx", quote(1, "x"), 9)
    desk.send("q.xlsx", quote(1, "x"), 10, owner="bob")
    desk.store.append(desk.ask_file("bob").no(desk.person("bob")))
    assert desk.about("alice") == [("file", first.id)]


# Which questions, and how many


def test_the_fourteen_days(desk):
    desk.save("q.xlsx", quote(1), 1)
    sent = desk.send("q.xlsx", quote(1, "x"), 2)
    assert desk.about() == []
    desk.today("2026-03-16T09:00:00+09:00")
    assert desk.about() == [("file", sent.id)]
    desk.today("2026-03-16T09:00:00.000000001+09:00")
    assert desk.about() == [] and desk.states() == []


def test_a_message_with_a_wrong_date(desk):
    desk.save("q.xlsx", quote(1), 1)
    desk.today(day(5))
    sent = desk.send("q.xlsx", quote(1, "x"), date="2031-01-01T00:00:00Z")
    old = desk.send("p.xlsx", quote(1, "y"), date="1999-01-01T00:00:00Z")
    assert desk.about() == [("file", sent.id)]
    desk.today(day(20))
    assert desk.about() == []
    assert old.id not in [id for id, _, _ in desk.states()]


def test_a_send_that_was_withdrawn(desk):
    desk.save("q.xlsx", quote(1), 1)
    desk.today("2026-03-25T09:00:00+09:00")
    first = desk.send("q.xlsx", quote(1, "x"), 12)
    second = desk.send("again.xlsx", quote(1, "x"), 13)
    early = desk.send("early.xlsx", quote(1, "y"), 2)
    late = desk.send("late.xlsx", quote(1, "y"), 14)
    assert desk.about() == [("file", late.id), ("file", second.id)]
    desk.withdraw(second)
    # The last one that counts is too long ago.
    desk.withdraw(late)
    assert desk.about() == [("file", first.id)]
    desk.withdraw(first)
    assert desk.about() == [] and desk.states() == []
    assert early.id not in [id for id, _, _ in desk.states()]


def test_at_most_five_and_the_last_ones_first(desk, monkeypatch):
    desk.save("q.xlsx", quote(1), 1)
    sends = [desk.send(f"{one}.xlsx", quote(1, f"{one}"), 7 + one) for one in range(7)]
    looked = []
    near_text = triage.Texts._candidates

    def candidates(*arguments: Any) -> Iterator[Any]:
        for one in near_text(*arguments):
            looked.append(one)
            yield one

    monkeypatch.setattr(triage.Texts, "_candidates", candidates)
    asked = desk.ask_all()
    assert [one.event for one in asked] == sends[:1:-1]
    # To compare a text takes time.
    assert len(looked) == 5
    # The person does not know two of them.
    skip = {asked[0].key, asked[3].key}
    left = [one for one in reversed(sends) if one not in (sends[6], sends[3])]
    assert [id for _, id in desk.about(skip=skip)] == [one.id for one in left]
    # The key is the same in another program.
    assert [one.key for one in desk.ask_all()] == [one.key for one in asked]
    assert len({one.key for one in asked}) == 5


def test_the_key_of_a_question_about_a_file(desk):
    """It stays for another send and another version, and not for another file."""
    desk.save("q.xlsx", quote(1), 5)
    desk.send("q.xlsx", quote(1, "x", "y"), 9)
    skip = {desk.ask_file().key}
    again = desk.send("again.xlsx", quote(1, "x", "y"), 10)
    version = desk.save("q.xlsx", quote(1, "z"), 6)
    one = desk.ask_file()
    assert (one.event, one.file.id) == (again, version)
    assert desk.ask_all(skip=skip) == []
    better = desk.save("better.xlsx", quote(1, "x", "y", "z"), 4)
    [one] = desk.ask_all(skip=skip)
    assert one.file.id == better


def test_the_key_after_the_content_is_destroyed(desk):
    """Without its text, the copy is another content with the same Events."""
    desk.save("q.xlsx", quote(1), 5)
    sent = desk.send("q.xlsx", quote(1, "x"), 9)
    before = desk.ask_file()
    desk.store.destroy([sent.target_id], actor_id=desk.person("alice"), policy=REQUEST)
    after = desk.ask_file()
    assert [before.candidate.rule, after.candidate.rule] == ["near-text", "same-name"]
    assert before.key == after.key
    assert desk.ask_all(skip=[before.key]) == []


def test_skip_after_the_cell_learned_of_an_older_send(desk):
    """The key has the first send, and `skip` can have that of a later one."""
    desk.save("q.xlsx", quote(1), 5)
    desk.send("q.xlsx", quote(1), 6)
    desk.save("q.xlsx", quote(1, "a"), 6)
    desk.send("q.xlsx", quote(1, "a"), 9)
    desk.send("p.xlsx", quote(1, "x"), 9)
    skip = [one.key for one in desk.ask_all()]
    assert [one.partition(":")[0] for one in skip] == ["file", "reason"]
    desk.send("q.xlsx", quote(1, "a"), 8)
    desk.send("p.xlsx", quote(1, "x"), 8)
    assert not {one.key for one in desk.ask_all()} & {*skip}
    assert desk.ask_all(skip=skip) == []


def test_a_file_that_was_saved_between_two_sends(desk):
    """The content was there before the file. So it was not made from it."""
    desk.send("q.xlsx", quote(1, "x"), 5)
    file = desk.save("q.xlsx", quote(1), 7)
    last = desk.send("q.xlsx", quote(1, "x"), 9)
    # For a PDF there is only the name, which says too little about a later file.
    for on in (5, 9):
        desk.send("q.pdf", b"%PDF", on)
    one = desk.ask_file()
    assert (one.event, one.file.id) == (last, file)
    assert not one.candidate.was_saved_before
    [edge] = desk.store.append(one.yes(desk.person("alice")))
    assert isinstance(edge, Edge) and edge.relation == "near_duplicate_of"


def test_the_version_from_before_the_first_of_two_sends(desk):
    files = [desk.save("q.xlsx", quote(1, f"{on}"), on) for on in (3, 7)]
    desk.send("q.xlsx", quote(1, "x"), 5)
    desk.send("q.xlsx", quote(1, "x"), 9)
    assert desk.ask_file().file.id == files[0]


def test_the_questions_about_files_come_first(desk):
    for name in "ab":
        desk.save(f"{name}.xlsx", quote(ord(name)), 1)
        desk.send(f"{name}.xlsx", quote(ord(name)), 8)
        desk.save(f"{name}.xlsx", quote(ord(name), "2"), 9)
    late = [
        desk.send(f"{one}.xlsx", quote(ord(one), "2"), on)
        for one, on in (("a", 15), ("b", 16))
    ]
    desk.save("q.xlsx", quote(1), 1)
    sends = [desk.send(f"{one}.xlsx", quote(1, f"{one}"), 10 + one) for one in range(4)]
    assert desk.about() == [
        *(("file", one.id) for one in reversed(sends)),
        ("reason", late[1].id),
    ]


def test_nobody_looks_at_the_files_if_all_are_known(desk, monkeypatch):
    desk.save("q.xlsx", quote(1), 5)
    desk.send("q.xlsx", quote(1), 9)
    monkeypatch.setattr(triage.Texts, "_candidates", None)
    assert desk.ask_all() == []


def test_a_send_that_the_texts_have_not_read(desk):
    desk.save("q.xlsx", quote(1), 5)
    desk.texts.update()
    sent = desk.send("q.pdf", b"%PDF", 9)
    principals = desk.principals("alice")
    assert not questions(desk.texts, desk.reader, principals)
    assert not report(desk.texts, desk.reader, principals).sent
    assert desk.about() == [("file", sent.id)]


@pytest.mark.parametrize("function", [questions, report])
def test_a_send_that_is_hidden_during_the_call(desk, monkeypatch, function):
    """Another thread takes the right to read it, and the other sends stay."""
    desk.save("q.xlsx", quote(1), 5)
    first = desk.send("q.xlsx", quote(1, "x"), 9)
    second = desk.send("other.xlsx", quote(1, "y"), 10)
    desk.texts.update()
    visible = desk.reader.visible

    def hide(principals: Any, ids: Any) -> Any:
        ids = set(ids)
        return visible(principals, ids) - ({second.target_id, second.id} & ids)

    before = triage.Texts._candidates

    def candidates(*arguments: Any) -> Iterator[Any]:
        monkeypatch.setattr(desk.reader, "visible", hide)
        yield from before(*arguments)

    monkeypatch.setattr(triage.Texts, "_candidates", candidates)
    result = function(desk.texts, desk.reader, desk.principals("alice"))
    asked = result if function is questions else result.sent
    assert [one.event for one in asked] == [first]


@pytest.mark.parametrize("name", ["_claims", "_sends"])
def test_ctrl_c_closes_the_store(desk, monkeypatch, name):
    """As for a method of the store. Otherwise the connection stays open."""
    desk.save("q.xlsx", quote(1, style=1), 5)
    sent = desk.send("q.xlsx", quote(1), 9)
    assert desk.edges()

    def interrupt(_: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(triage.json, "loads", interrupt)
    with pytest.raises(KeyboardInterrupt):
        getattr(triage, name)(desk.store, *([[sent.target_id]] * (name == "_sends")))
    assert desk.store._connection.closed


def test_the_reader_of_another_cell(desk, monkeypatch):
    monkeypatch.setattr(desk.reader, "cell_id", ids.uuid7())
    for function in (questions, report):
        with pytest.raises(ValueError, match="another cell"):
            function(desk.texts, desk.reader, [])


# You sent this version after another one. Why?


def test_a_question_about_a_reason(desk, tmp_path):
    files = [desk.save("q.xlsx", quote(1, f"{on}"), on) for on in (2, 4, 6)]
    first = desk.send("q.xlsx", quote(1, "2"), 3)
    second = desk.send("見積書.xlsx", quote(1, "4", style=1), 5)
    third = desk.send("q.xlsx", quote(1, "6"), 7)
    desk.today(day(12))
    late, early = desk.ask_all()
    assert isinstance(late, ReasonQuestion) and isinstance(early, ReasonQuestion)
    assert (late.kind, late.event, late.earlier) == ("reason", third, second)
    assert (late.version.id, late.file.id) == (third.target_id, files[2])
    assert late.earlier_file.id == files[1]
    assert (early.event, early.earlier) == (second, first)

    [decision] = desk.store.append(late.because("安くした。", desk.person("alice")))
    assert isinstance(decision, Decision)
    assert decision.subject_id == third.id
    assert decision.statement == "This version was sent for the stated reason."
    assert decision.reason.to_dict() == {
        "kind": "stated",
        "text": "安くした。",
        "stated_by": desk.person("alice"),
    }
    assert decision.occurred_at == third.occurred_at
    assert desk.about() == [("reason", second.id)]
    assert desk.about(skip=[early.key]) == []
    # The same file goes to someone else.
    desk.send("q.xlsx", quote(1, "6"), 8)
    assert desk.about(skip=[early.key]) == []
    check_store(desk.store, tmp_path)


def test_no_question_about_a_reason(desk):
    desk.save("q.xlsx", quote(1), 2)
    desk.save("q.xlsx", quote(1, style=1), 3)
    desk.save("other.xlsx", quote(2), 3)
    # The same text, another file, and one that nobody sent.
    desk.save("q.xlsx", quote(1, "x"), 4)
    desk.send("q.xlsx", quote(1), 7)
    desk.send("q.xlsx", quote(1, style=1), 8)
    desk.send("q.xlsx", quote(1), 9)
    desk.send("other.xlsx", quote(2), 10)
    assert desk.about() == []
    # Only the last send of the first text comes after this one.
    desk.send("changed.xlsx", quote(1, "x"), 7)
    assert desk.ask_reason().event.occurred_at == day(9)


def test_no_question_about_a_reason_for_a_file_made_from_another(desk):
    """An Edge between two files does not make them one Document. The names of the sent
    copies do not say which files they are."""
    old = desk.save("old.xlsx", quote(1), 2)
    new = desk.save("new.xlsx", quote(2), 3)
    desk.send("sent 1.xlsx", quote(1), 7)
    desk.send("sent 2.xlsx", quote(2), 8)
    desk.write_edge("derived_from", new, old)
    assert desk.about() == []


def test_two_versions_that_were_sent_at_the_same_time(desk):
    for style in (1, 2):
        desk.save("q.xlsx", quote(1, f"{style}"), style)
        desk.send(f"{style}.xlsx", quote(1, f"{style}"), 9)
    assert desk.about() == []


def test_the_file_with_the_name_of_what_was_sent_is_shown(desk):
    """The other one has a copy of each version, and each was saved later."""
    for on, text in ((2, "a"), (4, "b")):
        desk.save("q.xlsx", quote(1, text), on)
        desk.save("copy.xlsx", quote(1, text), on + 1)
        desk.send("q.xlsx", quote(1, text), on + 5)
    one = desk.ask_reason()
    assert (one.file.filename, one.earlier_file.filename) == ("q.xlsx", "q.xlsx")


def test_an_old_version_that_was_sent_again(desk):
    old, new = (desk.save("q.xlsx", quote(1, f"{on}"), on) for on in (2, 3))
    desk.send("q.xlsx", quote(1, "2"), 7)
    second = desk.send("q.xlsx", quote(1, "3"), 8)
    third = desk.send("q.xlsx", quote(1, "2"), 9)
    # The last send of each file counts, so nobody sent another version before the
    # second one than the first one did.
    late, early = desk.ask_all()
    assert isinstance(late, ReasonQuestion) and isinstance(early, ReasonQuestion)
    assert (late.event, late.file.id) == (third, old)
    assert (late.earlier, late.earlier_file.id) == (second, new)
    assert early.event == second and early.earlier.occurred_at == day(7)


def test_an_earlier_send_is_as_old_as_it_is(desk):
    desk.save("q.xlsx", quote(1, "a"), 1)
    desk.send("q.xlsx", quote(1, "a"), 1)
    desk.save("q.xlsx", quote(1, "b"), 2)
    desk.today("2027-03-01T00:00:00Z")
    date = "2027-02-20T00:00:00Z"
    sent = desk.send("q.xlsx", quote(1, "b"), date=date)
    assert desk.about() == [("reason", sent.id)]


def test_the_reason_after_a_yes(desk):
    """The two PDFs are connected with their versions only by the answers."""
    desk.save("q.xlsx", quote(1, "a"), 2)
    desk.send("q.pdf", b"%PDF 1", 7)
    desk.store.append(desk.ask_file().yes(desk.person("alice")))
    desk.save("q.xlsx", quote(1, "b"), 8)
    second = desk.send("q.pdf", b"%PDF 2", 9)
    assert desk.about() == [("file", second.id)]
    desk.store.append(desk.ask_file().yes(desk.person("alice")))
    one = desk.ask_reason()
    assert one.event == second and one.earlier.occurred_at == day(7)
    assert [one.file.occurred_at, one.earlier_file.occurred_at] == [day(8), day(2)]


@pytest.mark.parametrize("change", ["withdrawn", "of bob", "hidden", "moved"])
def test_an_earlier_send_that_does_not_count(desk, change):
    who = ("alice", "bob")
    name = "old/q.xlsx" if change == "moved" else "q.xlsx"
    desk.save(name, quote(1, "a"), 2, who=() if change == "moved" else who)
    owner = "bob" if change == "of bob" else "alice"
    first = desk.send("q.xlsx", quote(1, "a"), 7, owner=owner)
    desk.save("q.xlsx", quote(1, "b"), 8, who=who)
    desk.send("q.xlsx", quote(1, "b"), 9)
    if change == "withdrawn":
        assert len(desk.ask_all()) == 1
        desk.withdraw(first)
    if change == "hidden":
        desk.save("q.xlsx", quote(1, "b"), 8, who=("bob",))
        desk.save("near.xlsx", quote(1, "b", style=1), 8)
    assert [kind for kind, _ in desk.about()] == (
        ["file"] if change in ("moved", "hidden") else []
    )


def test_which_decisions_are_an_answer(desk):
    desk.save("q.xlsx", quote(1, "a"), 2)
    desk.save("q.xlsx", quote(1, "b"), 4)
    first = desk.send("q.xlsx", quote(1, "a"), 5)
    second = desk.send("q.xlsx", quote(1, "b"), 7)
    third = desk.send("q.xlsx", quote(1, "b"), 9)

    def decide(event: Event, reason: dict[str, Any]) -> Record:
        fields = {"subject_id": event.id, "statement": "Send it.", "reason": reason}
        [one] = desk.store.append([Draft(Decision, ids.uuid7(), fields)])
        return one

    stated = {"kind": "stated", "text": "x", "stated_by": desk.person("alice")}
    evidence = [{"record_id": first.id}]
    inferred = {"kind": "inferred", "text": "x", "evidence": evidence}
    # What software worked out is no answer, and neither is one about another version.
    decide(third, inferred | {"confidence": "high"})
    decide(first, stated)
    assert desk.about() == [("reason", third.id)]
    # One about an earlier send of the same file is.
    one = decide(second, stated)
    assert desk.about() == []
    desk.withdraw(one)
    assert desk.about() == [("reason", third.id)]


def test_a_send_of_the_file_itself(desk):
    """Another connector can say that a version in a folder was sent."""
    folder = Fixed()
    for on in (2, 5):
        event = FoundEvent(
            action="sent_external",
            key="sent",
            actor=someone("alice"),
            occurred_at=day(on + 5),
            recipients=(someone("x@out.example"),),
        )
        folder.found = [
            found(
                "q.xlsx",
                version=str(on),
                filename="q.xlsx",
                occurred_at=day(on),
                content=quote(1, f"{on}"),
                events=(event,),
                access=(AccessEntry(principal_kind="user", principal="alice"),),
            )
        ]
        desk.store.run(folder, keeps=lambda _: True)
    one = desk.ask_reason()
    assert (one.version.id, one.version.occurred_at) == (one.file.id, day(5))
    assert one.earlier_file.occurred_at == day(2)
    assert [state for _, state, _ in desk.states()] == ["known", "known"]


def test_which_events_are_the_last_send(desk):
    """The cell can learn of an older one later, and other Events say nothing."""
    first = desk.save("q.xlsx", quote(1), 2)
    second = desk.save("q.xlsx", quote(1, "x"), 3)
    desk.send("other.pdf", b"%PDF", 1)
    alice = Draft(Person, desk.person("alice"), {})

    def add(version: str, action: str, on: int) -> Record:
        target = Draft(Version, version, {})
        [one] = desk.store.append([event(alice, target, action, occurred_at=day(on))])
        return one

    sent = add(first, "sent_external", 7)
    add(second, "approved", 6)
    assert desk.states() == [(sent.id, "known", None)]
    assert desk.ask_all() == []
    early = add(second, "sent_external", 4)
    last = add(second, "sent_external", 10)
    add(second, "sent_external", 3)
    assert [
        (one.event, one.earlier)
        for one in desk.ask_all()
        if isinstance(one, ReasonQuestion)
    ] == [(last, sent), (sent, early)]


def test_the_file_of_a_reason_is_the_one_from_before_the_send(desk):
    files = [desk.save("q.xlsx", quote(1, "a", style=on), on) for on in (2, 3, 12)]
    desk.save("q.xlsx", quote(1, "b"), 8)
    late = desk.save("q.xlsx", quote(1, "b", style=1), 14)
    desk.send("q.xlsx", quote(1, "a"), 7)
    desk.send("q.xlsx", quote(1, "b", style=1), 9)
    one = desk.ask_reason()
    assert one.earlier_file.id == files[1]
    assert one.file.occurred_at == day(8) and one.file.id != late
    # The cell learns of an older version after the others.
    desk.save("q.xlsx", quote(1, "b", style=2), 6)
    assert desk.ask_reason().file.occurred_at == day(8)


def test_the_file_of_a_reason_that_was_saved_after_the_send(desk):
    desk.save("q.xlsx", quote(1), 2)
    first = desk.save("q.xlsx", quote(1, "x"), 12)
    desk.save("q.xlsx", quote(1, "x", style=1), 14)
    desk.send("q.xlsx", quote(1), 7)
    desk.send("q.xlsx", quote(1, "x"), 9)
    assert desk.ask_reason().file.id == first


@pytest.mark.parametrize("on", [3, 5])
def test_the_file_of_a_reason_is_the_one_with_the_earlier_version(desk, on):
    """Another file has the same text, and was saved before or after it."""
    old = desk.save("q.xlsx", quote(1), 2)
    file = desk.save("q.xlsx", quote(1, "x"), 4)
    desk.save("copy.xlsx", quote(1, "x"), on)
    # This is over 14 days ago, so only the second send leads to the file.
    desk.send("q.xlsx", quote(1), 3)
    desk.send("q.xlsx", quote(1, "x"), 9)
    one = desk.ask_reason()
    assert (one.file.id, one.earlier_file.id) == (file, old)


def test_a_file_that_began_as_a_copy_of_another(desk):
    """The two had the same bytes, and only one of them was sent."""
    desk.save("A.xlsx", quote(1), 1)
    desk.save("B.xlsx", quote(1), 2)
    desk.send("A.xlsx", quote(1), 3)
    desk.save("B.xlsx", quote(1, "b"), 5)
    desk.send("B.xlsx", quote(1, "b"), 6)
    assert desk.about() == []
    # A PDF of it has its name too.
    desk.save("A.xlsx", quote(1, "a"), 7)
    last = desk.send("A.pdf", b"%PDF", 8)
    desk.store.append(desk.ask_file().yes(desk.person("alice")))
    one = desk.ask_reason()
    assert one.event == last
    assert (one.file.filename, one.earlier_file.occurred_at) == ("A.xlsx", day(1))


def test_a_sent_copy_with_a_name_of_its_own(desk):
    """Then every file with these bytes can be the one."""
    desk.save("A.xlsx", quote(1), 1)
    desk.save("B.xlsx", quote(1), 2)
    desk.send("sent 1.xlsx", quote(1), 3)
    desk.save("B.xlsx", quote(1, "b"), 5)
    desk.send("sent 2.xlsx", quote(1, "b"), 6)
    one = desk.ask_reason()
    assert (one.file.filename, one.earlier_file.filename) == ("B.xlsx", "B.xlsx")


def test_a_copy_of_each_version_that_was_sent(desk):
    """The copies have the name of what was sent, and the file has another one."""
    for on, text in ((2, "a"), (5, "b")):
        desk.save("master.xlsx", quote(1, text), on)
        desk.save(f"out/{on}/Quote.xlsx", quote(1, text), on + 1)
        desk.send("Quote.xlsx", quote(1, text), on + 5)
    one = desk.ask_reason()
    assert (one.file.filename, one.file.occurred_at) == ("master.xlsx", day(5))
    assert one.earlier_file.occurred_at == day(2)


def test_two_files_with_the_same_versions(desk):
    """The question shows the one with the name of what was sent."""
    for on, text in ((2, "a"), (5, "b")):
        desk.save("backup.xlsx", quote(1, text), on)
        desk.save("A.xlsx", quote(1, text), on + 1)
        desk.send("A.xlsx", quote(1, text), on + 5)
    one = desk.ask_reason()
    assert (one.file.filename, one.earlier_file.filename) == ("A.xlsx", "A.xlsx")


def test_a_copy_that_is_sent_after_the_file(desk):
    """The question stays, and is about the send of the file."""
    desk.save("A.xlsx", quote(1, "a"), 2)
    first = desk.send("A.xlsx", quote(1, "a"), 7)
    desk.save("A.xlsx", quote(1, "b"), 3)
    second = desk.send("A.xlsx", quote(1, "b"), 8)
    key = desk.ask_reason().key
    desk.save("B.xlsx", quote(1, "b"), 9)
    desk.send("B.xlsx", quote(1, "b"), 10)
    one = desk.ask_reason()
    assert (one.event, one.earlier, one.key) == (second, first, key)
    assert (one.version.id, one.file.filename) == (second.target_id, "A.xlsx")
    # A copy with the first version is no older version of the file that is sent again.
    desk.save("C.xlsx", quote(1, "a"), 9)
    desk.send("C.xlsx", quote(1, "a"), 11)
    assert desk.about() == [("reason", second.id)]
    # After 14 days, the later send of the copy does not bring it back.
    desk.today("2026-03-23T09:00:00+09:00")
    assert len(desk.states()) == 2 and desk.about() == []


def test_the_name_of_each_send_counts(desk):
    """The bytes of A are sent as A, and later as B."""
    desk.save("A.xlsx", quote(1), 1)
    desk.save("B.xlsx", quote(1), 2)
    desk.send("A.xlsx", quote(1), 3)
    desk.save("B.xlsx", quote(1, "b"), 5)
    sent = desk.send("B.xlsx", quote(1, "b"), 6)
    assert desk.ask_all() == []
    last = desk.send("B.xlsx", quote(1), 10)
    one = desk.ask_reason()
    assert (one.event, one.earlier) == (last, sent)


@pytest.mark.parametrize("first", ["q.xlsx", "q.pdf"])
@pytest.mark.parametrize("style", [0, 1])
def test_a_pdf_of_the_same_version(desk, first, style):
    """A person gets no question why they sent one version after itself."""
    desk.save("q.xlsx", quote(1), 2)
    if style:
        desk.save("q.xlsx", quote(1, style=style), 8)
    desk.send(first, quote(1) if first == "q.xlsx" else b"%PDF 1", 7)
    desk.send("q.pdf", b"%PDF 2", 9)
    while asked := desk.ask_all():
        assert [one.kind for one in asked] == ["file"] * len(asked)
        assert isinstance(one := asked[0], FileQuestion)
        desk.store.append(one.yes(desk.person("alice")))
    assert {state for _, state, _ in desk.states()} == {"known"}
    # An older version was sent before both.
    desk.save("q.xlsx", quote(1, "old"), 1)
    early = desk.send("q.xlsx", quote(1, "old"), 1)
    asked = desk.ask_all()
    assert len(asked) == 2
    for one in asked:
        assert isinstance(one, ReasonQuestion) and one.earlier == early
    assert len({one.file.id for one in asked}) == 1 + style


def test_a_pdf_of_a_version_that_was_not_kept(desk):
    """Then the bytes tell whether it is the same version."""
    desk.save("q.xlsx", quote(1), 2, is_kept=False)
    desk.send("q.pdf", b"%PDF 1", 7)
    desk.store.append(desk.ask_file().yes(desk.person("alice")))
    second = desk.send("q.pdf", b"%PDF 2", 8)
    desk.store.append(desk.ask_file().yes(desk.person("alice")))
    assert desk.about() == []
    desk.save("q.xlsx", quote(1, "x"), 9, is_kept=False)
    third = desk.send("q.xlsx", quote(1, "x"), 10, is_kept=False)
    one = desk.ask_reason()
    assert (one.event, one.earlier) == (third, second)


def test_the_reason_of_a_file_that_was_sent_again_and_again(desk):
    """The question is about the last send, and its key about the first one."""
    desk.save("q.xlsx", quote(1), 1)
    desk.send("q.xlsx", quote(1), 2)
    desk.save("q.xlsx", quote(1, "x"), 3)
    first = desk.send("q.xlsx", quote(1, "x"), 7)
    key = desk.ask_reason().key
    last = desk.send("q.xlsx", quote(1, "x"), 8)
    one = desk.ask_reason()
    assert (one.event, one.version.id) == (last, last.target_id)
    assert one.key == key == f"reason:{first.id}"
    assert desk.ask_all(skip=[key]) == []


def test_the_later_record_of_two_sends_at_the_same_time(desk):
    """`seq` decides which one is the last."""
    desk.save("q.xlsx", quote(1), 5)
    sends = [desk.send(f"{name}.xlsx", quote(1, "x"), 9) for name in "abcd"]
    assert [one.seq for one in sends] == sorted(one.seq for one in sends)
    assert desk.ask_file().event == sends[-1]
    desk.withdraw(sends[-1])
    assert desk.ask_file().event == sends[-2]
    # And which question comes first.
    other = desk.send("e.xlsx", quote(1, "y"), 9)
    assert desk.about() == [("file", other.id), ("file", sends[-2].id)]


def test_the_files_of_a_reason_go_by_their_own_sends(desk):
    """Each version was saved again with the same text, and sent again after that."""
    old = desk.save("q.xlsx", quote(1), 2)
    desk.send("q.xlsx", quote(1), 3)
    desk.save("q.xlsx", quote(1, "x"), 5)
    desk.send("q.xlsx", quote(1, "x"), 6)
    late = desk.save("q.xlsx", quote(1, "x", style=1), 8)
    asked = desk.send("q.xlsx", quote(1, "x"), 9)
    one = desk.ask_reason()
    assert (one.event, one.file.id, one.earlier_file.id) == (asked, late, old)
    desk.save("q.xlsx", quote(1, style=1), 10)
    desk.send("q.xlsx", quote(1), 12)
    [_, one] = desk.ask_all()
    assert isinstance(one, ReasonQuestion) and one.event == asked
    assert (one.file.id, one.earlier_file.id) == (late, old)


def test_the_file_of_a_reason_with_a_wrong_date(desk):
    """The message has a date after the day on which the cell learned of it."""
    desk.today(day(9))
    desk.save("q.xlsx", quote(1), 1)
    desk.send("q.xlsx", quote(1), 2)
    file = desk.save("q.xlsx", quote(1, "x"), 5)
    desk.send("q.xlsx", quote(1, "x"), date="2031-01-01T00:00:00Z")
    desk.today(day(13))
    desk.save("q.xlsx", quote(1, "x", style=1), 12)
    assert desk.ask_reason().file.id == file


# The answers


@pytest.mark.parametrize(
    ("copy", "file", "unit"),
    [
        ("xlsx", "xlsx", "values"),
        ("docx", "docx", "paragraphs"),
        ("docx", "xlsx", "values or paragraphs"),
        ("xlsx", "docx", "values or paragraphs"),
    ],
)
def test_the_evidence_names_what_was_compared(desk, copy, file, unit):
    lines = [f"{number}. 納入の条件" for number in range(12)]

    def write(kind: str, *more: str) -> bytes:
        if kind == "docx":
            return docx([*lines, *more])
        return xlsx([[one] for one in [*lines, *more]])

    desk.save(f"q.{file}", write(file, "a"), 5)
    desk.send(f"q.{copy}", write(copy, "b"), 9)
    [edge] = desk.store.append(desk.ask_file().yes(desk.person("alice")))
    assert isinstance(edge, Edge)
    [_, evidence] = edge.evidence
    assert evidence.description == f"Both files have 12 of their 14 different {unit}."


def test_a_question_takes_one_answer(desk):
    desk.save("q.xlsx", quote(1), 5)
    desk.send("q.xlsx", quote(1, "x"), 9)
    alice = desk.person("alice")
    for first, second in (("yes", "no"), ("no", "yes")):
        one = desk.ask_file()
        size = desk.store.size()
        drafts = getattr(one, first)(alice)
        with pytest.raises(ValueError, match="another answer"):
            getattr(one, second)(alice)
        with pytest.raises(ValueError, match="another answer"):
            getattr(one, first)(desk.person("bob"))
        if first == "yes":
            continue
        # After a double click, the same drafts come again.
        desk.store.append(drafts)
        assert desk.store.append(getattr(one, first)(alice)) == []
        assert desk.store.size() == size + 2


def test_yes_twice(desk):
    desk.save("q.xlsx", quote(1), 5)
    desk.send("q.xlsx", quote(1, "x"), 9)
    one = desk.ask_file()
    assert len(desk.store.append(one.yes(desk.person("alice")))) == 1
    assert desk.store.append(one.yes(desk.person("alice"))) == []


def test_a_question_that_an_app_keeps(desk):
    """The person answers what they saw, also if another version is nearer now."""
    file = desk.save("q.xlsx", quote(1), 5)
    desk.send("q.xlsx", quote(1, "x"), 9)
    one = desk.ask_file()
    kept = pickle.loads(pickle.dumps(one))
    desk.save("q.xlsx", quote(1, "y"), 6)
    assert desk.ask_file().file.id != file
    [edge] = desk.store.append(kept.yes(desk.person("alice")))
    assert isinstance(edge, Edge) and edge.object_id == file
    # Both objects write the same record.
    assert desk.store.append(one.yes(desk.person("alice"))) == []


def test_an_answer_of_an_unknown_person(desk):
    """The store writes nothing, and a new object takes the right answer."""
    desk.save("q.xlsx", quote(1), 5)
    desk.send("q.xlsx", quote(1, "x"), 9)
    size = desk.store.size()
    with pytest.raises(ValueError, match="no record before it has this id"):
        desk.store.append(desk.ask_file().no(ids.uuid7()))
    assert desk.store.size() == size
    assert len(desk.store.append(desk.ask_file().no(desk.person("alice")))) == 2


def test_a_reason_takes_one_answer(desk):
    for on in (2, 5):
        desk.save("q.xlsx", quote(1, f"{on}"), on)
        desk.send("q.xlsx", quote(1, f"{on}"), on + 5)
    one, alice = desk.ask_reason(), desk.person("alice")
    for empty in ("", " \n"):
        with pytest.raises(ValueError, match="empty"):
            one.because(empty, alice)
    assert len(desk.store.append(one.because("x", alice))) == 1
    assert desk.store.append(one.because("x", alice)) == []
    for other in (("y", alice), ("x", desk.person("bob"))):
        with pytest.raises(ValueError, match="another answer"):
            one.because(*other)


# The report


def test_the_report(desk, monkeypatch):
    desk.save("q.xlsx", quote(1), 1)
    desk.save("known.xlsx", quote(2), 1)
    desk.save("hidden.xlsx", quote(3), 1, who=("bob",))
    desk.save("notes.txt", b"x", 1)
    desk.save("big.xlsx", quote(1), 1)
    sends = {
        "known": desk.send("known.xlsx", quote(2), 7),
        "open": desk.send("q.xlsx", quote(1, "x"), 8),
        "none": desk.send("none.xlsx", xlsx([["a"], ["b"]]), 9),
        "pdf": desk.send("none.pdf", b"%PDF", 10),
        "empty": desk.send("empty.xlsx", xlsx([[]]), 11),
        "not kept": desk.send("a.xlsx", quote(4), 12, is_kept=False),
        "destroyed": desk.send("b.xlsx", quote(5), 13),
        "damaged": desk.send("c.xlsx", quote(6)[:-9], 14),
        "named": desk.send("known.pdf", b"%PDF 2", 15),
        "refused": desk.send("q.pdf", b"%PDF 3", 16),
    }
    desk.texts.update()
    asked = questions(desk.texts, desk.reader, desk.principals("alice"))
    [no] = [one for one in asked if one.event == sends["refused"]]
    assert isinstance(no, FileQuestion)
    desk.store.append(no.no(desk.person("alice")))
    desk.store.destroy(
        [sends["destroyed"].target_id], actor_id=desk.person("alice"), policy=REQUEST
    )
    assert desk.states() == [
        (sends["refused"].id, "answered", None),
        (sends["named"].id, "open", None),
        (sends["damaged"].id, "not compared", "damaged"),
        (sends["destroyed"].id, "not compared", "destroyed"),
        (sends["not kept"].id, "not compared", "not kept"),
        (sends["empty"].id, "no candidate", None),
        (sends["pdf"].id, "no candidate", None),
        (sends["none"].id, "no candidate", None),
        (sends["open"].id, "open", None),
        (sends["known"].id, "known", None),
    ]
    principals = desk.principals("alice")
    told = report(desk.texts, desk.reader, principals)
    assert told.documents == 3
    for one in told.sent:
        assert one.version.id == one.event.target_id
        assert (one.question is not None) == (one.state in ("open", "answered"))
    asked = questions(desk.texts, desk.reader, principals)
    for one, line in zip(asked, (told.sent[1], told.sent[8]), strict=True):
        assert line.question and line.question.key == one.key
        assert (line.question.event, line.question.file) == (one.event, one.file)
    assert report(desk.texts, desk.reader, desk.principals("bob")).documents == 1
    assert report(desk.texts, desk.reader, []) == triage.Report((), 0)
    # Two reports of the same state are equal, although each has questions of its own.
    assert report(desk.texts, desk.reader, principals) == told


def test_a_text_that_is_too_large_to_be_compared(desk, monkeypatch):
    from mekoria_core import texts

    desk.save("q.xlsx", quote(1), 1)
    monkeypatch.setattr(texts, "_COMPARED", 20)
    sent = desk.send("p.xlsx", quote(1, "x"), 9)
    assert desk.states() == [(sent.id, "not compared", "too large")]


@pytest.mark.parametrize(
    ("sent_as", "order"),
    [
        ("q.xlsx", ["a/q.xlsx", "b/p.xlsx", "sent/more.xlsx", "sent/copy.xlsx"]),
        ("copy.xlsx", ["b/p.xlsx", "a/q.xlsx", "sent/copy.xlsx", "sent/more.xlsx"]),
        ("other.xlsx", ["b/p.xlsx", "a/q.xlsx", "sent/more.xlsx", "sent/copy.xlsx"]),
    ],
)
def test_the_files_of_a_sent_copy(desk, sent_as, order):
    desk.today(day(15))
    desk.save("a/q.xlsx", quote(1), 5)
    desk.save("b/p.xlsx", quote(1), 7)
    desk.save("hidden.xlsx", quote(1), 8, who=("bob",))
    desk.send(sent_as, quote(1), 9)
    # Someone files what was sent. These are not the files that it was made from.
    desk.save("sent/more.xlsx", quote(1), 11)
    desk.save("sent/copy.xlsx", quote(1), 12)
    # Another version of the same file is no second one.
    desk.save("b/p.xlsx", quote(1, style=1), 13)
    desk.texts.update()

    [one] = report(desk.texts, desk.reader, desk.principals("alice")).sent
    found = [f"{file.location}/{file.filename}"[1:] for file in one.files]
    assert found == order
    assert [file.occurred_at for file in one.files if file.filename == "p.xlsx"] == [
        day(7)
    ]


def test_the_order_of_the_files_goes_by_the_last_send(desk):
    desk.save("q.xlsx", quote(1), 5)
    desk.save("p.xlsx", quote(1), 6)
    desk.send("p.xlsx", quote(1), 7)
    desk.send("q.xlsx", quote(1), 9)
    desk.texts.update()

    [one] = report(desk.texts, desk.reader, desk.principals("alice")).sent
    assert [file.filename for file in one.files] == ["q.xlsx", "p.xlsx"]


def test_every_send_of_a_content(desk):
    """A reason is about one of them."""
    desk.save("q.xlsx", quote(1), 2)
    desk.send("q.xlsx", quote(1), 3)
    desk.save("q.xlsx", quote(1, "x"), 5)
    first = desk.send("q.xlsx", quote(1, "x"), 7)
    [reason] = desk.store.append(
        desk.ask_reason().because("New price.", desk.person("alice"))
    )
    # The first send is 18 days old then.
    desk.today(day(25))
    last = desk.send("final.xlsx", quote(1, "x", style=1), 20)
    desk.withdraw(desk.send("q.xlsx", quote(1, "x"), 21))
    desk.send("q.xlsx", quote(1, "x"), 22, owner="bob")
    desk.texts.update()

    alice = desk.principals("alice")
    [one] = report(desk.texts, desk.reader, alice).sent
    assert (one.event, one.events, one.reason) == (last, (first, last), None)
    about = desk.reader.about(alice, [event.id for event in one.events])
    assert about == [reason]


def test_the_sends_of_an_unknown_file(desk):
    sends = [desk.send("q.xlsx", quote(1), on) for on in (8, 9)]
    desk.texts.update()
    [one] = report(desk.texts, desk.reader, desk.principals("alice")).sent
    assert (one.files, one.events) == ((), tuple(sends))


# What the person may not read


@pytest.fixture
def two(
    server: str,
    new_database: Callable[[str], str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[list[Desk]]:
    """Two cells, of which only the first one gets the hidden files."""
    from mekoria_core.store import Store as OneStore

    names = [new_database("TEMPLATE prepared") for _ in range(2)]
    stores = [
        OneStore(conninfo(server, name, "app"), content=path / "c", keys=path / "k")
        for name in names
        for path in [tmp_path / name]
        if path.mkdir() is None
    ]
    readers = [Reader(conninfo(server, name, READER)) for name in names]
    try:
        yield [
            Desk(store, reader, monkeypatch)
            for store, reader in zip(stores, readers, strict=True)
        ]
    finally:
        for one in (*stores, *readers):
            one.close()


@pytest.mark.parametrize(
    ("seed", "destroyed"), [(0, 0), (2, 0), (4, 0), (5, 6), (6, 6), (7, 6)]
)
def test_the_same_questions_without_what_is_hidden(two, seed, destroyed):
    """What a person cannot read changes no question, and no line of the report."""
    chance = random.Random(seed)
    contents = [
        quote(number, *changed, style=style)
        for number in (1, 2)
        for changed in ((), ("x",), ("y",))
        for style in (0, 1)
    ]
    steps = []
    for _ in range(26):
        is_send = chance.random() < 0.5
        name = chance.choice(["a", "b", "c"])
        ending = chance.choice([".xlsx", ".pdf"]) if is_send else ".xlsx"
        steps.append(
            (
                "send" if is_send else "save",
                name + ending,
                chance.choice(contents)
                if ending == ".xlsx"
                else b"%PDF " + name.encode(),
                len(steps) + 1,
                chance.random() < 0.8,
                chance.choice(["alice", "alice", "bob"]),
            )
        )
    two[0].today("2026-03-27T00:00:00Z")
    gone = {one[3] for one in chance.sample(steps, destroyed)}
    for cell in two:
        versions = {}
        for kind, name, data, on, is_kept, who in steps:
            if who == "bob" and cell is two[1]:
                continue
            if kind == "send":
                sent = cell.send(name, data, on, is_kept=is_kept, owner=who)
                versions[on] = sent.target_id
            else:
                path = f"{who}/{name}"
                versions[on] = cell.save(path, data, on, is_kept=is_kept, who=(who,))
        # The Edges of the rule stay when their files are destroyed.
        cell.texts.update()
        for on in sorted(gone & versions.keys()):
            if cell.store._kept_content().find(versions[on]):
                actor = cell.person("alice")
                cell.store.destroy([versions[on]], actor_id=actor, policy=REQUEST)

    def seen(cell: Desk) -> Any:
        cell.texts.update()
        principals = cell.principals("alice")
        asked = questions(cell.texts, cell.reader, principals)
        told = report(cell.texts, cell.reader, principals)
        return (
            [
                (one.kind, one.key, one.event.id, one.version.id, one.file.id)
                + (
                    (one.candidate,)
                    if isinstance(one, FileQuestion)
                    else (one.earlier.id, one.earlier_file.id)
                )
                for one in asked
            ],
            [
                (one.event.id, one.state, one.why)
                + ([file.id for file in one.files], [send.id for send in one.events])
                for one in told.sent
            ],
            told.documents,
            # The answers have other ids in each cell.
            [
                (one.subject_id, one.object_id if isinstance(one, Edge) else None)
                for one in cell.reader.records(principals)
                if isinstance(one, Edge | Decision)
            ],
        )

    for turn in range(12):
        # Bob answers in the first cell, which alice must not notice.
        for one in questions(two[0].texts, two[0].reader, two[0].principals("bob")):
            answer(two[0], one, "bob", chance.random())
        first, second = map(seen, two)
        assert first == second, turn
        if not first[0]:
            break
        luck = chance.random()
        for cell in two:
            [one, *_] = questions(cell.texts, cell.reader, cell.principals("alice"))
            answer(cell, one, "alice", luck)
    else:
        pytest.fail("the questions have no end")
    # Each of these seeds has a question. Others can have none.
    assert turn


def answer(
    cell: Desk, one: FileQuestion | ReasonQuestion, who: str, luck: float
) -> None:
    person = cell.person(who)
    if isinstance(one, ReasonQuestion):
        drafts = one.because("So.", person)
    else:
        drafts = one.yes(person) if luck < 0.6 else one.no(person)
    cell.store.append(drafts)
