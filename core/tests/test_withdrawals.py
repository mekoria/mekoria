"""Answers and sends that a person takes back, and the shared reasons that are wrong
because of it. Those who see such a reason cannot notice, so none may be left."""

from dataclasses import replace
from typing import Any

import pytest
import test_triage
from drafts import check_store
from test_access import decision, event, person
from test_claims import shared_reason
from test_reasons import BOTH, reasons, send_versions, share
from test_series import remove, send_two
from test_texts import quote
from test_triage import Desk

from mekoria import ids
from mekoria.models import Decision, Edge, Event, Labels, Record
from mekoria.sdk import Draft
from mekoria_core import report, take_back

desk = test_triage.desk
COPY = quote(1, "x", "y")
"""What was sent. It is near the file, and has other bytes."""
FILE = quote(1, "x")


def back(desk: Desk, claim: Any, who: str = "alice", **more: Any) -> list[Record]:
    """Take a claim back, and return the new records."""
    return desk.store.append(take_back(desk.store, claim, desk.person(who), **more))


def about(desk: Desk, sent: Event) -> Any:
    """The question about a send."""
    [one] = [one for one in desk.ask_all() if one.event.id == sent.id]
    return one


def targets(records: list[Record]) -> list[str]:
    return [one.target_id for one in records if isinstance(one, Event)]


# A reason


@pytest.mark.parametrize("is_the_shared_one", [False, True])
def test_a_reason(desk, tmp_path, is_the_shared_one):
    """Alice can see only the shared one if nobody can read the mailbox any more."""
    send_versions(desk)
    question = desk.ask_reason()
    [shared, reason] = share(desk, "Wrong words.")
    claim = shared if is_the_shared_one else reason
    drafts = take_back(desk.store, claim, desk.person("alice"))
    assert targets(desk.store.append(drafts)) == [reason.id, shared.id]
    # The connection was lost, or an old screen still shows it.
    assert desk.store.append(drafts) == back(desk, claim) == []
    assert reasons(desk, "alice") == reasons(desk, "bob") == []
    assert desk.ask_reason().key == question.key
    check_store(desk.store, tmp_path)


def test_a_reason_that_is_not_shared(desk):
    send_versions(desk)
    me = desk.person("alice")
    [reason] = desk.store.append(desk.ask_reason().because("Wrong words.", me))
    # Another reason, about the same send, is right.
    [other] = desk.store.append([decision(reason.subject_id, me)])
    assert targets(back(desk, reason)) == [reason.id]
    assert list(desk.reader.decisions(desk.principals("alice"))) == [other]


def test_a_reason_about_two_files(desk):
    send_two(desk)
    me, alice = desk.person("alice"), desk.principals("alice")
    drafts = desk.ask_reason().because("New price.", me, is_shared=True)
    [shared, reason, edge] = desk.store.append(drafts)
    assert targets(back(desk, reason)) == [reason.id, shared.id]
    # Both are still versions of one file.
    assert desk.reader.get(alice, [edge.id]) == {edge.id: edge}
    assert targets(back(desk, edge)) == [edge.id]


def test_two_files_that_are_not_versions_of_one(desk):
    """The reason for the later one stays."""
    send_two(desk)
    me = desk.person("alice")
    drafts = desk.ask_reason().because("New price.", me, is_shared=True)
    [_, _, edge] = desk.store.append(drafts)
    assert targets(back(desk, edge)) == [edge.id]
    assert reasons(desk, "alice") == [("New price.", "event")]


@pytest.mark.parametrize("is_the_shared_one", [False, True])
def test_other_words(desk, tmp_path, is_the_shared_one):
    """14 days have passed and the older file is gone, so there is no question."""
    [_, file] = send_two(desk)
    me, alice = desk.person("alice"), desk.principals("alice")
    drafts = desk.ask_reason().because("Wrong words.", me, is_shared=True)
    [shared, reason, edge] = desk.store.append(drafts)
    remove(desk, "s/q_v2.xlsx")
    desk.today("2026-04-20T09:00:00+09:00")

    # Another person corrects them.
    boss = person("boss@example.co.jp")
    claim = shared if is_the_shared_one else reason
    drafts = take_back(desk.store, claim, boss.id, instead="Better words.")
    [_, *withdrawn, new] = desk.store.append([boss, *drafts])
    assert targets(withdrawn) == [reason.id, shared.id]
    assert [one.actor_id for one in withdrawn] == [boss.id] * 2
    assert desk.store.append(drafts) == []
    assert isinstance(new, Decision)
    for name in ("subject_id", "statement", "occurred_at"):
        assert getattr(new, name) == getattr(reason, name)
    stated = {"kind": "stated", "text": "Better words.", "stated_by": boss.id}
    assert new.reason.to_dict() == stated and new.labels == Labels()
    assert list(desk.reader.decisions(alice)) == [new]
    assert desk.ask_all() == []
    # Nothing about the file is left, and the Edge between the two is there once.
    decisions = desk.reader.about(alice, [file])
    assert [one for one in decisions if isinstance(one, Decision)] == []
    assert [one for one in desk.store.records() if isinstance(one, Edge)] == [edge]
    check_store(desk.store, tmp_path)


def test_other_words_from_an_old_screen(desk):
    """A second correction would leave two reasons for one send."""
    send_versions(desk)
    [shared, reason] = share(desk, "Wrong words.")
    [*_, better] = back(desk, reason, instead="Better words.")
    for one in (reason, shared):
        with pytest.raises(ValueError, match="taken back already"):
            take_back(desk.store, one, desk.person("alice"), instead="Other words.")
    back(desk, better, instead="The best words.")
    assert reasons(desk, "alice") == [("The best words.", "event")]
    assert reasons(desk, "bob") == []


def test_other_words_keep_the_labels(desk):
    """A filter that leaves out what is restricted must not give the new words."""
    send_versions(desk)
    [_, reason] = share(desk, "Wrong words.")
    more = {"confidentiality": "restricted", "x-project": "A-104"}
    me = desk.person("alice")
    desk.store.append([event(me, reason.id, "relabeled", **more)])
    [*_, new] = back(desk, reason, instead="Better words.")
    assert new.labels.to_dict() == more


def test_other_words_that_make_no_reason(desk):
    send_versions(desk)
    [sent, me] = desk.ask_reason().event, desk.person("alice")
    [_, reason] = share(desk)
    with pytest.raises(ValueError, match="empty"):
        take_back(desk.store, reason, me, instead=" ")

    inferred: dict[str, Any] = {"kind": "inferred", "text": "x", "confidence": "low"}
    inferred["evidence"] = [{"record_id": sent.id}]
    draft = decision(sent.id, me)
    fields = {**draft.fields, "reason": inferred}
    [other] = desk.store.append([replace(draft, fields=fields)])
    for claim in (sent, other):
        with pytest.raises(ValueError, match="no reason that a person stated"):
            take_back(desk.store, claim, me, instead="Better words.")
    assert targets(back(desk, other)) == [other.id]


@pytest.mark.parametrize(
    "value", [1, None, ["x"], "abc", "no record", "the send", "another reason"]
)
def test_a_label_of_another_program(desk, value):
    """It names no shared reason. So only the Decision that has it is withdrawn."""
    send_versions(desk)
    [question, me] = desk.ask_reason(), desk.person("alice")
    [sent, other] = question.event, decision(question.file.id, me)
    desk.store.append([other])
    draft = decision(sent.id, me)
    known = {
        "no record": ids.uuid7(),
        "the send": sent.id,
        "another reason": other.id,
    }
    label = known.get(value, value) if isinstance(value, str) else value
    fields = {**draft.fields, "labels": {"x-shared-as": label}}
    [reason] = desk.store.append([replace(draft, fields=fields)])
    assert targets(back(desk, reason)) == [reason.id]


def test_a_shared_reason_that_no_other_one_names(desk):
    """Another program wrote it. Nobody chose to share the new words."""
    send_versions(desk)
    draft = decision(desk.ask_reason().file.id, desk.person("alice"))
    fields = {**draft.fields, "labels": {"x-shared-reason": True}}
    [reason] = desk.store.append([replace(draft, fields=fields)])
    [withdrawn, new] = back(desk, reason, instead="Better words.")
    assert targets([withdrawn]) == [reason.id] and new.labels == Labels()


def test_a_label_that_changed_later(desk):
    """The two still belong together."""
    send_versions(desk)
    [shared, reason] = share(desk)
    fields = {"action": "relabeled", "actor_id": desk.person("alice")}
    fields |= {"target_id": reason.id, "changes": {"unset": ["x-shared-as"]}}
    desk.store.append([Draft(Event, ids.uuid7(), fields)])
    assert targets(back(desk, reason)) == [reason.id, shared.id]


# A send


def test_a_send(desk, tmp_path):
    """The message never left. Bob cannot see the send, so he cannot notice."""
    send_versions(desk)
    sent = desk.ask_reason().event
    [shared, _] = share(desk)
    assert targets(back(desk, sent)) == [sent.id, shared.id]
    assert back(desk, sent) == []
    assert reasons(desk, "bob") == []
    # Alice still sees her reason, and that it has no send.
    assert reasons(desk, "alice") == [("New price.",)]
    check_store(desk.store, tmp_path)


def test_one_of_two_sends(desk):
    """Two versions were sent, each for a reason of its own."""
    send_versions(desk)
    share(desk, "ACME asked.")
    desk.save("s/q.xlsx", quote(1, "y"), 10, who=BOTH)
    sent = desk.send("q.xlsx", quote(1, "y"), 11)
    [shared, _] = share(desk, "Beta asked.")
    assert targets(back(desk, sent)) == [sent.id, shared.id]
    assert reasons(desk, "bob") == [("ACME asked.", "version")]


def test_a_send_that_was_withdrawn_without_its_reasons(desk):
    """Another program did it."""
    send_versions(desk)
    sent = desk.ask_reason().event
    [shared, _] = share(desk)
    desk.withdraw(sent)
    assert reasons(desk, "bob") == [("New price.", "version")]
    assert targets(back(desk, sent)) == [shared.id]


def test_a_send_after_the_file_was_moved(desk):
    """Nobody can see the shared reason then, until a later file has the old path."""
    send_versions(desk)
    sent = desk.ask_reason().event
    share(desk)
    remove(desk, "s/q.xlsx", 10)
    back(desk, sent)
    desk.save("s/q.xlsx", quote(2), 12, who=("bob", "carol"))
    assert reasons(desk, "bob") == reasons(desk, "carol") == []


def test_a_send_by_someone_who_cannot_open_the_file(desk):
    """Bob reads the mailbox, and Carol can open the folder."""
    desk.send("other.txt", b"x", 1, owner="bob", is_kept=False)
    for number, data in enumerate((quote(1), quote(1, "x"))):
        desk.save("s/q.xlsx", data, 2 + 6 * number, who=("alice", "carol"))
        desk.send("q.xlsx", data, 3 + 6 * number, who=BOTH)
    sent = desk.ask_reason().event
    share(desk)
    assert reasons(desk, "carol") == [("New price.", "version")]
    back(desk, sent, "bob")
    assert reasons(desk, "carol") == []


def test_another_event(desk):
    """Another program can write an approval, and a reason for it."""
    send_versions(desk)
    [file, me] = desk.ask_reason().file, desk.person("alice")
    approved = event(me, file.id, "approved")
    [one, _] = desk.store.append([approved, decision(approved.id, me)])
    assert targets(back(desk, one)) == [one.id]


# A yes


def save_and_send(desk: Desk, folder: str = "beta", **who: tuple[str, ...]) -> None:
    """Save two versions of a file, and send the first one and a copy of the second."""
    readers = who.get("readers", ("alice",))
    desk.save(f"{folder}/q.xlsx", quote(1), 2, who=who.get("who", BOTH))
    desk.send("q.xlsx", quote(1), 3, who=readers)
    desk.save(f"{folder}/q.xlsx", FILE, 8, who=who.get("who", BOTH))
    desk.send("q.xlsx", COPY, 9, who=readers)


def say_yes(desk: Desk) -> Edge:
    [yes] = desk.store.append(desk.ask_file().yes(desk.person("alice")))
    assert isinstance(yes, Edge)
    return yes


def test_a_yes(desk, tmp_path):
    """The reason is about a later send of the same copy than the yes."""
    save_and_send(desk)
    yes = say_yes(desk)
    later = desk.send("q.xlsx", COPY, 12)
    [shared, reason] = share(desk, "ACME wants 10 % off.")
    assert reason.subject_id == later.id
    assert reasons(desk, "bob") == [("ACME wants 10 % off.", "version")]

    assert targets(back(desk, yes)) == [yes.id, shared.id]
    assert back(desk, yes) == []
    assert reasons(desk, "bob") == []
    assert reasons(desk, "alice") == [("ACME wants 10 % off.", "event")]
    assert desk.ask_file().file.id == yes.object_id
    check_store(desk.store, tmp_path)


def test_a_yes_for_a_file_that_was_saved_again(desk):
    """Its next version has the same bytes, and the reason is about that one."""
    save_and_send(desk)
    yes = say_yes(desk)
    desk.save("beta/q.xlsx", FILE, 11, who=BOTH)
    desk.send("q.xlsx", COPY, 12)
    [shared, _] = share(desk)
    assert shared.subject_id != yes.object_id
    assert targets(back(desk, yes)) == [yes.id, shared.id]


def test_a_yes_that_counted_for_the_file_of_a_colleague(desk):
    """Bob reads the mailbox, and his team has the file in a folder of its own. Alice
    cannot see his shared reason."""
    desk.send("other.txt", b"x", 1, owner="bob", is_kept=False)
    desk.save("t/q.xlsx", quote(1), 2, who=("bob", "carol"))
    desk.save("t/q.xlsx", FILE, 8, who=("bob", "carol"))
    save_and_send(desk, who=("alice",), readers=BOTH)
    yes = say_yes(desk)
    [question] = [one for one in desk.ask_all("bob") if one.kind == "reason"]
    drafts = question.because("10 % off.", desk.person("bob"), is_shared=True)
    [shared, _] = desk.store.append(drafts)
    assert desk.reader.get(desk.principals("alice"), [shared.id]) == {}
    assert reasons(desk, "carol") == [("10 % off.", "version")]
    back(desk, yes)
    assert reasons(desk, "carol") == []


def test_a_yes_that_counted_for_the_send_of_a_colleague(desk):
    """Bob reads the mailbox, and sent the same bytes from his own. Alice cannot see
    that send."""
    save_and_send(desk, readers=BOTH)
    yes = say_yes(desk)
    desk.send("q.xlsx", COPY, 12, owner="bob")
    share(desk, "10 % off.", "bob")
    back(desk, yes)
    assert reasons(desk, "alice") == []
    assert reasons(desk, "bob") == [("10 % off.", "event")]


def test_a_yes_for_another_file_than_that_of_the_reason(desk):
    """After the wrong yes, the right file came. The reason is about that one."""
    desk.save("beta/q.xlsx", FILE, 2, who=BOTH)
    desk.send("q.xlsx", COPY, 9)
    yes = say_yes(desk)
    desk.save("acme/r.xlsx", quote(1), 3, who=BOTH)
    desk.send("r.xlsx", quote(1), 4)
    right = desk.save("acme/r.xlsx", COPY, 8, who=BOTH)
    desk.send("r.xlsx", COPY, 12)
    [shared, _] = share(desk)
    assert shared.subject_id == right != yes.object_id
    assert targets(back(desk, yes)) == [yes.id]
    assert reasons(desk, "bob") == [("New price.", "version")]


RULE = {"kind": "rule", "rule": "equal-text", "rule_version": "1"}


@pytest.mark.parametrize(
    "more", [{}, {"relation": "near_duplicate_of"}, {"decided_by": RULE}]
)
@pytest.mark.parametrize("is_turned", [False, True])
def test_a_yes_with_another_edge_to_the_file(desk, more, is_turned):
    """As long as one of the two is valid, the reason is about the right file."""
    save_and_send(desk)
    yes = say_yes(desk)
    [shared, _] = share(desk)
    [relation, fields] = more.get("relation", yes.relation), {**more}
    fields.pop("relation", None)
    if relation == "near_duplicate_of":
        fields["similarity"] = 0.9
    ends = yes.subject_id, yes.object_id
    other = desk.write_edge(relation, *(ends[::-1] if is_turned else ends), **fields)
    if is_turned and relation == "derived_from":
        # The file was made from the copy. That says nothing of what was sent.
        assert targets(back(desk, yes)) == [yes.id, shared.id]
        return
    assert targets(back(desk, yes)) == [yes.id]
    assert reasons(desk, "bob") == [("New price.", "version")]
    if not more.get("decided_by"):
        assert targets(back(desk, other)) == [other.id, shared.id]


def test_a_yes_with_an_edge_of_another_rule(desk):
    """The questions do not count it, so nobody said that this is the right file."""
    save_and_send(desk)
    yes = say_yes(desk)
    [shared, _] = share(desk)
    ends = yes.subject_id, yes.object_id
    desk.write_edge("derived_from", *ends, decided_by={**RULE, "rule": "numbers"})
    assert targets(back(desk, yes)) == [yes.id, shared.id]


def test_a_yes_with_another_yes_for_a_later_send(desk):
    """It is about another Version with the bytes of the copy, and counts for both."""
    save_and_send(desk)
    yes = say_yes(desk)
    share(desk)
    later = desk.send("q.xlsx", COPY, 12)
    assert later.target_id != yes.subject_id
    desk.write_edge("derived_from", later.target_id, yes.object_id)
    assert targets(back(desk, yes)) == [yes.id]


def test_a_yes_with_an_answer_about_two_files(desk):
    """Alice says that her v3 is a version of her v2. These have the bytes of the copy
    and of the file of Bob, and say nothing of what he sent."""
    first, second, third = quote(1), quote(1, "x"), quote(1, "x", "y")
    for number, data in ((1, first), (2, second)):
        desk.save(f"b/q_v{number}.xlsx", data, number, who=("bob", "carol"))
    desk.save("s/q_v2.xlsx", second, 2)
    desk.save("s/q_v3.xlsx", third, 5)
    desk.send("q_v1.xlsx", first, 3, owner="bob")
    desk.send("q_v2.xlsx", second, 6)
    desk.send("q_v3.xlsx", third, 7)
    desk.send("q_v3.xlsx", third, 8, owner="bob")
    [yes] = desk.store.append(desk.ask_file("bob").yes(desk.person("bob")))
    [shared, _] = share(desk, "ACME wants 10 % off.", "bob")
    why = desk.ask_reason().because("It was cheaper.", desk.person("alice"))
    [_, edge] = desk.store.append(why)
    assert isinstance(edge, Edge) and reasons(desk, "carol") != []
    assert targets(back(desk, yes, "bob")) == [yes.id, shared.id]
    assert reasons(desk, "carol") == []


def test_a_yes_whose_file_was_sent_too(desk):
    """The yes says nothing of the send of the file itself."""
    save_and_send(desk)
    me, ends = desk.person("alice"), [desk.ask_file().event.target_id]
    ends.append(desk.ask_file().file.id)
    yes = desk.write_edge("near_duplicate_of", *ends, similarity=0.9)
    other = desk.save("acme/r.xlsx", COPY, 8, who=BOTH)
    sent = desk.send("q.xlsx", FILE, 12)
    desk.store.append(shared_reason(other, sent.id, me))
    assert targets(back(desk, yes)) == [yes.id]


def test_a_yes_for_a_file_with_the_bytes_of_the_copy(desk):
    """Nobody has to say it. So the reason is right without it."""
    send_versions(desk)
    [sent, file] = desk.ask_reason().event, desk.ask_reason().file
    share(desk)
    yes = desk.write_edge("derived_from", sent.target_id, file.id)
    assert targets(back(desk, yes)) == [yes.id]


def test_a_yes_and_a_shared_reason_about_a_document(desk):
    """Another program wrote it."""
    save_and_send(desk)
    [sent, file] = desk.ask_file().event, desk.ask_file().file
    yes = say_yes(desk)
    drafts = shared_reason(file.document_id, sent.id, desk.person("alice"))
    desk.store.append(drafts)
    assert targets(back(desk, yes)) == [yes.id]


def test_two_files_of_one_copy(desk):
    """The person said yes to both. Only one of them has a shared reason."""
    save_and_send(desk)
    yes = say_yes(desk)
    [shared, _] = share(desk)
    other = desk.save("acme/q.xlsx", quote(3), 8, who=BOTH)
    second = desk.write_edge("derived_from", yes.subject_id, other)
    assert targets(back(desk, yes)) == [yes.id, shared.id]
    assert targets(back(desk, second)) == [second.id]


def test_two_copies_of_one_file(desk):
    """Each has a yes and a shared reason. One yes was right."""
    save_and_send(desk)
    say_yes(desk)
    share(desk, "ACME asked.")
    desk.send("q.xlsx", quote(1), 10)
    sent, me = desk.send("q.xlsx", quote(1, "x", "z"), 11), desk.person("alice")
    [yes] = desk.store.append(about(desk, sent).yes(me))
    drafts = about(desk, sent).because("Beta asked.", me, is_shared=True)
    [shared, _] = desk.store.append(drafts)
    assert len(reasons(desk, "bob")) == 2
    assert targets(back(desk, yes)) == [yes.id, shared.id]
    assert reasons(desk, "bob") == [("ACME asked.", "version")]


# A question that waits for its answer


@pytest.mark.parametrize("is_the_send", [False, True])
def test_a_question_that_waited(desk, is_the_send):
    """The README tells the app to look for it before it writes a shared reason."""
    save_and_send(desk)
    yes = say_yes(desk)
    question = desk.ask_reason()

    def keys() -> list[str]:
        sent = report(desk.texts, desk.reader, desk.principals("alice")).sent
        return [one.reason.key for one in sent if one.reason]

    assert keys() == [question.key]
    back(desk, question.event if is_the_send else yes)
    assert keys() == []


# What nobody can take back


def test_no_claim(desk):
    save_and_send(desk)
    [edge, withdrawal] = desk.store.append(desk.ask_file().no(desk.person("alice")))
    for one in (edge, withdrawal, desk.store._record(edge.subject_id)):
        with pytest.raises(ValueError, match=f"cannot take back this {one.type}"):
            take_back(desk.store, one, desk.person("alice"))
