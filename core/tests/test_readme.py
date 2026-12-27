"""The examples of the README for the files behind sent copies, the questions and their
answers, as they are printed there."""

import textwrap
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
from mekoria.models import Event
from mekoria_core import Texts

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
    *answers: str,
    skip: frozenset[str] = frozenset(),
) -> tuple[list[str], set[str]]:
    """Run the example. It has to ask for just these answers. Return the types of the
    new records, and the keys of the questions to skip the next time."""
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
    monkeypatch.setattr("builtins.input", lambda _: left.pop(0))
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
    types, again = ask(desk, monkeypatch, "The price was wrong.", skip=others)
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
        (("yes", "It was cheaper."), ["decision", "edge"]),
        # Every text is a reason after a yes.
        (("yes", "no"), ["decision", "edge"]),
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


def test_the_two_folders(desk, monkeypatch, capsys):
    """The two questions name files with the same name."""
    for path, on in (("q/m_v1.xlsx", 1), ("q/C/m_v1.xlsx", 4), ("q/m_v2.xlsx", 7)):
        send_next(desk, path, on)
    ask(desk, monkeypatch, "no", "no")
    printed = capsys.readouterr().out
    assert printed.index("/q/C m_v1.xlsx") < printed.index("/q m_v1.xlsx")
    assert printed.count("you sent now is in /q\n") == 2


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
