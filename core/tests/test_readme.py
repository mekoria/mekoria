"""The examples of the README for the files behind sent copies, the questions and their
answers, as they are printed there."""

import textwrap
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import test_triage
from conftest import CELL
from test_access import decision, entry, event
from test_run import Fixed, found, sent
from test_series import send_next, send_two
from test_texts import Mailbox, day, quote
from test_triage import Desk

from mekoria import ids
from mekoria.models import Decision, Event
from mekoria_core import Texts, take_back

desk = test_triage.desk


def example(start: str) -> str:
    """Return the example that starts with some text."""
    readme = (Path(__file__).parents[1] / "README.md").read_text("utf-8")
    blocks = [one.partition("```")[0] for one in readme.split("```python\n")[1:]]
    [code] = [one for one in map(textwrap.dedent, blocks) if one.startswith(start)]
    return code


def ask(
    desk: Desk,
    monkeypatch: pytest.MonkeyPatch,
    *answers: str | Callable[[], str],
    skip: frozenset[str] = frozenset(),
) -> tuple[list[str], set[str]]:
    """Run the example. It has to ask for just these answers. One can be a function that
    does something while the example waits. Return the types of the new records, and the
    keys of the questions to skip the next time."""
    code = example("from mekoria_core import questions")
    assert "tanaka@example.co.jp" in code and "skip = set()" in code
    code = code.replace("tanaka@example.co.jp", "alice")
    code = code.replace("skip = set()", f"skip = {set(skip)}")
    desk.texts.update()
    names: dict[str, Any] = {
        "ids": ids,
        "mailbox": ids.source_id(CELL, "imap", "alice"),
        "reader": desk.reader,
        "store": desk.store,
        "tanaka": desk.principals("alice"),
        "texts": desk.texts,
    }
    left = list(answers)

    def answer(text: str) -> str:
        print(text)
        one = left.pop(0)
        return one if isinstance(one, str) else one()

    monkeypatch.setattr("builtins.input", answer)
    before = desk.store.size()
    exec(code, names)
    assert not left
    return [record.type for record in desk.store.records(before)], names["skip"]


def test_questions(desk, monkeypatch, capsys):
    for number in range(4):
        desk.save(f"{number}.xlsx", quote(number), 5)
        desk.send(f"{number}.xlsx", quote(number, "x"), 9 + number)
    desk.send("0.xlsx", quote(0), 6)
    # With the file of the last one, there is a question about its reason.
    answers = "", "no", "maybe", "yes", " "
    types, skip = ask(desk, monkeypatch, *answers)
    assert types == ["edge", "event", "edge"]
    assert "Was it made from this file? 0.xlsx" in capsys.readouterr().out
    states = [state for _, state, _ in desk.states()]
    assert states == ["open", "answered", "open", "known", "known"]
    assert skip == {one.key for one in desk.ask_all()}
    [reason] = [key for key in skip if key.startswith("reason:")]
    others = frozenset(skip - {reason})
    answers = "The price was wrong.", "no"
    types, again = ask(desk, monkeypatch, *answers, skip=others)
    assert (types, again) == (["decision"], others)
    assert ask(desk, monkeypatch, skip=others) == ([], others)


def test_at_most_five_questions(desk, monkeypatch):
    for number in range(7):
        desk.save(f"{number}.xlsx", quote(number), 5)
        desk.send(f"{number}.xlsx", quote(number, "x"), 9 + number)
    types, skip = ask(desk, monkeypatch, *[""] * 5)
    assert not types and len(skip) == 5
    # The others come the next time.
    assert len(ask(desk, monkeypatch, "", "", skip=frozenset(skip))[1]) == 7


@pytest.mark.parametrize(
    ("answers", "types"),
    [
        (("no",), ["edge", "event"]),
        (("yes", "It was cheaper.", "yes"), ["decision", "decision", "edge"]),
        # It is shared only after a yes.
        (("yes", "It was cheaper.", ""), ["decision", "edge"]),
        # Every text is a reason after a yes.
        (("yes", "no", "no"), ["decision", "edge"]),
        (("yes", " "), []),
        (("",), []),
        (("No",), []),
        (("いいえ",), []),
    ],
)
def test_questions_about_two_files(desk, monkeypatch, capsys, answers, types):
    send_two(desk)
    found, skip = ask(desk, monkeypatch, *answers)
    assert found == types and len(skip) == (not types)
    printed = capsys.readouterr().out
    assert "You sent q_v3.xlsx" in printed and "before it: /s q_v2.xlsx" in printed
    assert "The file of this one: /s q_v3.xlsx\n" in printed
    # They read who will see the reason, and what else, before they share it.
    told = " ".join(printed.split())
    for point in (
        "with everyone who can open the file, now or later",
        "who can open another file with the same content",
        "or a later file with the same name in this folder",
        "the file was sent outside, when and why",
        "another version was sent before",
        "your name and address",
        "They do not see to whom it was sent, unless your words say it.",
        "You cannot stop sharing it",
        "your words stay in the records",
    ):
        assert (point in told) == (len(answers) == 3)


@pytest.mark.parametrize(
    ("wrong", "next_answers"),
    [("yes", [""]), ("send", []), ("file", ["Cheaper.", "yes"])],
)
def test_a_question_that_changes_while_it_waits(
    desk, monkeypatch, capsys, wrong, next_answers
):
    """Nobody reads a shared reason at a wrong file, and the person gets the question
    that is right then."""
    both, copy = ("alice", "bob"), quote(1, "x", "y")
    for folder, first in (("beta", 2), ("acme", 1)):
        desk.save(f"{folder}/q.xlsx", quote(1), first, who=both)
    desk.send("q.xlsx", quote(1), 3)
    file = desk.save("beta/q.xlsx", quote(1, "x"), 8, who=both)
    other = desk.save("acme/q.xlsx", quote(1, "z"), 7, who=both)
    sent = desk.send("q.xlsx", copy, 9)
    me = desk.person("alice")
    yes = desk.write_edge("derived_from", sent.target_id, file)

    def meanwhile() -> str:
        claim = sent if wrong == "send" else yes
        desk.store.append(take_back(desk.store, claim, me))
        if wrong == "file":
            desk.write_edge("derived_from", sent.target_id, other)
        return "yes"

    ask(desk, monkeypatch, "It was wrong.", meanwhile, *next_answers)
    assert capsys.readouterr().out.count("Your reason was not saved.") == 1
    # Bob can open both files, and not the mailbox.
    found = desk.reader.decisions(desk.principals("bob"))
    right = [("Cheaper.", other)] if wrong == "file" else []
    assert [(one.reason.text, one.subject_id) for one in found] == right


def test_the_two_folders(desk, monkeypatch, capsys):
    """The two questions name files with the same name."""
    for path, on in (("q/m_v1.xlsx", 1), ("q/C/m_v1.xlsx", 4), ("q/m_v2.xlsx", 7)):
        send_next(desk, path, on)
    ask(desk, monkeypatch, "no", "no")
    printed = capsys.readouterr().out
    assert printed.index("/q/C m_v1.xlsx") < printed.index("/q m_v1.xlsx")
    assert printed.count("The file of this one: /q m_v2.xlsx\n") == 2


def test_an_answer_ends_other_questions(desk, monkeypatch):
    """There are two at the start, and the first answer closes the series."""
    send_two(desk)
    send_next(desk)
    assert len(desk.ask_all()) == 2
    assert ask(desk, monkeypatch, "no") == (["edge", "event"], set())


class Folder(Fixed):
    kind = "fs"


def test_candidates(desk, capsys):
    code = example("from mekoria import ids\nfrom mekoria_core import Principal, Texts")
    files, mail = Folder("sales-share"), Mailbox("tanaka@example.co.jp")
    sales, tanaka = entry("group", "sales"), entry("user", "tanaka@example.co.jp")
    names = {1: "a.xlsx", 2: "b.xlsx"}
    files.found = [
        found(name, content=quote(number), filename=name, access=(sales,))
        for number, name in names.items()
    ]
    sends = (sent("x@out.example"),)
    mail.found = [
        found(
            f"1 {name}",
            content=quote(number, "x"),
            filename=name,
            access=(tanaka,),
            events=sends,
        )
        for number, name in names.items()
    ]

    def shown() -> list[str]:
        """What it prints about the sends, after a line about the texts."""
        opened = {"store": desk.store, "reader": desk.reader}
        exec(code, {"files": files, "mail": mail, **opened})
        return capsys.readouterr().out.splitlines()[1:]

    assert [line.split()[2] for line in shown()] == ["near-text"] * 2
    [first, second] = [one for one in desk.store.records() if isinstance(one, Event)]
    desk.store.append([event(first.actor_id, first.id, "relabeled", withdrawn=True)])
    assert [line.split()[0] for line in shown()] == [second.id]


def test_reasons(desk, capsys):
    code = example("for decision in reader.decisions(tanaka)")
    both = ("alice", "bob")
    desk.save("q.xlsx", quote(1), 2, who=both)
    desk.send("q.xlsx", quote(1), 3)
    desk.save("q.xlsx", quote(1, "x"), 5, who=both)
    sent = desk.send("見積.xlsx", quote(1, "x"), 6)
    me = desk.person("alice")
    desk.store.append(desk.ask_reason().because("New price.", me))

    def shown(who: str) -> str:
        exec(code, {"reader": desk.reader, "tanaka": desk.principals(who)})
        return capsys.readouterr().out

    wrote = "alice wrote: New price.\n"
    about = f"about 見積.xlsx that was sent {day(6)}\n"
    assert shown("alice") == f"{wrote}{about}to x@out.example\n"
    # Bob can open the file, and not the mailbox.
    assert shown("bob") == ""
    desk.withdraw(sent)
    assert shown("alice") == wrote


def test_a_shared_reason(desk, capsys):
    code = example("for decision in reader.decisions(tanaka)")
    for path, on in (("s/q_v2.xlsx", 2), ("s/q_v3.xlsx", 5)):
        desk.save(path, quote(1, path), on, who=("alice", "bob"))
        desk.send(path[2:], quote(1, path), on + 1)
    me = desk.person("alice")
    desk.store.append(desk.ask_reason().because("New price.", me, is_shared=True))

    def shown(who: str) -> list[str]:
        exec(code, {"reader": desk.reader, "tanaka": desk.principals(who)})
        return capsys.readouterr().out.splitlines()

    wrote, sent = "alice wrote: New price.", f"about q_v3.xlsx that was sent {day(6)}"
    assert shown("alice") == [wrote, sent, "to x@out.example"]
    like_it = f"which was sent, or a file like it, {day(6)}"
    assert shown("bob") == [wrote, "about /s q_v3.xlsx", like_it]


def test_a_timeline(desk, capsys):
    code = example("from mekoria_core import timeline")
    both = ("alice", "bob")
    for path, on in (("s/q_v2.xlsx", 2), ("s/q_v3.xlsx", 5)):
        desk.save(path, quote(1, path), on, who=both)
        desk.send(path[2:], quote(1, path), on + 1)
    me = desk.person("alice")
    desk.store.append(desk.ask_reason().because("New price.", me, is_shared=True))
    pdf = desk.send("q_v3.pdf", b"%PDF", 7)

    def shown(version: str, who: str = "alice") -> list[str]:
        desk.texts.update()
        names = {"texts": desk.texts, "reader": desk.reader, "version_id": version}
        exec(code, names | {"tanaka": desk.principals(who)})
        return capsys.readouterr().out.splitlines()

    file = desk.save("s/q_v4.xlsx", quote(1, "4"), 8, who=both)
    by_name = "  is in this list only because of its name"
    saved = [f"{day(2)} saved /s q_v2.xlsx version 1", by_name]
    saved_next = [f"{day(5)} saved /s q_v3.xlsx version 2", by_name]
    last = [f"{day(8)} saved /s q_v4.xlsx version 3"]
    [to, why] = "  to x@out.example", "  why: New price."
    assert shown(file) == [
        *saved,
        *(f"{day(3)} sent /s q_v2.xlsx version 1", by_name, to),
        *saved_next,
        *(f"{day(6)} sent /s q_v3.xlsx version 2", by_name, to, why),
        *(f"{day(7)} maybe sent /s q_v3.xlsx version 2", by_name, to),
        *("  Was q_v3.pdf made from q_v3.xlsx ?", f"  It was saved {day(5)}"),
        *last,
    ]
    reason = [f"{day(6)} reason /s q_v3.xlsx version 2", by_name, why]
    assert shown(file, "bob") == [*saved, *saved_next, *reason, *last]

    # The sent copy whose file is not known, a file that nobody sent, and one that is
    # left out.
    unknown = f"{day(7)} sent q_v3.pdf (its file is not known)"
    assert shown(pdf.target_id) == [unknown, to]
    desk.save("t/a_v1.xlsx", quote(2), 8)
    other = desk.save("t/x/a_v1.xlsx", quote(3), 9)
    assert shown(other) == [
        f"{day(9)} saved /t/x a_v1.xlsx version 1",
        "No send is known.",
        "Not in this list: /t a_v1.xlsx",
    ]


def test_taking_an_answer_back(desk):
    names: dict[str, Any] = {"person": desk.person("alice"), "store": desk.store}
    exec(example("from mekoria_core import take_back"), names)
    withdraw = names["withdraw"]

    def words(who: str) -> list[str]:
        found = desk.reader.decisions(desk.principals(who))
        return [one.reason.text for one in found]

    def answer(text: str) -> Decision:
        """Answer the only question, and share the reason."""
        drafts = desk.ask_reason().because(text, names["person"], is_shared=True)
        [_, reason, *_] = desk.store.append(drafts)
        assert isinstance(reason, Decision)
        return reason

    both, copy = ("alice", "bob"), quote(1, "x", "y")
    desk.save("beta/q.xlsx", quote(1), 2, who=both)
    desk.send("q.xlsx", quote(1), 3)
    desk.save("beta/q.xlsx", quote(1, "x"), 8, who=both)
    desk.send("q.xlsx", copy, 9)
    [yes] = desk.store.append(desk.ask_file().yes(names["person"]))
    # The reason is about this send, and the yes about the first one.
    sent = desk.send("q.xlsx", copy, 12)

    withdraw(answer("Wrong words."))
    assert words("alice") == words("bob") == []
    withdraw(answer("Wrong words."), "Better words. ")
    assert (words("alice"), words("bob")) == (["Better words."], [])
    [reason] = desk.reader.decisions(desk.principals("alice"))
    withdraw(reason, " ")
    assert words("alice") == []

    reason = answer("ACME wants 10 % off.")
    assert words("bob") == ["ACME wants 10 % off."]
    withdraw(yes)
    assert (words("alice"), words("bob")) == (["ACME wants 10 % off."], [])

    withdraw(reason)
    desk.store.append(desk.ask_file().yes(names["person"]))
    answer("It was cheaper.")
    assert words("bob") == ["It was cheaper."]
    withdraw(sent)
    assert (words("alice"), words("bob")) == (["It was cheaper."], [])


def test_reasons_that_are_about_something_else(desk, capsys):
    """Another app can write them."""
    code = example("for decision in reader.decisions(tanaka)")
    # The cell knows alice from this message.
    desk.send("hello.txt", b"hello", 1, is_kept=False)
    file, me = desk.save("q.xlsx", quote(1), 2), desk.person("alice")
    alice = desk.principals("alice")
    [version] = desk.reader.get(alice, [file]).values()
    document = version.document_id
    approved = event(me, file, "approved")
    # No connector writes this one, and the format allows it.
    sent = event(me, document, "sent_external")
    desk.store.append([approved, sent])
    subjects = (file, document, approved.id, sent.id)
    desk.store.append(decision(one, me) for one in subjects)

    exec(code, {"reader": desk.reader, "tanaka": alice})
    assert capsys.readouterr().out == "alice wrote: Cheaper.\n" * 4


def test_name_rules(desk):
    names: dict[str, Any] = {"store": desk.store, "Texts": Texts}
    exec(example("from mekoria_core import full_date"), names)
    desk.texts = names["texts"]
    send_two(desk, "s/見積書_20260301.xlsx", "s/見積書_最新版.xlsx")
    assert desk.ask_reason().is_other_file
