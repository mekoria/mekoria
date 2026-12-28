"""The file behind a sent copy: Edges for equal texts, and candidates for the rest."""

import random
import sys
from collections.abc import Callable, Iterator
from dataclasses import replace
from itertools import count
from pathlib import Path
from types import FrameType
from typing import Any
from weakref import WeakSet

import pytest
from conftest import CELL, READER, conninfo
from drafts import check_store, edge, relabel
from office_files import LINK, docx, pack, paper, xlsx
from test_run import Fixed, found, someone

from mekoria import ids
from mekoria.models import AccessEntry, Edge, Event, Policy, Version
from mekoria.sdk import Draft, FoundEvent
from mekoria_core import Principal, Reader, Store, Texts, office, texts
from mekoria_core.texts import Candidate

REQUEST = Policy(kind="deletion_request", reference="DR-1")


class Mailbox(Fixed):
    kind = "imap"


def day(number: int) -> str:
    return f"2026-03-{number:02}T09:00:00+09:00"


class Office:
    """A cell with a folder and mailboxes, and people who read them."""

    def __init__(self, store: Store, reader: Reader) -> None:
        self.store = store
        self.reader = reader
        self.texts = Texts(store)

    def _run(self, connector: Fixed, is_kept: bool, name: str, **fields: Any) -> str:
        who = fields.pop("who")
        entries = [AccessEntry(principal_kind="user", principal=one) for one in who]
        connector.found = [found(name, access=tuple(entries), **fields)]
        self.store.run(connector, keeps=lambda _: is_kept)
        source = ids.source_id(CELL, connector.kind, connector.account)
        return ids.version_id(ids.document_id(source, name), fields["version"])

    def save(
        self,
        name: str,
        data: bytes,
        on: int = 1,
        *,
        who: tuple[str, ...] = ("alice",),
        is_kept: bool = True,
        account: str = "a",
    ) -> str:
        """Save a file at a path, and return the id of its Version. Another account is
        another Source, which can have the same paths."""
        [folder, _, filename] = name.rpartition("/")
        return self._run(
            Fixed(account),
            is_kept,
            name,
            version=str(on),
            location=f"/{folder}",
            filename=filename,
            occurred_at=day(on),
            content=data,
            who=who,
        )

    def send(
        self,
        name: str,
        data: bytes,
        on: int = 9,
        *,
        owner: str = "alice",
        who: tuple[str, ...] = (),
        is_kept: bool = True,
        date: str | None = None,
    ) -> Event:
        """Send a file outside, and return the Event. who can read the message, or if
        nobody is named, only its owner."""
        date = date or day(on)
        event = FoundEvent(
            action="sent_external",
            key="sent",
            actor=someone(owner),
            occurred_at=date,
            recipients=(someone("x@out.example"),),
        )
        id = self._run(
            Mailbox(owner),
            is_kept,
            f"{on} {name}",
            version="1",
            filename=name,
            occurred_at=date,
            content=data,
            events=(event,),
            who=who or (owner,),
        )
        [sent] = [one for one in self.store.events(id) if one.target_id == id]
        return sent

    def edges(self) -> list[Edge]:
        """Update the texts, and return every Edge of the cell."""
        self.texts.update()
        return [one for one in self.store.records() if isinstance(one, Edge)]

    def candidate(self, sent: Event, who: str = "alice") -> Candidate | None:
        self.texts.update()
        return self.ask(sent, who=who).get(sent.id)

    def ask(self, *sends: Event, who: str = "alice") -> dict[str, Candidate]:
        return self.texts.candidates(self.reader, self.principals(who), sends)

    def principals(self, who: str) -> list[Principal]:
        folders = [(Fixed.kind, "a"), (Fixed.kind, "b")]
        sources = [*folders, ("imap", "alice"), ("imap", "bob")]
        return [
            Principal(ids.source_id(CELL, *source), "user", who) for source in sources
        ]


@pytest.fixture
def keeping(app: str, tmp_path: Path) -> Iterator[Store]:
    with Store(app, content=tmp_path / "content", keys=tmp_path / "keys") as store:
        yield store


@pytest.fixture
def company(keeping: Store, server: str, database: str) -> Iterator[Office]:
    with Reader(conninfo(server, database, READER)) as reader:
        yield Office(keeping, reader)


TERMS = [[f"{number}. 本見積の条件"] for number in range(20)]
"""What every quote has."""


def quote(number: int, *changed: str, style: int = 0) -> bytes:
    """A quote with 20 cells of its template and 10 of its own. Each text in changed
    takes the place of one of these. Quotes with another style have other bytes."""
    own = [f"案件{number}-{place}" for place in range(10)]
    own[: len(changed)] = changed
    return xlsx([*TERMS, *([one] for one in own), *([[]] * style)])


# Edges for equal texts


@pytest.mark.parametrize("is_mail_first", [True, False])
def test_an_edge_for_a_sent_copy_with_the_same_text(company, is_mail_first, tmp_path):
    if is_mail_first:
        sent = company.send("q.xlsx", quote(1), 9)
    file = company.save("q.xlsx", quote(1, style=1), 12)
    if not is_mail_first:
        sent = company.send("q.xlsx", quote(1), 9)
    other = company.save("other.xlsx", quote(2), 3)
    result = company.texts.update()

    [found] = result.written
    assert not result.skipped and isinstance(found, Edge)
    ends = [sent.target_id, file]
    if is_mail_first:
        ends.reverse()
    assert [found.subject_id, found.object_id] == ends
    assert (found.relation, found.similarity) == ("near_duplicate_of", 1)
    [evidence] = found.evidence
    assert (
        evidence.description
        == "Both files have the same 30 values, each in the same place."
    )
    assert found.decided_by.to_dict() == {
        "kind": "rule",
        "rule": "equal-text",
        "rule_version": "1",
    }
    assert found.occurred_at == day(12)
    assert other not in ends
    # Nothing is new for these texts, and for those of a program that starts later.
    assert not company.texts.update().written
    assert not Texts(company.store).update().written
    check_store(company.store, tmp_path)


@pytest.mark.parametrize(
    ("data", "other", "words"),
    [
        (
            docx(["a", "b"]),
            docx(["a", "", "b"]),
            "the same 2 paragraphs, in the same order.",
        ),
        (docx(["a"]), docx(["a", ""]), "one paragraph, and it is the same."),
        (xlsx([["a"]]), xlsx([["a"], []]), "one value, and it is the same."),
    ],
)
def test_what_the_edge_says(company, data, other, words):
    company.save("a", data)
    company.send("a", other)
    [found] = company.edges()
    assert found.evidence[0].description == f"Both files have {words}"


def test_files_whose_texts_are_not_equal(company):
    company.save("a.xlsx", quote(1))
    company.save("empty.xlsx", xlsx([]))
    company.save("a.pdf", b"%PDF")
    company.save("not kept.xlsx", quote(3, style=1), is_kept=False)
    # The same bytes need no Edge, also if another file has the same text.
    company.save("b.xlsx", quote(1, style=1))
    company.send("a.xlsx", quote(1))
    company.send("changed.xlsx", quote(1, "x"))
    company.send("empty.xlsx", xlsx([[]]))
    company.send("a.pdf", b"%PDF-")
    company.send("not kept.xlsx", quote(3))
    company.save("kept.xlsx", quote(4))
    company.send("not kept too.xlsx", quote(4, style=1), is_kept=False)
    # Two files of the folder get none, and neither do two of a mailbox.
    company.save("c.xlsx", quote(5))
    company.save("d.xlsx", quote(5, style=1))
    company.send("e.xlsx", quote(6))
    company.send("f.xlsx", quote(6, style=1))
    assert company.edges() == []


def test_the_same_bytes_in_the_folder_that_are_not_kept(company):
    """The digest says already that the two are the same file."""
    company.save("a.xlsx", quote(1), is_kept=False)
    company.save("b.xlsx", quote(1, style=1))
    company.send("a.xlsx", quote(1))
    assert company.edges() == []


def test_one_edge_for_each_sent_copy(company):
    company.texts.update()
    first = company.send("1.xlsx", quote(1), 5)
    company.texts.update()
    # The first of three files gets the Edge. It is not that of the file saved first.
    files = [
        company.save(f"{one}.xlsx", quote(1, style=one), 9 - one) for one in (1, 2)
    ]
    [one] = company.edges()
    assert (one.subject_id, one.object_id) == (files[0], first.target_id)
    files.append(company.save("3.xlsx", quote(1, style=3), 1))
    assert company.edges() == [one]
    # Another mailbox has the same bytes, and gets an Edge of its own.
    second = company.send("1.xlsx", quote(1), 6, owner="bob")
    _, two = company.edges()
    assert (two.subject_id, two.object_id) == (second.target_id, files[0])
    # Another file does not replace the first one.
    company.store.destroy([files[0]], actor_id=first.actor_id, policy=REQUEST)
    assert company.edges() == [one, two]


@pytest.mark.parametrize("starts_again", [True, False])
def test_an_edge_that_was_withdrawn_stays_withdrawn(company, starts_again):
    company.save("1.xlsx", quote(1, style=1))
    sent = company.send("1.xlsx", quote(1))
    [one] = company.edges()
    actor = Draft(Event, sent.actor_id, {})
    company.store.append(
        [relabel(actor, Draft(Edge, one.id, {}), set={"withdrawn": True})]
    )
    # Another file with this text gives no second Edge either.
    company.save("2.xlsx", quote(1, style=2))
    if starts_again:
        company.texts = Texts(company.store)
    assert company.edges() == [one]


def test_the_edge_of_another_rule_changes_nothing(company):
    file = company.save("1.xlsx", quote(1, style=1))
    sent = company.send("1.xlsx", quote(1))
    ends = [Draft(Version, id, {}) for id in (sent.target_id, file)]
    company.store.append([edge(CELL, *ends, [ends[0]])])
    assert len(company.edges()) == 2


def test_a_content_that_is_kept_later(company):
    data = quote(1, style=1)
    files = [
        company.save(name, data, is_kept=False) for name in ("1.xlsx", "without ending")
    ]
    sent = company.send("1.xlsx", quote(1))
    assert company.edges() == []
    company.store.embed(files[1], data, actor_id=sent.actor_id)
    [one] = company.edges()
    assert one.object_id == files[1]
    # The first one is known since the start, by its name.
    company.store.embed(files[0], data, actor_id=sent.actor_id)
    company.send("2.xlsx", quote(1, style=2))
    _, two = company.edges()
    assert two.object_id == files[0]


def test_a_content_that_was_destroyed(company):
    files = [company.save(f"{one}.xlsx", quote(1, style=one)) for one in (1, 2)]
    sent = company.send("1.xlsx", quote(1))
    company.store.destroy([files[0]], actor_id=sent.actor_id, policy=REQUEST)
    [one] = company.edges()
    assert one.object_id == files[1]
    company.store.destroy([files[1]], actor_id=sent.actor_id, policy=REQUEST)
    again = company.send("2.xlsx", quote(1, style=3))
    assert company.edges() == [one]
    assert company.candidate(again) is None
    # Nothing of it is left in memory.
    company.store.destroy(
        [sent.target_id, again.target_id], actor_id=sent.actor_id, policy=REQUEST
    )
    company.texts.update()
    assert not company.texts._texts and not len(company.texts._index)


def test_one_of_two_files_with_a_text_was_destroyed(company):
    files = [company.save(f"{one}.xlsx", quote(1, style=one)) for one in (1, 2)]
    company.save("3.xlsx", quote(3))
    sent = company.send("x.xlsx", quote(1, "x"))
    company.texts.update()
    company.store.destroy([files[0]], actor_id=sent.actor_id, policy=REQUEST)
    assert company.candidate(sent).version_id == files[1]


def test_a_destroyed_file_with_another_ending(company):
    """The text of a workbook is read, whatever its name is."""
    file = company.save("quote.bak", quote(1, style=1))
    company.texts.update()
    sent = company.send("1.xlsx", quote(1), 9)
    company.store.destroy([file], actor_id=sent.actor_id, policy=REQUEST)
    assert company.edges() == []
    assert not len(company.texts._index)


def test_an_earlier_version_that_was_destroyed(company):
    """The other versions of the file are still compared."""
    first, second = (company.save("1.xlsx", quote(1, f"{on}"), on) for on in (1, 2))
    company.save("2.xlsx", quote(2))
    sent = company.send("1.xlsx", quote(1, "3"))
    company.texts.update()
    company.store.destroy([first], actor_id=sent.actor_id, policy=REQUEST)
    assert company.candidate(sent).version_id == second


def test_a_text_that_only_a_sent_copy_still_has(company):
    """Its number goes on, so a file that comes later is found by it."""
    file = company.save("1.xlsx", quote(1, style=1))
    sent = company.send("1.xlsx", quote(1))
    company.texts.update()
    company.store.destroy([file], actor_id=sent.actor_id, policy=REQUEST)
    company.texts.update()
    later = company.save("2.xlsx", quote(1, style=2), 2)
    company.save("3.xlsx", quote(3))
    near = company.send("x.xlsx", quote(1, "x"), 10)
    assert company.candidate(near).version_id == later


def test_a_file_that_cannot_be_read(company, monkeypatch, tmp_path):
    monkeypatch.setattr(office, "ITEMS", 35)
    monkeypatch.setattr(texts, "_FILE_BYTES", 20_000)
    bad = company.save("bad.xlsx", quote(1)[:-9])
    large = company.save("large.xlsx", xlsx([["a"]] * 36))
    heavy = company.save(
        "heavy.xlsx", xlsx([[random.Random(1).randbytes(25_000).hex()]])
    )
    body = f"<w:p/><w:altChunk r:id='a' xmlns:r='{LINK}'/>"
    imported = company.save("imported.docx", pack(paper(body)))
    changed = company.save("changed.xlsx", quote(2))
    gone = company.save("gone.xlsx", quote(3))
    refused = company.save("refused.xlsx", quote(5))
    company.save("large.bin", b"a" * 30_000)

    def path_of(id: str) -> Path:
        [[document]] = company.store._connection.execute(
            "SELECT document_id FROM mekoria.record WHERE id = %s", [id]
        )
        [path] = (tmp_path / "content/ocfl").glob(f"*/*/{document}/v1/content/content")
        path.parent.chmod(0o755)
        path.chmod(0o644)
        return path

    data = path_of(changed).read_bytes()
    path_of(changed).write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    path_of(gone).unlink()
    path_of(refused).chmod(0)
    company.save("good.xlsx", quote(4))
    company.send("good.xlsx", quote(4, style=1))
    result = company.texts.update()
    assert result.skipped == {
        **dict.fromkeys((bad, changed, gone), "damaged"),
        **dict.fromkeys((large, heavy), "too large"),
        imported: "unsupported",
        refused: "unreadable",
    }
    assert len(result.written) == 1
    assert not company.texts.update().skipped
    # A program that starts later tries it again.
    path_of(refused)
    assert refused not in Texts(company.store).update().skipped


def test_an_update_that_fails_goes_on_later(company, monkeypatch):
    for number in range(3):
        company.save(f"{number}.xlsx", quote(number, style=1))
        company.send(f"{number}.xlsx", quote(number))
    read = texts._read_text
    calls = []

    def fail_at(number: int) -> None:
        def reading(store: Store, id: str) -> Any:
            calls.append(id)
            if len(calls) == number:
                raise RuntimeError("the master key is not there")
            return read(store, id)

        calls.clear()
        monkeypatch.setattr(texts, "_read_text", reading)

    fail_at(4)
    with pytest.raises(RuntimeError, match="master key"):
        company.texts.update()
    assert len(calls) == 4
    # It does not read again what it has read.
    fail_at(0)
    append = company.store.append
    monkeypatch.setattr(texts, "_BATCH", 2)
    monkeypatch.setattr(company.store, "append", lambda drafts: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        company.texts.update()
    assert len(calls) == 3
    monkeypatch.setattr(company.store, "append", append)
    assert len(company.texts.update().written) == 3
    assert len(calls) == 3
    assert not company.texts.update().written


def test_a_result_has_what_a_failed_call_did(company, monkeypatch):
    bad = company.save("bad.xlsx", quote(9)[:-9])
    for number in range(2):
        company.save(f"{number}.xlsx", quote(number, style=1))
        company.send(f"{number}.xlsx", quote(number))
    append = company.store.append
    calls = []

    def second_fails(drafts: Any) -> list[Any]:
        calls.append(drafts)
        return append(drafts) if len(calls) != 2 else 1 / 0

    monkeypatch.setattr(texts, "_BATCH", 1)
    monkeypatch.setattr(company.store, "append", second_fails)
    with pytest.raises(ZeroDivisionError):
        company.texts.update()
    result = company.texts.update()
    assert result.skipped == {bad: "damaged"}
    assert list(result.written) == company.edges() and len(result.written) == 2


def test_an_error_while_a_text_goes_into_the_index(company, monkeypatch):
    file = company.save("1.xlsx", quote(1))
    company.save("2.xlsx", quote(2))
    sent = company.send("1.xlsx", quote(1, "x"))
    sample = texts._sample

    def fail(pieces: Any) -> Any:
        monkeypatch.setattr(texts, "_sample", sample)
        raise MemoryError

    monkeypatch.setattr(texts, "_sample", fail)
    with pytest.raises(MemoryError):
        company.texts.update()
    assert company.candidate(sent).version_id == file
    assert len(company.texts._index) == 2 * 30


class Stop(BaseException):
    """Such as KeyboardInterrupt, which can come between any two lines."""


def stop_at(place: int, function: Callable[[], object]) -> bool:
    """Stop a call before one of the lines that change the texts, and tell whether it
    had so many."""
    names = {"_read_page", "_file", "_read", "_add", "_forget", "_stem", "_sample"}
    names |= {"add", "remove"}
    lines = 0

    def tracer(frame: FrameType, kind: str, _: Any) -> Any:
        nonlocal lines
        code = frame.f_code
        if code.co_filename != texts.__file__ or code.co_name not in names:
            return None
        lines += kind == "line"
        if kind == "line" and lines == place:
            raise Stop
        return tracer

    before = sys.gettrace()
    sys.settrace(tracer)
    try:
        function()
    except Stop:
        return True
    finally:
        sys.settrace(before)
    return False


def state(one: Texts) -> Any:
    """What the texts know, but for their numbers, which can leave one out."""
    names = {text.number: text.digest for text in one._texts.values()}
    assert len(names) == len(one._texts)
    index = one._index
    return (
        {key: (set(text.files), set(text.sent)) for key, text in one._texts.items()},
        {key: set(files) for key, files in one._of_document.items() if files},
        {key: set(files) for key, files in one._of_stem.items() if files},
        {
            id: (file.text and file.text.digest, file.why)
            for id, file in one._files.items()
        },
        one._sent_at,
        {
            (pair >> 24, names[pair & 0xFFFFFF])
            for run in (*index._runs, index._last)
            for pair in run
        },
        one._skipped,
    )


def test_an_update_that_stops_at_any_line(company, monkeypatch):
    """The next call leaves what one call would have left."""
    monkeypatch.setattr(texts, "_RUN", 20)
    small = [xlsx([[f"{one}"] for one in range(n, n + 8)]) for n in (0, 4)]
    files = [
        company.save("1.xlsx", small[0], 1),
        company.save("1.xlsx", small[0], 2),
        company.save("2.xls", small[1], 3),
        company.save("bad.docx", small[0][:-9], 4),
        company.send("1.xlsx", small[0], 5).target_id,
        company.send("3.xlsx", xlsx([["a"]]), 6).target_id,
    ]
    company.texts.update()

    def forget(one: Texts, ids: list[str]) -> Callable[[], None]:
        return lambda: one._read_page(texts._Page([], set(), ids, [], []))

    for gone in ([], files[:2], [files[0], files[4], files[5]]):
        whole = Texts(company.store)
        whole.update()
        whole._skipped = {}
        forget(whole, gone)()
        for place in count(1):
            one = Texts(company.store)
            step = forget(one, gone) if gone else one.update
            if gone:
                one.update()
            was_stopped = stop_at(place, step)
            step()
            if not gone:
                one._skipped = {}
            assert state(one) == state(whole), place
            if not was_stopped:
                break
        assert place > 10


@pytest.mark.parametrize("is_destroyed", [True, False])
@pytest.mark.parametrize("which", [0, 1])
def test_a_content_that_is_gone_after_an_update_that_stopped(
    company, monkeypatch, which, is_destroyed
):
    """The call that stopped can have read its text, and the next one cannot."""
    files = [
        company.save("1.xlsx", quote(1, style=1)),
        company.send("1.xlsx", quote(1)).target_id,
    ]
    company.save("2.xlsx", quote(2))
    company.texts.update()
    read, gone = texts._read_text, set()

    def reading(store: Store, id: str) -> Any:
        if id not in gone:
            return read(store, id)
        if is_destroyed:
            return None
        raise office.Unreadable("the disk is not there")

    monkeypatch.setattr(texts, "_read_text", reading)
    for place in count(1):
        gone.clear()
        one = Texts(company.store)
        was_stopped = stop_at(place, one.update)
        gone.add(files[which])
        one.update()
        if is_destroyed:
            one._read_page(texts._Page([], set(), [*gone], [], []))
            index = one._index
            pairs = [pair for run in (*index._runs, index._last) for pair in run]
            assert {pair & 0xFFFFFF for pair in pairs} == {
                text.number for text in one._texts.values() if text.files
            }
            for text in one._texts.values():
                assert text.files or text.sent
        # The cell has the Edge. Without it, this would write it, or none.
        one._settled.clear()
        drafts = list(one._drafts())
        assert not (drafts and is_destroyed), place
        if not was_stopped:
            break
    assert place > 50


def test_the_time_of_an_edge_is_the_later_one(company):
    """The times are compared, and not how they are written."""
    company.save("q.xlsx", quote(1, style=1), 9)
    sent = company.send("q.xlsx", quote(1), date="2026-03-09T01:00:00Z")
    [one] = company.edges()
    assert one.occurred_at == sent.occurred_at < day(9)


def test_the_records_are_read_in_pages(company, monkeypatch):
    monkeypatch.setattr(texts, "_PAGE", 1)
    company.save("1.xlsx", quote(1, style=1), is_kept=False)
    company.save("2.xlsx", quote(1, style=2))
    company.send("1.xlsx", quote(1))
    assert len(company.edges()) == 1


def test_a_store_without_the_directories(store):
    with pytest.raises(ValueError, match="without the directories"):
        Texts(store)


# A file with the same text


def dates(first: str, second: str, style: int = 0) -> bytes:
    """Two texts with other dates have the same values, only in other places."""
    rows = [["納品", first], ["検収", second]]
    return xlsx([*TERMS, *rows, *([[]] * style)])


def test_a_file_with_the_same_text_comes_first(company):
    """The nearest text could be that of a file where two dates change places."""
    v1 = company.save("q.xlsx", dates("4/1", "5/1", 1), 1)
    company.save("q.xlsx", dates("5/1", "4/1"), 2)
    company.save("a.xlsx", dates("5/1", "4/1"), 1)
    for number in range(2, 6):
        company.save(f"{number}.xlsx", quote(number))
    sent = company.send("q.xlsx", dates("4/1", "5/1"))
    [one] = company.edges()
    assert one.object_id == v1
    assert company.candidate(sent) == Candidate(
        version_id=v1, rule="equal-text", was_saved_before=True, common=24, different=24
    )


def test_which_of_the_files_with_the_same_text(company):
    """Two cells of each one have the same value, which counts once."""
    company.save("hr/q.xlsx", quote(1, "x", "x", style=9), 5, who=("bob",))
    files = [
        company.save(f"{number}.xlsx", quote(1, "x", "x", style=number + 1), on)
        for number, on in enumerate((12, 8, 8, 4, 15))
    ]
    sends = [company.send("q.xlsx", quote(1, "x", "x"), on) for on in (3, 8, 13)]
    company.texts.update()
    found = company.ask(*sends)
    assert [found[one.id] for one in sends] == [
        Candidate(files[number], "equal-text", is_before, common=29, different=29)
        # A file with the time of the send counts as one from before. Of two with one
        # time, it is the one that the cell got last.
        for number, is_before in ((3, False), (2, True), (0, True))
    ]


def test_a_form_that_was_sent_empty(company):
    """All that it has is the template, which does not count for the nearest text."""
    form = company.save("form.xlsx", xlsx(TERMS))
    for number in range(4):
        company.save(f"{number}.xlsx", quote(number))
    sent = company.send("form.xlsx", xlsx([*TERMS, []]))
    assert company.candidate(sent).version_id == form
    # Somebody who does not see the form gets no candidate.
    theirs = company.send("form.xlsx", xlsx([*TERMS, []]), 10, owner="bob")
    for number in range(4, 8):
        company.save(f"hr/{number}.xlsx", quote(number), who=("bob",))
    assert company.candidate(theirs, "bob") is None


# The file with the nearest text


def test_the_file_that_a_copy_was_made_from(company):
    files = [company.save(f"{one}.xlsx", quote(one)) for one in range(25)]
    sends = [
        company.send(f"{one}.xlsx", quote(one, "値引", "x"), 9 + one) for one in (3, 7)
    ]
    # Nothing in it is that of a file, but the template.
    sends.append(company.send("new.xlsx", quote(99), 20))
    company.texts.update()
    found = company.ask(*sends)
    assert found == {
        send.id: Candidate(
            version_id=files[number],
            rule="near-text",
            was_saved_before=True,
            common=28,
            different=32,
        )
        for send, number in zip(sends, (3, 7), strict=False)
    }
    assert found[sends[0].id].similarity == 28 / 32


def test_a_document_of_word(company):
    terms = [f"第{one}条 甲は乙に委託する" for one in range(10)]
    own = [[f"{one}-{place}" for place in range(5)] for one in range(4)]
    files = [company.save(f"{n}.docx", docx(terms + one)) for n, one in enumerate(own)]
    sent = company.send("c.docx", docx([*terms, *own[2][:4], "changed"]))
    assert company.candidate(sent).version_id == files[2]


def test_the_content_says_what_a_file_is_and_not_its_name(company):
    file = company.save("copy of 1.bak", quote(1))
    company.save("2.xlsx", quote(2))
    assert company.candidate(company.send("1.dat", quote(1, "x"))).version_id == file


def test_the_version_that_was_sent(company):
    versions = [quote(1), quote(1, "a", "b"), quote(1, "c", "d", "e")]
    v1, v2, v3 = (
        company.save("q.xlsx", data, on)
        for data, on in zip(versions, (2, 4, 12), strict=True)
    )
    for number in range(2, 5):
        company.save(f"{number}.xlsx", quote(number))

    def version(data: bytes, on: int) -> tuple[str, bool] | None:
        one = company.candidate(company.send("q.xlsx", data, on))
        return one and (one.version_id, one.was_saved_before)

    assert version(quote(1, "x"), 5) == (v1, True)
    assert version(quote(1, "a", "b", "x"), 6) == (v2, True)
    # The best one of those that were saved before, and not the best one of all.
    assert version(quote(1, "c", "d", "e", "x"), 7) == (v2, True)
    assert version(quote(1, "c", "d", "e", "x"), 13) == (v3, True)
    # No earlier one is near enough. The copy was made from a state between the two.
    changed = [f"new {place}" for place in range(10)]
    v4 = company.save("q.xlsx", quote(1, *changed), 20)
    assert version(quote(1, *changed[:9], "x"), 14) == (v4, False)
    # Two versions are equally good: the last one before the send, the first one after.
    v5 = company.save("q.xlsx", quote(1, *changed, style=1), 22)
    assert version(quote(1, *changed[:9], "x"), 15) == (v4, False)
    assert version(quote(1, *changed[:9], "x"), 22) == (v5, True)
    assert version(quote(1, *changed[:9], "x"), 23) == (v5, True)


def test_the_date_of_a_message_can_be_wrong(company):
    """The time when the cell got the copy counts if it is earlier."""
    file = company.save("q.xlsx", quote(1), 2)
    company.save("other.xlsx", quote(2))
    sent = company.send("q.xlsx", quote(1, "x"), date="2099-01-01T00:00:00Z")
    now = sent.recorded_at
    connector = Fixed()
    entry = AccessEntry(principal_kind="user", principal="alice")
    future = found(
        "q.xlsx",
        version="later",
        occurred_at="2098-01-01T00:00:00Z",
        content=quote(1, "x", "y"),
        filename="q.xlsx",
        access=(entry,),
    )
    connector.found = [future]
    company.store.run(connector, keeps=lambda _: True)
    assert now < future.occurred_at < sent.occurred_at
    assert company.candidate(sent).version_id == file


def test_copies_of_a_file_count_once(company):
    """Otherwise what 25 copies have would be a template, and count for nothing."""
    first, *_ = [
        company.save(f"copy {one}.xlsx", quote(1, style=one)) for one in range(25)
    ]
    for number in range(2, 5):
        company.save(f"{number}.xlsx", quote(number))
    sent = company.send("q.xlsx", quote(1, "x"))
    one = company.candidate(sent)
    assert (one.version_id, one.common, one.different) == (first, 29, 31)
    assert len(company.texts._index) == 4 * 30


def test_many_versions_of_a_document_count_as_one_file(company, monkeypatch):
    """What they have in common belongs to this file and to no template. The nearest
    ones of them are compared, and not the last ones."""
    monkeypatch.setattr(texts, "_NEAR", 3)
    versions = [company.save("q.xlsx", quote(1, f"day {on}"), on) for on in range(1, 9)]
    for number in range(2, 6):
        company.save(f"{number}.xlsx", quote(number, f"other {number}"))
    others = [f"other {number}" for number in range(2, 6)]
    first = company.send("q.xlsx", quote(1, "day 4", "x"), 9)
    second = company.send("q.xlsx", quote(1, "day 99", *others), 10)
    company.texts.update()
    found = company.ask(first, second)
    assert [found[one.id].version_id for one in (first, second)] == [
        versions[3],
        versions[7],
    ]


def test_only_the_nearest_files_are_read_again(company, monkeypatch):
    monkeypatch.setattr(texts, "_NEAR", 3)
    for number in range(8):
        company.save(f"{number}.xlsx", quote(number))
    sent = company.send("q.xlsx", quote(5, "x"))
    company.texts.update()
    read, ids_read = texts._read_text, []

    def reading(store: Store, id: str) -> Any:
        ids_read.append(id)
        return read(store, id)

    monkeypatch.setattr(texts, "_read_text", reading)
    assert company.ask(sent).keys() == {sent.id}
    assert len(ids_read) == len(set(ids_read)) == 4


def test_what_most_files_have_counts_little(company):
    """One of the near files is from another template."""
    for number in range(4):
        company.save(f"{number}.xlsx", quote(number))
    company.save("list.xlsx", xlsx([["案件9-9"], ["案件9-8"], ["x"]]))
    assert company.candidate(company.send("9.xlsx", quote(9))) is None


def test_what_all_files_have_does_not_count(company):
    """The other files show what the template is."""
    files = [company.save(f"{one}.xlsx", quote(one, f"顧客{one}")) for one in range(4)]
    # Half of the pieces of this one are those of the file of the same customer.
    other = company.send("a.xlsx", quote(9, "顧客2"), 9)
    empty = company.send("b.xlsx", xlsx(TERMS), 10)
    changed = quote(2, "顧客2", *(f"new {one}" for one in range(6)))
    near = company.send("c.xlsx", changed, 11)
    company.texts.update()
    found = company.ask(other, empty, near)
    assert {id: one.version_id for id, one in found.items()} == {near.id: files[2]}


def test_a_person_who_sees_one_file(company):
    """Nothing shows what the template is, so the texts have to be nearer."""
    file = company.save("1.xlsx", quote(1))
    company.save("2.xlsx", quote(2), who=("bob",))
    other = company.send("a.xlsx", quote(3), 9)
    far = company.send("b.xlsx", quote(1, *(f"new {one}" for one in range(6))), 10)
    near = company.send("c.xlsx", quote(1, *(f"new {one}" for one in range(5))), 11)
    company.texts.update()
    [(id, one)] = company.ask(other, far, near).items()
    assert (id, one.version_id, one.common, one.different) == (near.id, file, 25, 35)


def test_a_large_text_is_found_by_a_sample(company, monkeypatch):
    monkeypatch.setattr(texts, "_SAMPLE", 40)
    template = [[f"T{one}"] for one in range(150)]
    files = [
        company.save(
            f"{one}.xlsx", xlsx([*template, *[[f"{one} {n}"] for n in range(150)]])
        )
        for one in range(6)
    ]
    assert company.texts.update()
    assert len(company.texts._index) == 6 * 40
    rows = [*template, *[[f"4 {n}"] for n in range(10, 150)]]
    one = company.candidate(company.send("a.xlsx", xlsx(rows)))
    # The whole texts are compared, and not the samples.
    assert (one.version_id, one.common, one.different) == (files[4], 290, 300)


def test_the_sample_is_the_same_in_any_order():
    """Otherwise two texts with the same pieces could have none in their samples."""
    pieces = [f"{one}" for one in range(1000)]
    assert texts._sample(pieces) == texts._sample(reversed(pieces))
    assert len(texts._sample(pieces)) == 512


def test_a_value_that_few_files_have_counts_more(company):
    """The copy has three values in common with most files, and two with only one."""

    def file(*values: str) -> bytes:
        return xlsx([*TERMS, *([value] for value in values)])

    many = "東京", "大阪", "名古屋"
    for number in range(6):
        company.save(f"{number}.xlsx", file(*many, f"{number}"))
    right = company.save("right.xlsx", file("ねじ", "ばね", "x"))
    sent = company.send("s.xlsx", file(*many, "ねじ", "ばね", "y"))
    assert company.candidate(sent).version_id == right


def test_an_unrelated_file_does_not_show_the_template(company):
    """It has one cell in common with the copy, as many files have."""
    company.save("1.xlsx", quote(1, "合計"))
    sent = company.send("3.xlsx", quote(3, "合計"))
    assert company.candidate(sent) is None
    company.save("list.xlsx", xlsx([["合計"], ["在庫"], ["棚"]]))
    assert company.candidate(sent) is None


@pytest.mark.parametrize("answers", ["abc", "aaab"])
def test_forms_with_a_few_answers_each(company, monkeypatch, answers):
    """Many files have each answer, or most have it, so no single one tells which file
    is near. More files are equally near by a part of the answers than are compared."""
    monkeypatch.setattr(texts, "_NEAR", 3)
    rng = random.Random(1)
    forms = list(dict.fromkeys(tuple(rng.choices(answers, k=9)) for _ in range(60)))

    def form(answers: tuple[str, ...], *more: str) -> bytes:
        rows = [[f"{place}: {one}"] for place, one in enumerate(answers)]
        return xlsx([*rows, *([one] for one in more)])

    files = [company.save(f"{n}.xlsx", form(one)) for n, one in enumerate(forms)]
    picked = range(5, len(forms), 9)
    sends = [
        company.send(f"{n}.xlsx", form(forms[n], "x"), day)
        for day, n in enumerate(picked, 9)
    ]
    company.texts.update()
    found = company.ask(*sends)
    assert [found[one.id].version_id for one in sends] == [files[n] for n in picked]


def test_the_reports_of_one_customer(company, monkeypatch):
    """They have the name of the customer, which few files have. The answers, which many
    have, tell which of the reports it is."""
    monkeypatch.setattr(texts, "_NEAR", 3)
    rng = random.Random(2)
    answers = [tuple(rng.choices("良良良否", k=9)) for _ in range(40)]

    def report(number: int, *more: str) -> bytes:
        rows = [f"{place}: {one}" for place, one in enumerate(answers[number])]
        return xlsx([[one] for one in (f"顧客{number % 4}", "週報", *rows, *more)])

    files = [company.save(f"{n}.xlsx", report(n)) for n in range(40)]
    picked = [n for n in range(5, 40, 3) if answers[n % 4 :: 4].count(answers[n]) == 1]
    sends = [
        company.send(f"{n}.xlsx", report(n, "備考"), on)
        for on, n in enumerate(picked, 9)
    ]
    company.texts.update()
    found = company.ask(*sends)
    assert [found[one.id].version_id for one in sends] == [files[n] for n in picked]
    assert len(picked) > 6


def test_the_nearest_of_many_versions(company, monkeypatch):
    """No value is that of one version only, and the nearest one is not among the last
    ones, which come first if several are equally near."""
    monkeypatch.setattr(texts, "_NEAR", 5)

    def form(number: int, *more: str) -> bytes:
        bits = [f"{place}: {number >> place & 1}" for place in range(4)]
        return xlsx([[one] for one in (*bits, *more)])

    versions = [company.save("form.xlsx", form(n), n + 1) for n in range(12)]
    for other in range(6):
        company.save(f"{other}.xlsx", form(other + 9, f"other {other}"))
    sent = company.send("form.xlsx", form(3, "x"), 27)
    assert company.candidate(sent).version_id == versions[3]


@pytest.mark.parametrize(("size", "is_found"), [(60, True), (120, False)])
def test_a_copy_without_the_sheet_with_the_costs(company, size, is_found):
    """The other quotes show what the template is, if they have a fifth of the values
    of the copy. It does not matter how many others they have."""
    own = [[f"案件{place}"] for place in range(size)]
    costs = [[f"原価{place}"] for place in range(size)]
    file = company.save("1.xlsx", xlsx([*TERMS, *own, *costs]))
    for number in range(2, 5):
        others = [[f"{number}-{place}"] for place in range(200)]
        company.save(f"{number}.xlsx", xlsx([*TERMS, *others]))
    found = company.candidate(company.send("1.xlsx", xlsx([*TERMS, *own])))
    assert (found and found.version_id) == (file if is_found else None)


def test_what_is_kept_of_the_values_of_many_copies(company):
    """No file has most of those that somebody changed."""
    for number in range(4):
        company.save(f"{number}.xlsx", quote(number))
    company.texts.update()
    visible = company.texts._of_document.keys()
    view = texts._View(
        company.store, company.texts._index, company.texts._texts.values(), visible
    )
    view._nearness(office.read_office(quote(1)).pieces)
    view._nearness({f"own {number}" for number in range(100)})
    assert len(view._having) == 30


def test_two_versions_that_are_equally_near(company):
    """The last one from before the send wins, also if the cell got it first."""
    last = company.save("1.xlsx", quote(1, "a"), 5)
    company.save("1.xlsx", quote(1, "b"), 3)
    company.save("2.xlsx", quote(2))
    sent = company.send("1.xlsx", quote(1, "c"), 9)
    assert company.candidate(sent).version_id == last


def test_many_versions_of_one_file_change_nothing_for_the_others(company, monkeypatch):
    """Each Document counts once. Otherwise the template would count much more, and the
    file that lacks a part of it would not be among the nearest ones."""
    monkeypatch.setattr(texts, "_NEAR", 3)
    own = [["案件"], ["数量"], ["納期"]]
    file = company.save("1.xlsx", xlsx([*TERMS[7:], *own]))
    for number in range(2, 5):
        company.save(f"{number}.xlsx", quote(number))
    for on in range(1, 25):
        company.save("5.xlsx", quote(5, f"{on}"), on)
    sent = company.send("1.xlsx", xlsx([*TERMS, *own]), 27)
    assert company.candidate(sent).version_id == file


def test_how_many_texts_are_in_memory(company, monkeypatch):
    """A person can have saved a large file many times."""

    class Pieces(frozenset[str]):
        """A set whose life can be watched."""

    monkeypatch.setattr(texts, "_NEAR", 3)
    for on in (*range(1, 9), *range(12, 20)):
        company.save("q.xlsx", quote(1, f"{on}"), on)
    for number in range(2, 9):
        company.save(f"{number}.xlsx", quote(number))
    changed = [quote(1, *(f"{which} {one}" for one in range(9))) for which in "ab"]
    sent = [company.send("q.xlsx", data, on) for on, data in enumerate(changed, 9)]
    company.texts.update()
    # One of the three nearest files is kept for the next copy, as with the real limits.
    pieces = office.read_office(changed[0]).pieces
    monkeypatch.setattr(texts, "_KEPT", 1.5 * texts._size(pieces))
    read, alive, most = texts._read_text, WeakSet(), []

    def reading(store: Store, id: str) -> Any:
        text = replace(read(store, id), pieces=Pieces(read(store, id).pieces))
        alive.add(text.pieces)
        most.append(len(alive))
        return text

    monkeypatch.setattr(texts, "_read_text", reading)
    # No version is near enough, so this looks at each one.
    assert not company.ask(*sent)
    # The copy, the three nearest files, the version before and this one.
    assert 12 < len(most) <= 2 * (1 + 3 * 3) and max(most) <= 6


def test_the_texts_that_are_kept_for_the_next_copy(company, monkeypatch):
    """Copies from one template are near the same files."""
    for number in range(8):
        company.save(f"{number}.xlsx", quote(number))
    sent = [company.send(f"{one}.xlsx", quote(one, "new")) for one in range(4)]
    company.texts.update()
    read, done = texts._read_text, []

    def reading(store: Store, id: str) -> Any:
        done.append(id)
        return read(store, id)

    monkeypatch.setattr(texts, "_read_text", reading)
    assert len(company.ask(*sent)) == 4
    assert len(done) == len(set(done)) == 8 + 4
    # With room for two texts, the ones that were used last stay.
    size = texts._size(office.read_office(quote(1)).pieces)
    monkeypatch.setattr(texts, "_KEPT", 2.5 * size)
    view = texts._View(company.store, company.texts._index, [], ())
    files = [one.id for one in company.texts._files.values() if not one.is_sent]
    done.clear()
    for number in (0, 1, 0, 2, 0, 1):
        pieces = office.read_office(quote(number)).pieces
        assert view._pieces_of(files[number]) == pieces
    assert done == [files[number] for number in (0, 1, 2, 1)]
    assert view._size == sum(map(texts._size, view._kept.values()))
    assert texts._size(frozenset(["a" * 1000, "b" * 1000])) > 2000


def test_equal_sums_of_weights_are_equal():
    """Each file adds its pieces in another order, and the rounding of a decimal number
    would decide between two files that are equally near."""
    weights = [texts._weight(20, count) for count in range(1, 21)]
    rng = random.Random(1)
    sums = set()
    for _ in range(50):
        total = 0
        for one in rng.sample(weights, 20):
            total += one
        sums.add(total)
    assert len(sums) == 1


def test_the_first_of_two_files_that_are_equally_near(company):
    company.save("other.xlsx", quote(9))
    files = [company.save(f"{one}.xlsx", quote(one)) for one in (3, 8)]
    company.save("another.xlsx", quote(7))
    halves = [[f"案件{one}-{place}"] for one in (8, 3) for place in range(5)]
    sent = company.send("q.xlsx", xlsx([*TERMS, *halves]))
    assert company.candidate(sent).version_id == files[0]


def test_the_limits_that_the_readme_names():
    readme = (Path(__file__).parents[1] / "README.md").read_text("utf-8")
    text = " ".join(readme.split())
    for limit in (
        f"a file can have {texts._FILE_BYTES // 2**20} MB,",
        f"{office.XML_BYTES // 2**20} MB of XML",
        f"{office.ITEMS:,} cells with a value or paragraphs",
        f"{office.CHARACTERS:,} characters in them",
        f"over {texts._COMPARED:,} different values",
        f"over {texts._CHARACTERS:,} characters in them",
        f"the {texts._NEAR} nearest files",
        f"a sample of {texts._SAMPLE} values",
    ):
        assert limit in text
    # What is kept for the next copy is less than the nearest files can take, so it
    # does not add to the most memory. A character can take four bytes.
    assert texts._KEPT < texts._NEAR * texts._CHARACTERS * 4


def test_the_whole_texts_decide_which_document_it_is(company, monkeypatch):
    """The sample only says which ones to compare."""
    sample = texts._sample
    monkeypatch.setattr(
        texts, "_sample", lambda pieces: sample(p for p in pieces if p[0] == "s")
    )
    rows = [[f"s{n}"] for n in range(4)] + [[f"{n}"] for n in range(30)]
    company.save("near by the sample.xlsx", xlsx([*rows[:4], *rows[4:16], ["a"]]))
    file = company.save("near.xlsx", xlsx([*rows[:2], *rows[4:], ["b"]]))
    company.save("other.xlsx", xlsx([*rows[:1], *rows[4:12], ["c"]]))
    assert company.candidate(company.send("q.xlsx", xlsx(rows))).version_id == file


def test_the_nearest_file_is_chosen_before_the_time(company):
    """Then its version from before the send, if there is one."""
    early = company.save("q.xlsx", quote(1), 2)
    late = company.save("copy.xlsx", quote(1, "x", "y"), 20)
    for number in range(2, 6):
        company.save(f"{number}.xlsx", quote(number))
    sent = company.send("q.xlsx", quote(1, "x", "y", "z"))
    one = company.candidate(sent)
    assert (one.version_id, one.was_saved_before) == (late, False)
    first = company.save("copy.xlsx", quote(1, "y"), 3)
    one = company.candidate(sent)
    assert (one.version_id, one.was_saved_before) == (first, True)
    assert early != first


def test_a_number_is_not_given_twice(company):
    """The pieces of two texts would be those of one."""
    files = [company.save(f"{one}.xlsx", quote(one)) for one in range(3)]
    sent = company.send("2.xlsx", quote(2, "x"))
    company.texts.update()
    company.store.destroy([files[0]], actor_id=sent.actor_id, policy=REQUEST)
    company.texts.update()
    for number in (3, 4):
        company.save(f"{number}.xlsx", quote(number))
    company.texts.update()
    assert len({one.number for one in company.texts._texts.values()}) == 5
    assert company.candidate(sent).version_id == files[2]


def test_the_index_in_several_arrays(monkeypatch):
    monkeypatch.setattr(texts, "_RUN", 50)
    rng = random.Random(3)
    index = texts._Index()
    pieces = {text: rng.sample(range(40), 7) for text in range(60)}
    pieces[60] = [0, 2**40 - 1]

    def having(piece: int) -> list[int]:
        return sorted(index.having(piece))

    for text, some in pieces.items():
        index.add(text, some)
        if text % 13 == 0:
            assert text in having(some[0])
    assert len(index._runs) == 7
    for gone in (set(), {0, 7, 60}, set(range(50))):
        index.remove(gone)
        for text in gone:
            pieces.pop(text, None)
        assert len(index) == sum(map(len, pieces.values()))
        for piece in (*range(40), 2**40 - 1):
            assert having(piece) == [n for n, some in pieces.items() if piece in some]


def test_the_nearest_version_stands_for_its_document(company):
    first = company.save("q.xlsx", quote(1), 1)
    company.save("q.xlsx", quote(5, "案件1-9"), 2)
    company.save("other.xlsx", quote(2, "x", "y"))
    company.save("another.xlsx", quote(3))
    sent = company.send("q.xlsx", quote(1, "x", "y"))
    assert company.candidate(sent).version_id == first


@pytest.mark.parametrize(("limit", "size"), [("_COMPARED", 30), ("_CHARACTERS", 220)])
def test_a_version_that_is_too_large_to_be_compared(company, monkeypatch, limit, size):
    monkeypatch.setattr(texts, limit, size)
    first = company.save("q.xlsx", quote(1), 1)
    company.save("q.xlsx", quote(1, "x", *(f"案件1-{n}" for n in range(1, 11))), 2)
    company.save("other.xlsx", quote(2))
    assert company.candidate(company.send("q.xlsx", quote(1, "x"))).version_id == first


# Only the files that a person can read


def test_nothing_tells_of_a_hidden_file(company):
    """Neither a hidden file with this text nor many with its parts change an answer."""
    mine = company.save("mine.xlsx", quote(1, "a", "b"))
    for number in range(2, 5):
        company.save(f"{number}.xlsx", quote(number))
    sends = [
        company.send("q.xlsx", quote(1, "x"), 9),
        company.send("r.xlsx", quote(7, "x"), 10),
        company.send("見積.pdf", b"%PDF", 11),
    ]
    named = company.save("見積.xlsx", quote(8))
    company.texts.update()
    before = company.ask(*sends)
    assert [
        one and one.version_id for one in map(before.get, (s.id for s in sends))
    ] == [
        mine,
        None,
        named,
    ]
    hidden = [
        company.save(f"hr/{one}.xlsx", quote(1, "x", f"{one}"), 2, who=("bob",))
        for one in range(25)
    ]
    company.save("hr/r.xlsx", quote(7), 2, who=("bob",))
    company.save("hr/見積.xlsx", quote(9), 2, who=("bob",))
    company.texts.update()
    assert company.ask(*sends) == before
    # Somebody who can read a file finds it.
    theirs = company.send("q.xlsx", quote(1, "x", "7", "y"), 12, owner="bob")
    assert company.candidate(theirs, "bob").version_id == hidden[7]


@pytest.fixture
def two(new_database, server: str, tmp_path: Path) -> Iterator[list[Office]]:
    """Two cells: one that a test gives hidden files, and one that never has any."""
    offices, opened = [], []
    for number in range(2):
        database = new_database("TEMPLATE prepared")
        directory = tmp_path / str(number)
        directory.mkdir()
        store = Store(
            conninfo(server, database, "app"),
            content=directory / "content",
            keys=directory / "keys",
        )
        reader = Reader(conninfo(server, database, READER))
        opened += [store, reader]
        offices.append(Office(store, reader))
    yield offices
    for one in opened:
        one.close()


def between(*files: str) -> bytes:
    """A text that has the same in common with each of two quotes."""
    own = [f"案件{file}-{place}" for file in files for place in range(5, 9)]
    return quote(9, "a", "b", *own)


@pytest.mark.parametrize("is_sent", [True, False])
def test_a_hidden_file_does_not_decide_between_two_files(two, is_sent):
    """The cell gets a hidden copy of the second one before it gets the two."""
    answers = []
    for is_first, cell in zip((True, False), two, strict=True):
        if is_first and is_sent:
            cell.send("copy.xlsx", quote(2, "b", style=3), 3, owner="bob")
        elif is_first:
            cell.save("hr/copy.xlsx", quote(2, "b", style=3), who=("bob",))
        first = cell.save("a.xlsx", quote(1, "a"))
        cell.save("b.xlsx", quote(2, "b"))
        for number in range(3, 6):
            cell.save(f"{number}.xlsx", quote(number))
        sent = cell.send("s.xlsx", between("1", "2"))
        assert cell.candidate(sent).version_id == first
        answers.append(cell.ask(sent))
    assert answers[0] == answers[1]


@pytest.mark.parametrize("seed", range(12))
def test_the_same_answers_without_the_hidden_files(two, seed, monkeypatch):
    """Whatever the hidden files are, and whenever the cell got them."""
    rng = random.Random(seed)
    if seed % 2:
        monkeypatch.setattr(texts, "_NEAR", 3)
    words = [f"w{number}" for number in range(14)]

    def some_text() -> bytes:
        template = rng.randrange(2)
        own = rng.sample(words, rng.randrange(1, 7))
        style = rng.randrange(3)
        rows = [f"T{template}-{number}" for number in range(6)] + own
        return xlsx([[one] for one in rows] + [[]] * style)

    steps: list[tuple[bool, str, Any]] = []
    for number in range(1, rng.randrange(10, 22)):
        is_hidden = rng.random() < 0.5
        who = "bob" if is_hidden else "alice"
        if rng.random() < 0.25:
            data = b"%PDF" if (is_pdf := rng.random() < 0.3) else some_text()
            name = f"{rng.randrange(6)}.{'pdf' if is_pdf else 'xlsx'}"
            steps.append((is_hidden, "send", ((name, data, number), {"owner": who})))
        else:
            name = f"{'hr' if is_hidden else 'pub'}/{rng.randrange(6)}.xlsx"
            steps.append(
                (is_hidden, "save", ((name, some_text(), number), {"who": (who,)}))
            )
        if rng.random() < 0.3:
            steps.append((is_hidden, "candidates", None))
    steps.append((False, "send", (("x.xlsx", some_text(), 25), {"owner": "alice"})))
    steps.append((False, "send", (("2.pdf", b"%PDF", 26), {"owner": "alice"})))
    answers = []
    for has_hidden, cell in zip((True, False), two, strict=True):
        mine = []
        for is_hidden, step, given in steps:
            if is_hidden and not has_hidden:
                continue
            if step == "candidates":
                cell.texts.update()
                continue
            positional, named = given
            result = getattr(cell, step)(*positional, **named)
            if step == "send" and not is_hidden:
                mine.append(result)
        cell.texts.update()
        answers.append(cell.ask(*mine))
    assert answers[0] == answers[1]


def test_a_program_that_starts_later_gives_the_same_answer(company):
    """The content of the first file is kept later than that of the second one."""
    data = quote(1, "a")
    first = company.save("a.xlsx", data, is_kept=False)
    company.save("b.xlsx", quote(2, "b"))
    for number in range(3, 6):
        company.save(f"{number}.xlsx", quote(number))
    sent = company.send("s.xlsx", between("1", "2"))
    company.texts.update()
    company.store.embed(first, data, actor_id=sent.actor_id)
    assert company.candidate(sent).version_id == first
    company.texts = Texts(company.store)
    assert company.candidate(sent).version_id == first


def test_a_copy_in_a_folder_that_a_person_can_read(company):
    """The first file with a text is hidden, and a later copy of it is not."""
    company.save("hr/q.xlsx", quote(1), who=("bob",))
    copy = company.save("q.xlsx", quote(1, style=1))
    company.save("other.xlsx", quote(2))
    sent = company.send("q.xlsx", quote(1, "x"))
    assert company.candidate(sent).version_id == copy


def test_a_send_that_a_person_cannot_see(company):
    company.save("q.xlsx", quote(1))
    mine, theirs = (
        company.send("q.xlsx", quote(1, "x"), 9, owner=one) for one in ("alice", "bob")
    )
    company.texts.update()
    assert company.ask(mine).keys() == {mine.id}
    with pytest.raises(ValueError, match=f"may see no Event {theirs.id}"):
        company.ask(mine, theirs)


def test_an_event_that_is_not_about_a_sent_copy(company):
    company.save("q.xlsx", quote(1))
    sent = company.send("q.xlsx", quote(1, "x"))
    version = company.save("a.xlsx", quote(2))
    approved = Draft(
        Event,
        ids.uuid7(),
        {"action": "approved", "actor_id": sent.actor_id, "target_id": version},
    )
    [event] = company.store.append([approved])
    assert company.candidate(event) is None


def test_the_reader_of_another_cell(company, monkeypatch):
    monkeypatch.setattr(company.reader, "cell_id", ids.uuid7())
    with pytest.raises(ValueError, match="another cell"):
        company.ask()


# A file with the same name


@pytest.mark.parametrize(
    ("name", "file"),
    [
        ("見積書.pdf", "見積書.xlsx"),
        ("見積書.pdf", "sub/見積書.DOC"),
        # Two forms of one character, and another case.
        ("カ\u3099イド Q1.PDF", "ガイド q1.xls"),
        ("v1.2 a.pdf", "v1.2 a.docx"),
        ("a", "a.xlsx"),
    ],
)
def test_the_file_with_the_name_of_a_pdf(company, name, file):
    company.save("other.xlsx", quote(2))
    version = company.save(file, b"not read", is_kept=False)
    assert company.candidate(company.send(name, b"%PDF")) == Candidate(
        version_id=version, rule="same-name", was_saved_before=True
    )


def test_names_that_are_not_those_of_a_pdf(company):
    for name in (
        "q",
        "q.pdf",
        "q.txt",
        "q.xlsx.txt",
        "q v2.xlsx",
        ".xlsx",
        "q.xlsx.xls",
        "1.xlsx",
    ):
        company.save(name, quote(1))
    for number, name in enumerate(("q.pdf", ".pdf", "", "xlsx", "①.pdf")):
        sent = company.send(name or "?", b"%PDF", 9 + number)
        assert company.candidate(sent) is None


def test_two_files_with_the_name(company):
    first = company.save("a/q.xlsx", quote(1), 1)
    second = company.save("b/q.xlsx", quote(1), 2)
    sent = company.send("q.pdf", b"%PDF", 9)
    assert company.candidate(sent).version_id == first
    # They differ now, and nobody knows which one it was.
    third = company.save("b/q.xlsx", quote(1, "x"), 5)
    assert company.candidate(sent) is None
    # Those that were saved after the send say nothing.
    assert company.candidate(company.send("q.pdf", b"%PDF", 3)).version_id == first
    assert company.candidate(company.send("q.pdf", b"%PDF", 1)).version_id == first
    # What was destroyed is no answer, and it does not make the other one right.
    company.store.destroy([third], actor_id=sent.actor_id, policy=REQUEST)
    assert company.candidate(sent) is None
    assert second != first


def test_the_last_version_with_the_name(company):
    v1, v2, v3 = (company.save("q.xlsx", quote(1, str(on)), on) for on in (4, 6, 12))
    assert [
        one and one.version_id
        for one in (
            company.candidate(company.send("q.pdf", b"%PDF", on))
            for on in (3, 5, 6, 11, 13)
        )
    ] == [None, v1, v2, v2, v3]
    company.store.destroy(
        [v2], actor_id=company.send("a", b"a", 14).actor_id, policy=REQUEST
    )
    assert company.candidate(company.send("q.pdf", b"%PDF", 10)) is None


def test_the_name_of_an_office_file_whose_text_is_not_known(company, monkeypatch):
    file = company.save("q.xlsx", quote(1))
    sends = [
        company.send("q.xlsx", quote(1, "x"), 9, is_kept=False),
        company.send("q.xlsx", quote(1, "x")[:-9], 10),
    ]
    company.texts.update()
    assert {one.rule for one in company.ask(*sends).values()} == {"same-name"}
    # A text with more pieces than this is compared only for equality.
    monkeypatch.setattr(texts, "_COMPARED", 30)
    long = company.save("r.xlsx", xlsx([[f"{one}"] for one in range(31)]))
    company.save("s.xlsx", xlsx([[f"{one}"] for one in range(30)]))
    large = company.send("q.xlsx", xlsx([[f"{one}"] for one in range(1, 32)]), 11)
    one = company.candidate(large)
    assert (one.version_id, one.rule) == (file, "same-name")
    small = company.send("t.xlsx", xlsx([[f"{one}"] for one in range(1, 31)]), 12)
    assert company.candidate(small).common == 29
    equal = company.send("t.xlsx", xlsx([[f"{one}"] for one in range(31)] + [[]]), 13)
    assert equal.target_id in {one.subject_id for one in company.edges()}
    one = company.candidate(equal)
    assert (one.version_id, one.rule) == (long, "equal-text")


def test_a_file_that_was_destroyed_since_the_last_update(company):
    file = company.save("a.xlsx", quote(1))
    company.save("b.xlsx", quote(2))
    sent = company.send("q.xlsx", quote(1, "x"))
    company.texts.update()
    assert company.ask(sent)[sent.id].version_id == file
    company.store.destroy([file], actor_id=sent.actor_id, policy=REQUEST)
    assert company.ask(sent) == {}
    company.store.destroy([sent.target_id], actor_id=sent.actor_id, policy=REQUEST)
    assert company.ask(sent) == {}


def test_the_next_file_if_one_was_destroyed_since_the_last_update(company):
    """Whatever the rule is, it goes on with the files that are left."""
    v1 = company.save("a.xlsx", quote(1), 1)
    v2 = company.save("a.xlsx", quote(1, style=1), 2)
    near = company.save("copy.xlsx", quote(1, "y", "z"), 3)
    company.save("b.xlsx", quote(2))
    sends = [
        company.send("a.xlsx", quote(1, style=2), 9),
        company.send("q.xlsx", quote(1, "x"), 10),
        company.send("b.pdf", b"%PDF", 11),
        company.send("a.xlsx", quote(1, style=3), 1, date=day(1)),
    ]
    company.texts.update()
    first = company.ask(*sends)
    assert [first[one.id].version_id for one in sends[:2]] == [v2, v2]
    by = sends[0].actor_id
    company.store.destroy([v2], actor_id=by, policy=REQUEST)
    found = company.ask(*sends)
    assert [found[one.id].version_id for one in sends[:2]] == [v1, v1]
    company.store.destroy([v1], actor_id=by, policy=REQUEST)
    found = company.ask(*sends)
    assert [found[one.id].version_id for one in sends[:2]] == [near, near]
    assert [found[one.id].rule for one in sends[:3]] == ["near-text"] * 2 + [
        "same-name"
    ]
    # The same answers as those of a program that starts now.
    company.texts.update()
    assert company.ask(*sends) == found
