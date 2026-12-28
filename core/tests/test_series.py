"""Questions about versions that are files of their own, such as `q_v2` and `q_v3`."""

import pickle
import random
from typing import Any

import pytest
import test_triage
from conftest import CELL
from drafts import check_store, relabel
from test_run import Fixed
from test_texts import day, quote
from test_triage import Desk, answer

from mekoria import ids
from mekoria.models import Decision, Edge, Event
from mekoria.sdk import Draft
from mekoria_core import (
    FileQuestion,
    Principal,
    ReasonQuestion,
    Texts,
    full_date,
    questions,
    report,
    triage,
    version_number,
)

desk, two = test_triage.desk, test_triage.two


def send_two(
    desk: Desk, first: str = "s/q_v2.xlsx", second: str = "s/q_v3.xlsx"
) -> tuple[str, str]:
    """Save and send two files, and return the ids of their Versions."""
    ids = desk.save(first, quote(1), 5), desk.save(second, quote(1, "3"), 7)
    desk.send(first.rpartition("/")[2], quote(1), 8)
    desk.send(second.rpartition("/")[2], quote(1, "3"), 9)
    return ids


def send_next(desk: Desk, path: str = "s/q_v4.xlsx", on: int = 10) -> None:
    """Save and send one more file of a series."""
    data = quote(1, f"{path} {on}")
    desk.save(path, data, on)
    desk.send(path.rpartition("/")[2], data, on + 1)


def keep_id(
    desk: Desk,
    path: str,
    data: bytes,
    on: int,
    *,
    version: str | None = None,
    who: tuple[str, ...] = ("alice",),
) -> str:
    """Save a version of one Document, which keeps its id in each folder and with each
    name, and return the id of the Version. Some sources do so. A folder of files does
    not."""
    [folder, _, name] = path.rpartition("/")
    fields = {"location": f"/{folder}", "filename": name, "content": data}
    fields |= {"version": version or str(on), "occurred_at": day(on)}
    return desk._run(Fixed(), True, "one id", who=who, **fields)


class Without(Fixed):
    """The folders without one file. A run finds nothing new in them."""

    def __init__(self, path: str) -> None:
        super().__init__()
        self.path = path

    def lists_of(self, documents: Any) -> Any:
        return {self.path: None}


def remove(desk: Desk, path: str) -> None:
    """Delete a file, or move it away. The cell keeps its versions, and nobody can read
    them any more."""
    desk.store.run(Without(path))


def move(desk: Desk, path: str, to: str, data: bytes, on: int = 5) -> None:
    desk.save(to, data, on, who=("alice",))
    remove(desk, path)


def reasons(desk: Desk, who: str = "alice", **options: Any) -> list[tuple[str, str]]:
    """The names of the two files of each question about a reason."""
    return [
        (one.file.filename or "", one.earlier_file.filename or "")
        for one in desk.ask_all(who, **options)
        if isinstance(one, ReasonQuestion)
    ]


def line(desk: Desk, filename: str, who: str = "alice") -> ReasonQuestion | None:
    """The question about the reason in the report, for a file that was sent."""
    desk.texts.update()
    told = report(desk.texts, desk.reader, desk.principals(who))
    [one] = [one for one in told.sent if one.version.filename == filename]
    return one.reason


def closed(desk: Desk, filename: str, who: str = "alice") -> ReasonQuestion:
    one = line(desk, filename, who)
    assert one and one.is_closed
    return one


def say_no(desk: Desk, who: str = "alice") -> list[Any]:
    [one, *_] = [one for one in desk.ask_all(who) if isinstance(one, ReasonQuestion)]
    return desk.store.append(one.different_files(desk.person(who)))


def say_why(desk: Desk, one: ReasonQuestion, who: str = "alice") -> list[str]:
    """Write a reason, and return the types of its records."""
    records = desk.store.append(one.because("It was cheaper.", desk.person(who)))
    return [record.type for record in records]


# The question


def test_a_question_about_two_files(desk, tmp_path):
    before, after = send_two(desk)
    one = desk.ask_reason()
    assert (one.file.id, one.earlier_file.id) == (after, before)
    assert one.is_other_file and not one.is_closed
    assert [one.earlier.occurred_at, one.event.occurred_at] == [day(8), day(9)]

    # The app can keep the question until the answer comes.
    one = pickle.loads(pickle.dumps(one))
    alice = desk.person("alice")
    decision, edge = desk.store.append(one.because("安くした。", alice))
    assert isinstance(decision, Decision) and isinstance(edge, Edge)
    assert decision.subject_id == one.event.id
    assert decision.statement == "This version was sent for the stated reason."
    assert (edge.relation, edge.subject_id, edge.object_id) == (
        "derived_from",
        after,
        before,
    )
    assert edge.decided_by.to_dict() == {"kind": "person", "person_id": alice}
    assert [one.to_dict() for one in edge.evidence] == [
        {"record_id": one.event.id},
        {"record_id": one.earlier.id},
        {"description": "Their names differ only in the version."},
    ]
    assert edge.occurred_at == day(7)
    assert desk.ask_all() == [] and line(desk, "q_v3.xlsx") is None
    # The same answer again writes nothing, and it takes no other one.
    assert desk.store.append(one.because("安くした。", alice)) == []
    with pytest.raises(ValueError, match="another answer"):
        one.different_files(alice)
    check_store(desk.store, tmp_path)


def test_no_question_without_the_rules(desk):
    desk.texts = Texts(desk.store, names=())
    send_two(desk)
    assert desk.ask_all() == []


@pytest.mark.parametrize(
    ("first", "second", "is_asked"),
    [
        ("s/q.xlsx", "s/q_v2.xlsx", True),
        ("s/q_v2.xlsm", "s/q_v3.xlsm", True),
        ("s/q_v2.docm", "s/q_v3.docm", True),
        ("s/q_v2.xls", "s/q_v3.xlsx", True),
        ("q_v2.xlsx", "q_v3.xlsx", True),
        # One folder is directly in the other.
        ("s/旧/q_v2.xlsx", "s/q_v3.xlsx", True),
        ("s/q_v2.xlsx", "s/新/q_v3.xlsx", True),
        ("旧/q_v2.xlsx", "q_v3.xlsx", True),
        ("s/旧/2025/q_v2.xlsx", "s/q_v3.xlsx", False),
        ("s/a/q_v2.xlsx", "s/b/q_v3.xlsx", False),
        ("s/q_v2.xlsx", "s2/q_v3.xlsx", False),
        ("s/q_v2.xlsx", "s/p_v3.xlsx", False),
        ("s/q_20260301.xlsx", "s/q_20260308.xlsx", False),
        # These are copies, and no name has a mark.
        ("s/旧/q_v2.xlsx", "s/q_v2.xlsx", False),
        ("s/様式1-1.xlsx", "s/様式1.1.xlsx", False),
    ],
)
def test_which_files_are_near(desk, first, second, is_asked):
    send_two(desk, first, second)
    assert len(reasons(desk)) == is_asked


def test_dates_and_the_words_of_a_pack(desk):
    def newest(name):
        at = name.find("最新版")
        return None if at < 0 else (at, at + 3)

    desk.texts = Texts(desk.store, names=(version_number, full_date, newest))
    send_two(desk, "s/q_20260301_v2.xlsx", "s/20260308_q(最新版).xlsx")
    assert len(reasons(desk)) == 1


@pytest.mark.parametrize("rule", [lambda name: (0, 0), lambda name: 1 // 0])
def test_a_rule_with_an_error(desk, rule):
    desk.texts = Texts(desk.store, names=(version_number, rule))
    first = desk.save("s/q_v2.xlsx", quote(1), 5, is_kept=False)
    second = desk.save("s/q_v3.xls", b"old", 6)
    desk.save("s/q_v4.pdf", b"%PDF", 6)
    desk.send("q_v2.xlsx", quote(1), 8)
    reading = desk.texts.update()
    assert reading.unnamed.keys() == {first, second}
    assert all("Error(" in one for one in reading.unnamed.values())
    assert desk.ask_all() == [] and not desk.texts.update().unnamed
    # `update` reads the first file again when the cell gets its content.
    desk.store.embed(first, quote(1), actor_id=desk.person("alice"))
    assert not desk.texts.update().unnamed


def test_two_sources_with_the_same_folders(desk):
    share = {"location": "/s", "occurred_at": day(5), "who": ("alice",)}
    for account, name, data in (("a", "q_v2.xlsx", quote(1)), ("b", "q_v3.xlsx", b"3")):
        fields = share | {"version": "1", "filename": name, "content": data}
        desk._run(Fixed(account), True, name, **fields)
        desk.send(name, data, 8 if account == "a" else 9)
    everything = [
        *desk.principals("alice"),
        Principal(ids.source_id(CELL, "fixed", "b"), "user", "alice"),
    ]
    desk.texts.update()
    told = report(desk.texts, desk.reader, everything)
    assert [one.state for one in told.sent] == ["known", "known"]
    assert questions(desk.texts, desk.reader, everything) == []


def test_a_document_that_got_another_name(desk):
    """The version that was sent says its name."""
    keep_id(desk, "t/p_v1.xlsx", quote(1), 3)
    keep_id(desk, "s/q_v1.xlsx", quote(1, "b"), 4)
    keep_id(desk, "t/p_v3.xlsx", quote(1, "c"), 5)
    desk.send("q_v1.xlsx", quote(1, "b"), 6)
    send_next(desk, "t/p_v2.xlsx", 7)
    send_next(desk, "s/p_v2.xlsx", 8)
    send_next(desk, "t/q_v2.xlsx", 9)
    assert desk.ask_all() == []
    send_next(desk, "s/q_v3.xlsx", 11)
    assert reasons(desk) == [("q_v3.xlsx", "q_v1.xlsx")]
    say_no(desk)
    send_next(desk, "s/q_v4.xlsx", 13)
    assert desk.ask_all() == []


def test_one_document_with_two_names_of_a_series(desk):
    """It is one file, and nobody has to say so."""
    for on, name, data in ((4, "q_v1.xlsx", quote(1)), (5, "q_v2.xlsx", quote(1, "2"))):
        keep_id(desk, f"s/{name}", data, on)
        desk.send(name, data, on + 3)
    one = desk.ask_reason()
    assert not one.is_other_file and one.earlier_file.filename == "q_v1.xlsx"


@pytest.mark.parametrize("is_renamed_later", [True, False])
def test_a_document_with_the_same_bytes_under_two_names(desk, is_renamed_later):
    """The one that was sent has the name of the message. If a file is renamed after
    that, it can keep its time."""
    keep_id(desk, "s/q_v2.xlsx", quote(1), 5, version="a")
    if is_renamed_later:
        desk.send("q_v2.xlsx", quote(1), 8)
    keep_id(desk, "s/p_v2.xlsx", quote(1), 5 if is_renamed_later else 6, version="b")
    if not is_renamed_later:
        desk.send("q_v2.xlsx", quote(1), 8)
    send_next(desk, "s/q_v3.xlsx")
    assert reasons(desk) == [("q_v3.xlsx", "q_v2.xlsx")]


def test_a_document_that_was_renamed_after_the_send(desk):
    """The file came into the folder only after it was sent."""
    desk.send("q_v2.xlsx", quote(1), 5)
    keep_id(desk, "s/q_v2.xlsx", quote(1), 6)
    keep_id(desk, "s/p_v2.xlsx", quote(1), 7)
    send_next(desk, "s/q_v3.xlsx", 8)
    assert reasons(desk) == [("q_v3.xlsx", "q_v2.xlsx")]


def test_a_document_that_got_the_name_after_the_send(desk):
    """A version from before the send counts more than the name."""
    keep_id(desk, "s/p_v2.xlsx", quote(1), 5)
    desk.send("q_v2.xlsx", quote(1), 7)
    keep_id(desk, "s/q_v2.xlsx", quote(1), 9)
    send_next(desk, "s/p_v3.xlsx", 10)
    assert reasons(desk) == [("p_v3.xlsx", "p_v2.xlsx")]


def test_a_document_that_was_moved_at_the_time_of_the_send(desk):
    keep_id(desk, "s/q_v2.xlsx", quote(1), 5)
    keep_id(desk, "t/q_v2.xlsx", quote(1), 7)
    desk.send("q_v2.xlsx", quote(1), 7)
    send_next(desk, "t/q_v3.xlsx", 8)
    assert reasons(desk) == [("q_v3.xlsx", "q_v2.xlsx")]


def test_an_old_file_under_its_old_name(desk):
    """v1 has the name v3 in the folder now, and is sent as v1 after v2."""
    desk.save("s/q_v2.xlsx", quote(1, "2"), 4)
    keep_id(desk, "s/q_v1.xlsx", quote(1), 5)
    keep_id(desk, "s/q_v3.xlsx", quote(1), 6)
    desk.send("q_v2.xlsx", quote(1, "2"), 7)
    desk.send("q_v1.xlsx", quote(1), 8)
    one = desk.ask_reason()
    assert one.file.filename == "q_v1.xlsx" and say_why(desk, one) == ["decision"]


def test_the_last_send_counts(desk):
    for number, on in ((1, 7), (3, 8), (2, 9), (4, 11)):
        send_next(desk, f"s/q_v{number}.xlsx", on)
    assert reasons(desk) == [
        ("q_v4.xlsx", "q_v2.xlsx"),
        ("q_v2.xlsx", "q_v3.xlsx"),
        ("q_v3.xlsx", "q_v1.xlsx"),
    ]


def test_a_file_that_begins_as_a_copy(desk):
    """v3 has a version with the bytes of v2. The name says which file was sent."""
    desk.save("s/q_v2.xlsx", quote(1), 5)
    desk.save("s/q_v3.xlsx", quote(1), 6)
    desk.save("s/q_v3.xlsx", quote(1, "3"), 7)
    desk.send("q_v2.xlsx", quote(1), 8)
    desk.send("q_v3.xlsx", quote(1, "3"), 9)
    one = desk.ask_reason()
    assert one.is_other_file and one.earlier_file.filename == "q_v2.xlsx"
    assert say_why(desk, one) == ["decision", "edge"]


def test_only_the_file_with_the_name_of_what_was_sent_counts(desk):
    """Two other files began as copies of v2."""
    send_next(desk, "t/q_v1.xlsx", 4)
    desk.save("s/q_v2.xlsx", quote(1), 5)
    for copy in ("s/q_v3.xlsx", "t/q_v3.xlsx"):
        desk.save(copy, quote(1), 6)
    desk.send("q_v2.xlsx", quote(1), 8)
    assert reasons(desk) == []
    send_next(desk, "s/q_v4.xlsx")
    assert reasons(desk) == [("q_v4.xlsx", "q_v2.xlsx")]


def test_two_files_with_the_same_bytes(desk):
    """v3 is still a copy of v2. So it is no new version of it, and one of v1."""
    for number, data in ((1, quote(1, "1")), (2, quote(1)), (3, quote(1))):
        desk.save(f"s/q_v{number}.xlsx", data, number)
        desk.send(f"q_v{number}.xlsx", data, 6 + number)
    assert reasons(desk) == [("q_v3.xlsx", "q_v1.xlsx")]


def test_an_older_version_of_the_same_file(desk):
    """If both were sent at the same time, that of the same Document counts."""
    desk.save("s/q_v2.xlsx", quote(1), 5)
    desk.save("s/q_v3.xlsx", quote(1, "a"), 4)
    desk.save("s/q_v3.xlsx", quote(1, "b"), 7)
    desk.send("q_v2.xlsx", quote(1), 8)
    desk.send("q_v3.xlsx", quote(1, "a"), 8)
    desk.send("q_v3.xlsx", quote(1, "b"), 9)
    one = desk.ask_reason()
    assert not one.is_other_file
    with pytest.raises(ValueError, match="one Document"):
        one.different_files(desk.person("alice"))
    assert say_why(desk, one) == ["decision"]


@pytest.mark.parametrize("is_v1_later", [False, True])
def test_two_files_that_were_sent_at_the_same_time(desk, is_v1_later):
    """The one that was saved last counts."""
    desk.save("s/q_v1.xlsx", quote(1, "1"), 5 if is_v1_later else 3)
    desk.save("s/q_v2.xlsx", quote(1), 4)
    for name, data in (("q_v1.xlsx", quote(1, "1")), ("q_v2.xlsx", quote(1))):
        desk.send(name, data, 8)
    send_next(desk, "s/q_v3.xlsx", 9)
    last = "q_v1.xlsx" if is_v1_later else "q_v2.xlsx"
    assert reasons(desk) == [("q_v3.xlsx", last)]


def test_a_copy_in_both_folders(desk):
    desk.save("s/旧/q_v2.xlsx", quote(1), 6)
    send_two(desk)
    assert desk.ask_reason().earlier_file.location == "/s"


def test_a_question_that_was_skipped_after_a_move(desk):
    send_two(desk)
    skip = {desk.ask_reason().key}
    move(desk, "s/q_v2.xlsx", "s/旧/q_v2.xlsx", quote(1))
    assert len(reasons(desk)) == 1 and reasons(desk, skip=skip) == []
    # The next version is another send.
    send_next(desk, "s/q_v3.xlsx")
    assert len(reasons(desk, skip=skip)) == 1


def test_a_workbook_with_macros_beside_the_file_of_a_pdf(desk):
    """`q.xlsm` is no file that the PDF was made from by its name."""
    file = desk.save("s/q.xlsx", quote(1), 5)
    desk.save("s/q.xlsm", quote(1, "tool"), 5)
    desk.send("q.pdf", b"%PDF", 9)
    assert desk.ask_file().file.id == file


# When a yes says that one file was made from the other


def test_an_old_file_that_is_sent_again(desk):
    """It is true that both are versions of one file, and no Edge is false."""
    send_two(desk)
    desk.send("q_v2.xlsx", quote(1), 10)
    again, first = desk.ask_all()
    assert again.file.filename == "q_v2.xlsx" and first.file.filename == "q_v3.xlsx"
    assert say_why(desk, again) == ["decision"]
    assert say_why(desk, first) == ["decision", "edge"]


@pytest.mark.parametrize("days", [(5, 5), (7, 5)])
def test_times_that_do_not_say_the_order(desk, days):
    """All files of a ZIP file can have one time."""
    desk.save("s/q_v2.xlsx", quote(1), days[0])
    desk.save("s/q_v3.xlsx", quote(1, "3"), days[1])
    desk.send("q_v2.xlsx", quote(1), 8)
    desk.send("q_v3.xlsx", quote(1, "3"), 9)
    assert say_why(desk, desk.ask_reason()) == ["decision"]


def test_a_copy_with_the_time_of_its_original(desk):
    desk.save("s/q_v2.xlsx", quote(1), 5)
    desk.save("s/q_v3.xlsx", quote(1), 5)
    desk.save("s/q_v3.xlsx", quote(1, "3"), 7)
    desk.send("q_v2.xlsx", quote(1), 8)
    desk.send("q_v3.xlsx", quote(1, "3"), 9)
    assert say_why(desk, desk.ask_reason()) == ["decision", "edge"]


def test_two_files_whose_bytes_are_still_the_same(desk):
    """Both were changed before they were sent, and not saved."""
    for number, changed in ((2, "a"), (3, "b")):
        file = desk.save(f"s/q_v{number}.xlsx", quote(1), number)
        event = desk.send(f"q_v{number}.xlsx", quote(1, changed), 6 + number)
        desk.write_edge("derived_from", event.target_id, file)
    assert say_why(desk, desk.ask_reason()) == ["decision"]


def test_files_whose_content_the_cell_does_not_keep(desk):
    for number in (2, 3):
        data = b"%d" % number
        desk.save(f"s/q_v{number}.xlsm", data, number, is_kept=False)
        desk.send(f"q_v{number}.xlsm", data, 6 + number, is_kept=False)
    assert say_why(desk, desk.ask_reason()) == ["decision", "edge"]


@pytest.mark.parametrize("old", ["s/q_v2.xlsx", "s/旧/q_v2.xlsx", "s/q.xlsx"])
def test_an_old_file_that_was_saved_again_before_the_first_run(desk, old):
    """The cell never saw its older state, so only the names say that it is older."""
    desk.save("s/q_v3.xlsx", quote(1, "3"), 3)
    desk.save(old, quote(1), 7)
    desk.send("q_v3.xlsx", quote(1, "3"), 8)
    desk.send(old.rpartition("/")[2], quote(1), 9)
    assert say_why(desk, desk.ask_reason()) == ["decision"]


# Different files


def test_different_files(desk, tmp_path):
    before, after = send_two(desk)
    one = desk.ask_reason()
    edge, event = desk.store.append(one.different_files(desk.person("alice")))
    assert isinstance(edge, Edge) and isinstance(event, Event)
    assert (edge.relation, edge.subject_id, edge.object_id) == (
        "derived_from",
        after,
        before,
    )
    assert edge.decided_by.to_dict() == {
        "kind": "rule",
        "rule": "version-name",
        "rule_version": "1",
    }
    assert (event.action, event.target_id) == ("relabeled", edge.id)
    assert event.actor_id == desk.person("alice")
    assert desk.ask_all() == []
    # It closes the series in this folder, and no other series and no other folder.
    send_next(desk)
    assert desk.ask_all() == []
    send_next(desk, "s/p_v1.xlsx", 10)
    send_next(desk, "s/p_v2.xlsx", 11)
    send_next(desk, "t/q_v1.xlsx", 12)
    send_next(desk, "t/q_v2.xlsx", 13)
    assert reasons(desk) == [("q_v2.xlsx", "q_v1.xlsx"), ("p_v2.xlsx", "p_v1.xlsx")]
    check_store(desk.store, tmp_path)


def test_it_closes_the_folders_beside_it_too(desk):
    send_two(desk)
    say_no(desk)
    send_next(desk, "s/新/q_v4.xlsx")
    assert desk.ask_all() == []


def test_different_files_in_two_folders(desk):
    """Only the link between the two is closed."""
    desk.save("q/A/m_v2.xlsx", quote(1), 5)
    desk.save("q/m_v1.xlsx", quote(2), 5)
    desk.send("m_v2.xlsx", quote(1), 7)
    desk.send("m_v1.xlsx", quote(2), 8)
    say_no(desk)
    assert desk.ask_all() == []
    send_next(desk, "q/A/m_v3.xlsx")
    assert reasons(desk) == [("m_v3.xlsx", "m_v2.xlsx")]


def test_one_send_and_the_folders_of_many_customers(desk):
    """After "different files", v2 brings no question about the other customers, also if
    it is sent to one more."""
    for number, folder in enumerate("ABC"):
        send_next(desk, f"q/{folder}/m_v1.xlsx", 1 + number)
    send_next(desk, "q/m_v2.xlsx", 5)
    assert len(reasons(desk)) == 1
    say_no(desk)
    assert desk.ask_all() == []
    desk.send("m_v2.xlsx", quote(1, "q/m_v2.xlsx 5"), 7)
    assert desk.ask_all() == []
    # The link to one folder is closed, and those to the others are not.
    assert closed(desk, "m_v2.xlsx").earlier_file.location == "/q/C"
    send_next(desk, "q/B/m_v3.xlsx", 8)
    assert reasons(desk) == [("m_v3.xlsx", "m_v2.xlsx")]
    # The first answer was wrong, and somebody corrects it.
    assert say_why(desk, closed(desk, "m_v2.xlsx")) == ["decision", "edge"]
    send_next(desk, "q/C/m_v4.xlsx", 10)
    assert reasons(desk)[0] == ("m_v4.xlsx", "m_v2.xlsx")


def about_v2(desk: Desk, who: str = "alice") -> list[tuple[str | None, str | None]]:
    """The folders of the two files of each question about m_v2."""
    return [
        (one.file.location, one.earlier_file.location)
        for one in desk.ask_all(who)
        if isinstance(one, ReasonQuestion) and one.file.filename == "m_v2.xlsx"
    ]


@pytest.mark.parametrize("own", ["q", "q/A"])
def test_the_earlier_version_in_the_folder_of_the_file(desk, own):
    """The file of a customer was sent last, and hides the v1 beside v2."""
    other = "q/B" if own == "q" else "q"
    send_next(desk, f"{own}/m_v1.xlsx", 2)
    for number, folder in enumerate(["q/C", "q/D", other]):
        send_next(desk, f"{folder}/m_v1.xlsx", 3 + number)
    send_next(desk, f"{own}/m_v2.xlsx", 7)
    assert about_v2(desk) == [(f"/{own}", f"/{other}")]
    say_no(desk)
    assert about_v2(desk) == [(f"/{own}", f"/{own}")]
    say_no(desk)
    assert about_v2(desk) == []
    # The second answer closed the whole folder, so it is the one to correct.
    one = closed(desk, "m_v2.xlsx")
    assert one.earlier_file.location == f"/{own}"
    assert say_why(desk, one) == ["decision", "edge"]
    send_next(desk, f"{own}/m_v3.xlsx", 10)
    assert reasons(desk)[0] == ("m_v3.xlsx", "m_v2.xlsx")


@pytest.mark.parametrize("sent_as", ["m_v2.xlsx", "見積書.xlsx"])
def test_a_file_that_is_saved_and_sent_again_without_a_change(desk, sent_as):
    """Excel writes other bytes each time, and the text is the same. The name of the
    second copy counts for nothing."""
    for number, folder in enumerate("ABC"):
        send_next(desk, f"q/{folder}/m_v1.xlsx", 1 + number)
    for on, name in ((6, "m_v2.xlsx"), (8, sent_as)):
        data = quote(1, "2", style=on - 6)
        desk.save("q/m_v2.xlsx", data, on)
        desk.send(name, data, on + 1)
        assert len(about_v2(desk)) == (on == 6)
        if on == 6:
            say_no(desk)


def test_two_series_with_the_same_text(desk):
    """An answer about the one says nothing of the other."""
    for name in "mp":
        for number, folder in enumerate("AB"):
            data = quote(1, f"{name}{folder}")
            desk.save(f"q/{folder}/{name}_v1.xlsx", data, 1 + number)
            desk.send(f"{name}_v1.xlsx", data, 3 + number)
        desk.save(f"q/{name}_v2.xlsx", quote(1, "2"), 6)
    desk.send("m_v2.xlsx", quote(1, "2"), 7)
    assert reasons(desk) == [("m_v2.xlsx", "m_v1.xlsx")]
    say_no(desk)
    assert reasons(desk) == []
    desk.send("p_v2.xlsx", quote(1, "2"), 9)
    assert reasons(desk) == [("p_v2.xlsx", "p_v1.xlsx")]


def test_copies_for_several_customers(desk, monkeypatch):
    """Each fits equally well. The one that was saved last counts, in each process."""
    send_next(desk, "q/m_v1.xlsx", 2)
    for number, folder in enumerate("CADB"):
        desk.save(f"q/{folder}/m_v2.xlsx", quote(1, "2"), 4 + number)
    desk.send("m_v2.xlsx", quote(1, "2"), 9)
    pairs: list[triage._Pair] = []
    order = triage._Pair.order

    def noted(pair: triage._Pair) -> tuple[Any, ...]:
        pairs.append(pair)
        return order(pair)

    monkeypatch.setattr(triage._Pair, "order", noted)
    assert about_v2(desk) == [("/q/B", "/q")]
    # The order of a set changes with the process, so no two can be equal.
    assert len({order(pair) for pair in pairs}) == len(pairs) == 4


def test_the_last_send_was_no_send(desk):
    """Somebody withdraws it after the answer. The send before it is of this version
    too."""
    for number, folder in enumerate("AB"):
        send_next(desk, f"q/{folder}/m_v1.xlsx", 1 + number)
    send_next(desk, "q/m_v2.xlsx", 6)
    again = desk.send("m_v2.xlsx", quote(1, "q/m_v2.xlsx 6"), 8)
    say_no(desk)
    desk.withdraw(again)
    assert line(desk, "m_v2.xlsx") and about_v2(desk) == []


def test_a_version_that_is_moved_and_the_folders_of_customers(desk):
    """The file is another Document then, and the send is still the same."""
    for number, folder in enumerate("AB"):
        send_next(desk, f"q/{folder}/m_v1.xlsx", 1 + number)
    send_next(desk, "q/m_v2.xlsx", 6)
    say_no(desk)
    move(desk, "q/A/m_v1.xlsx", "q/old/A/m_v1.xlsx", quote(1, "q/A/m_v1.xlsx 1"), 1)
    move(desk, "q/B/m_v1.xlsx", "q/old/B/m_v1.xlsx", quote(1, "q/B/m_v1.xlsx 2"), 2)
    move(desk, "q/m_v2.xlsx", "q/old/m_v2.xlsx", quote(1, "q/m_v2.xlsx 6"), 6)
    assert about_v2(desk) == []


def test_two_people_and_the_folders_of_customers(desk):
    """Both had the question open, and gave the same answer. The Edge names only her
    sends, and the version for both."""
    both = ("alice", "bob")
    for path, on in (("q/A/m_v1.xlsx", 2), ("q/B/m_v1.xlsx", 3), ("q/m_v2.xlsx", 6)):
        desk.save(path, quote(1, path), on, who=both)
        for more, who in enumerate(both):
            desk.send(path.rpartition("/")[2], quote(1, path), on + more, owner=who)
    [hers], [his] = desk.ask_all(), desk.ask_all("bob")
    assert isinstance(hers, ReasonQuestion) and isinstance(his, ReasonQuestion)
    desk.store.append(hers.different_files(desk.person("alice")))
    desk.store.append(his.different_files(desk.person("bob")))
    assert about_v2(desk) == about_v2(desk, "bob") == []


def test_the_send_stays_closed_if_another_answer_opens_the_folder(desk):
    """v4 is no version of v3, and v3 is one of v2. So v4 is none of v2 either."""
    send_two(desk)
    send_next(desk)
    newer, older = desk.ask_all()
    desk.store.append(newer.different_files(desk.person("alice")))
    assert say_why(desk, older) == ["decision", "edge"]
    assert desk.ask_all() == []
    send_next(desk, "s/q_v5.xlsx", 12)
    assert reasons(desk) == [("q_v5.xlsx", "q_v4.xlsx")]


def test_two_different_files_in_the_other_order(desk):
    """v3 and v2 are different files, also if v2 is sent after v3. Another answer opens
    the folder, so v2 can still be a version of v4."""
    send_two(desk)
    say_no(desk)
    send_next(desk)
    assert say_why(desk, closed(desk, "q_v4.xlsx")) == ["decision", "edge"]
    desk.send("q_v3.xlsx", quote(1, "3"), 12)
    desk.send("q_v2.xlsx", quote(1), 13)
    assert reasons(desk) == [("q_v2.xlsx", "q_v4.xlsx")]


def test_an_older_version_of_the_file_after_different_files(desk):
    """It is the same file, so the answer about another one says nothing of it."""
    desk.save("s/q_v3.xlsx", quote(1, "a"), 4)
    desk.send("q_v3.xlsx", quote(1, "a"), 6)
    send_two(desk)
    assert reasons(desk) == [("q_v3.xlsx", "q_v2.xlsx"), ("q_v2.xlsx", "q_v3.xlsx")]
    say_no(desk)
    one = desk.ask_reason()
    assert not one.is_other_file and one.earlier.occurred_at == day(6)
    assert say_why(desk, one) == ["decision"]


def test_a_correction_whose_reason_was_taken_back(desk):
    """The Edge still says that both are versions of one file. So the send can bring a
    question again."""
    send_two(desk)
    say_no(desk)
    one = closed(desk, "q_v3.xlsx")
    decision, _ = desk.store.append(one.because("So.", desk.person("alice")))
    desk.withdraw(decision)
    assert reasons(desk) == [("q_v3.xlsx", "q_v2.xlsx")]


def test_the_same_names_in_another_folder(desk):
    send_two(desk)
    say_no(desk)
    for number, on in ((2, 10), (3, 12)):
        send_next(desk, f"t/q_v{number}.xlsx", on)
    assert reasons(desk) == [("q_v3.xlsx", "q_v2.xlsx")]


def test_an_answer_about_copies_in_another_folder(desk):
    for folder, who in (("hr", "bob"), ("s", "alice")):
        desk.save(f"{folder}/q_v2.xlsx", quote(1), 5, who=(who,))
        desk.save(f"{folder}/q_v3.xlsx", quote(1, "3"), 6, who=(who,))
        desk.send("q_v2.xlsx", quote(1), 8, owner=who)
        desk.send("q_v3.xlsx", quote(1, "3"), 9, owner=who)
    say_no(desk, "bob")
    assert reasons(desk, "bob") == [] and len(reasons(desk)) == 1


@pytest.mark.parametrize("sent_as", ["the same bytes", "saved again", "pdf"])
@pytest.mark.parametrize("is_moved", [True, False])
def test_the_answer_stays_if_a_file_is_moved_or_deleted(desk, sent_as, is_moved):
    """What was sent can have other bytes than the files."""
    desk.save("s/q_v2.xlsx", quote(1), 5)
    desk.save("s/q_v3.xlsx", quote(1, "3"), 6)
    if sent_as == "pdf":
        desk.send("q_v2.pdf", b"%PDF 2", 8)
        desk.send("q_v3.pdf", b"%PDF 3", 9)
        for one in desk.ask_all():
            desk.store.append(one.yes(desk.person("alice")))
    else:
        style = int(sent_as == "saved again")
        desk.send("q_v2.xlsx", quote(1, style=style), 8)
        desk.send("q_v3.xlsx", quote(1, "3", style=style), 9)
    say_no(desk)
    if is_moved:
        desk.save("s/旧/q_v2.xlsx", quote(1), 5)
    remove(desk, "s/q_v2.xlsx")
    send_next(desk)
    assert reasons(desk) == []


def test_both_files_are_moved(desk):
    """The question about this send does not come again. As decision 0011 says, a later
    send from the new folder can bring one."""
    send_two(desk)
    say_no(desk)
    move(desk, "s/q_v2.xlsx", "s/旧/q_v2.xlsx", quote(1))
    move(desk, "s/q_v3.xlsx", "s/旧/q_v3.xlsx", quote(1, "3"), 7)
    assert reasons(desk) == []
    send_next(desk, "s/q_v4.xlsx")
    assert reasons(desk) == []
    desk.send("q_v2.xlsx", quote(1), 12)
    assert reasons(desk) == [("q_v2.xlsx", "q_v3.xlsx")]


def test_only_answers_about_a_series_count(desk):
    """Another program can write such Edges about other files."""
    send_two(desk)
    say_no(desk)
    old = desk.save("s/q_v4.xlsx", quote(1, "a"), 6)
    new = desk.save("s/q_v4.xlsx", quote(1, "b"), 7)
    other = desk.save("s/p_v1.xlsx", quote(2), 5)
    desk.send("p_v1.xlsx", quote(2), 6)
    desk.write_edge("derived_from", new, old)
    desk.write_edge("derived_from", new, other)
    near = desk.save("s/q_v5.xlsx", quote(1), 8)
    desk.write_edge("near_duplicate_of", new, near, similarity=0.9)
    send_next(desk)
    assert desk.ask_all() == []


def test_what_another_rule_says_counts_for_nothing(desk):
    before, after = send_two(desk)
    rule = {"kind": "rule", "rule": "other", "rule_version": "1"}
    edge = desk.write_edge("derived_from", after, before, decided_by=rule)
    assert len(reasons(desk)) == 1
    desk.withdraw(edge)
    assert len(reasons(desk)) == 1


# How to correct an answer


def test_correct_it(desk, tmp_path):
    before, after = send_two(desk)
    say_no(desk)
    one = closed(desk, "q_v3.xlsx")
    assert (one.file.id, one.earlier_file.id) == (after, before)
    assert say_why(desk, one) == ["decision", "edge"]
    assert line(desk, "q_v3.xlsx") is None
    send_next(desk)
    assert reasons(desk) == [("q_v4.xlsx", "q_v3.xlsx")]
    # The later answer counts.
    say_no(desk)
    assert desk.ask_all() == []
    check_store(desk.store, tmp_path)


@pytest.mark.parametrize("is_moved", [True, False])
def test_correct_it_after_a_move_or_with_equal_times(desk, is_moved):
    """The person said that one was made from the other, whatever the times say."""
    desk.save("s/q_v2.xlsx", quote(1), 5)
    desk.save("s/q_v3.xlsx", quote(1, "3"), 5)
    desk.send("q_v2.xlsx", quote(1), 8)
    desk.send("q_v3.xlsx", quote(1, "3"), 9)
    say_no(desk)
    if is_moved:
        move(desk, "s/q_v2.xlsx", "s/旧/q_v2.xlsx", quote(1))
    assert say_why(desk, closed(desk, "q_v3.xlsx")) == ["decision", "edge"]
    send_next(desk)
    assert reasons(desk) == [("q_v4.xlsx", "q_v3.xlsx")]


def test_two_files_that_stay_different(desk):
    """v3 was not made from v2, and v4 was made from v3. Both answers are true."""
    send_two(desk)
    say_no(desk)
    send_next(desk)
    assert say_why(desk, closed(desk, "q_v4.xlsx")) == ["decision", "edge"]
    assert desk.ask_all() == [] and closed(desk, "q_v3.xlsx")
    # Nobody said anything about v2 and v4.
    desk.send("q_v2.xlsx", quote(1), 12)
    assert reasons(desk) == [("q_v2.xlsx", "q_v4.xlsx")]


def test_a_correction_between_two_folders(desk):
    """It opens both folders and the link, and not a third folder."""
    for name, on in (("s/b/q_v1.xlsx", 7), ("s/b/q_v2.xlsx", 8)):
        send_next(desk, name, on)
    say_no(desk)
    send_next(desk, "s/a/q_v3.xlsx", 9)
    send_next(desk, "s/q_v5.xlsx", 10)
    say_no(desk)
    assert desk.ask_all() == []
    assert say_why(desk, closed(desk, "q_v5.xlsx")) == ["decision", "edge"]
    send_next(desk, "s/b/q_v4.xlsx", 12)
    assert desk.ask_all() == []
    send_next(desk, "s/a/q_v6.xlsx", 14)
    assert reasons(desk) == [("q_v6.xlsx", "q_v5.xlsx")]


def test_two_closed_lines_about_the_same_files(desk):
    """The app gets the report again after each answer, and no Edge is false."""
    send_two(desk)
    desk.save("s/q_v1.xlsx", quote(1, "1"), 4)
    desk.send("q_v1.xlsx", quote(1, "1"), 7)
    desk.send("q_v2.xlsx", quote(1), 10)
    say_no(desk)
    assert say_why(desk, closed(desk, "q_v3.xlsx")) == ["decision", "edge"]
    desk.texts.update()
    told = report(desk.texts, desk.reader, desk.principals("alice"))
    [again] = [one.reason for one in told.sent if one.event.occurred_at == day(10)]
    assert again and not again.is_closed
    assert say_why(desk, again) == ["decision"]


def test_the_same_answer_after_a_correction(desk):
    """The Edge is there already, so the second time only the Event is new."""
    send_two(desk)
    say_no(desk)
    one = closed(desk, "q_v3.xlsx")
    decision, _ = desk.store.append(one.because("So.", desk.person("alice")))
    desk.withdraw(decision)
    [event] = say_no(desk)
    assert event.type == "event" and desk.ask_all() == []
    assert closed(desk, "q_v3.xlsx")


def change_label(desk: Desk, edge: Edge, **changes: Any) -> None:
    actor, target = Draft(Event, desk.person("alice"), {}), Draft(Edge, edge.id, {})
    desk.store.append([relabel(actor, target, **changes)])


def test_another_label_is_no_new_answer(desk):
    send_two(desk)
    edge, _ = say_no(desk)
    say_why(desk, closed(desk, "q_v3.xlsx"))
    send_next(desk)
    change_label(desk, edge, set={"confidentiality": "internal"})
    assert reasons(desk) == [("q_v4.xlsx", "q_v3.xlsx")]


def test_an_answer_without_its_label(desk):
    """The README says not to do this. Nobody has said anything then."""
    send_two(desk)
    edge, _ = say_no(desk)
    change_label(desk, edge, unset=["withdrawn"])
    assert len(reasons(desk)) == 1


def test_take_a_yes_back(desk):
    """It is two records. The Decision ends the question also without the Edge."""
    send_two(desk)
    one = desk.ask_reason()
    decision, edge = desk.store.append(one.because("So.", desk.person("alice")))
    desk.withdraw(edge)
    assert desk.ask_all() == []
    desk.withdraw(decision)
    assert len(reasons(desk)) == 1


def test_a_correction_that_was_taken_back(desk):
    send_two(desk)
    say_no(desk)
    one = closed(desk, "q_v3.xlsx")
    _, edge = desk.store.append(one.because("So.", desk.person("alice")))
    desk.withdraw(edge)
    send_next(desk)
    assert desk.ask_all() == [] and closed(desk, "q_v4.xlsx")


# What the person may not read


def two_hidden_files(desk: Desk, readers: tuple[str, ...]) -> tuple[str, str]:
    """Bob cannot open v2 and v3. Alice sent them, and he sent v4 and v5."""
    before = desk.save("s/q_v2.xlsx", quote(1), 1)
    after = desk.save("s/q_v3.xlsx", quote(1, "3"), 2)
    desk.send("q_v2.xlsx", quote(1), 7, who=readers)
    desk.send("q_v3.xlsx", quote(1, "3"), 8, who=readers)
    for number, on in ((4, 9), (5, 10)):
        data = quote(1, f"{number}")
        desk.save(f"s/q_v{number}.xlsx", data, on, who=("bob",))
        desk.send(f"q_v{number}.xlsx", data, on + 1, owner="bob")
    return before, after


def test_an_answer_about_hidden_files(desk):
    first, second = two_hidden_files(desk, ("alice",))
    # He has their bytes in messages of his own.
    desk.send("q_v2.xlsx", quote(1), 3, owner="bob")
    desk.send("q_v3.xlsx", quote(1, "3"), 4, owner="bob")
    before = reasons(desk, "bob")
    assert before == [("q_v5.xlsx", "q_v4.xlsx")]
    say_no(desk)
    assert reasons(desk, "bob") == before
    # Another program can write one whose evidence names no record.
    rule = {"kind": "rule", "rule": "version-name", "rule_version": "1"}
    desk.withdraw(desk.write_edge("derived_from", first, second, decided_by=rule))
    assert reasons(desk, "bob") == before
    one = line(desk, "q_v5.xlsx", "bob")
    assert one and not one.is_closed


def test_an_answer_about_two_messages_that_both_can_read(desk):
    """Decision 0011 names this: he can notice that somebody has answered."""
    two_hidden_files(desk, ("alice", "bob"))
    before = reasons(desk, "bob")
    assert before == [("q_v5.xlsx", "q_v4.xlsx")]
    say_no(desk)
    assert reasons(desk, "bob") == []
    assert closed(desk, "q_v5.xlsx", "bob").earlier_file.filename == "q_v4.xlsx"
    say_why(desk, closed(desk, "q_v3.xlsx"))
    assert reasons(desk, "bob") == before


def test_an_answer_about_one_message_that_both_can_read(desk):
    """Bob can read the message with v2, and neither the one with v3 nor the files."""
    desk.save("s/q_v2.xlsx", quote(1), 1)
    desk.save("s/q_v3.xlsx", quote(1, "3"), 2)
    desk.send("q_v2.xlsx", quote(1), 7, who=("alice", "bob"))
    desk.send("q_v3.xlsx", quote(1, "3"), 8)
    for number, on in ((4, 9), (5, 10)):
        data = quote(1, f"{number}")
        desk.save(f"s/q_v{number}.xlsx", data, on, who=("bob",))
        desk.send(f"q_v{number}.xlsx", data, on + 1, owner="bob")
    say_no(desk)
    assert reasons(desk, "bob") == [("q_v5.xlsx", "q_v4.xlsx")]


def test_evidence_that_names_one_message_twice(desk):
    """Bob can read this message and no file. Only another program writes such an
    Edge."""
    before = desk.save("s/q_v2.xlsx", quote(1), 1)
    after = desk.save("s/q_v3.xlsx", quote(1, "3"), 2)
    sent = desk.send("q_v3.xlsx", quote(1, "3"), 8, who=("alice", "bob"))
    for number, on in ((4, 9), (5, 10)):
        data = quote(1, f"{number}")
        desk.save(f"s/q_v{number}.xlsx", data, on, who=("bob",))
        desk.send(f"q_v{number}.xlsx", data, on + 1, owner="bob")
    rule = {"kind": "rule", "rule": "version-name", "rule_version": "1"}
    evidence = [{"record_id": sent.id}, {"record_id": sent.id, "description": "x"}]
    fields = {"decided_by": rule, "evidence": evidence}
    desk.withdraw(desk.write_edge("derived_from", after, before, **fields))
    assert reasons(desk, "bob") == [("q_v5.xlsx", "q_v4.xlsx")]


def test_an_answer_about_two_files_that_both_can_read(desk):
    """Decision 0011 names this: bob can tell that somebody sent both, although he can
    read neither message."""
    for number in (2, 3):
        data = quote(1, f"{number}")
        desk.save(f"s/q_v{number}.xlsx", data, number, who=("alice", "bob"))
        desk.send(f"q_v{number}.xlsx", data, number + 3)
    for number in (4, 5):
        data = quote(1, f"{number}")
        desk.save(f"s/q_v{number}.xlsx", data, number + 4, who=("bob",))
        desk.send(f"q_v{number}.xlsx", data, number + 5, owner="bob")
    assert reasons(desk, "bob") == [("q_v5.xlsx", "q_v4.xlsx")]
    say_no(desk)
    assert reasons(desk, "bob") == [] and closed(desk, "q_v5.xlsx", "bob")


@pytest.mark.parametrize("has_answered", [True, False])
def test_two_people_who_sent_the_same_files(desk, has_answered):
    """After a move, the second one is asked once more. If he has given the same answer,
    the Edge names only her sends."""
    both = ("alice", "bob")
    desk.save("s/q_v2.xlsx", quote(1), 1, who=both)
    desk.save("s/q_v3.xlsx", quote(1, "3"), 2, who=both)
    for on, who in ((7, "alice"), (8, "bob")):
        desk.send("q_v2.xlsx", quote(1), on, owner=who)
        desk.send("q_v3.xlsx", quote(1, "3"), on + 2, owner=who)
    his = desk.ask_reason("bob")
    say_no(desk)
    if has_answered:
        [event] = desk.store.append(his.different_files(desk.person("bob")))
        assert event.type == "event"
    assert desk.ask_all() == desk.ask_all("bob") == []
    desk.save("s/旧/q_v2.xlsx", quote(1), 1, who=both)
    remove(desk, "s/q_v2.xlsx")
    assert desk.ask_all() == [] and len(reasons(desk, "bob")) == 1
    say_no(desk, "bob")
    assert desk.ask_all("bob") == []


def test_a_hidden_file_of_the_series(desk):
    desk.save("s/q_v2.xlsx", quote(1), 5, who=("bob",))
    desk.save("s/q_v3.xlsx", quote(1, "3"), 7)
    desk.send("q_v2.xlsx", quote(1), 8, who=("alice", "bob"))
    desk.send("q_v3.xlsx", quote(1, "3"), 9)
    assert reasons(desk) == []


@pytest.mark.parametrize("seed", [1, 3, 8, 14, 27, 31])
def test_the_same_questions_without_what_is_hidden(two, seed):
    """As the test with this name in `test_triage`, for files with version numbers.
    They are moved, a hidden file can have the bytes of one that alice has, and bob's
    answers about files that both can read are in both cells."""
    chance = random.Random(seed)
    contents = [
        quote(number, *changed) for number in (1, 2) for changed in ((), "x", "y", "z")
    ]
    names = ["q_v1.xlsx", "q_v2.xlsx", "q_v3.xlsx"]
    folders = ["s/", "s/", "s/old/"]
    readers = [("alice", "bob")] * 3 + [("bob",)]
    if seed % 2 == 0:
        names += ["q.xlsx", "q_v3.xls", "r_v2.xlsx"]
        folders += ["s/new/", ""]
        readers = [("alice",), ("alice", "bob"), ("bob",)]
    two[0].today("2026-03-27T00:00:00Z")
    for cell in two:
        # Both cells know bob.
        cell.send("hello.txt", b"hello", 1, owner="bob", is_kept=False)
    saved = []
    for on in range(1, 27):
        kind, who = chance.random(), chance.choice(readers)
        name, folder = chance.choice(names), chance.choice(folders)
        data = chance.choice(contents)
        cells = two if "alice" in who else two[:1]
        if kind < 0.5:
            owner = "bob" if who == ("bob",) or (len(who) == 2 and on % 2) else "alice"
            for cell in two if owner == "alice" else two[:1]:
                cell.send(name, data, on, owner=owner)
        elif kind < 0.6 and saved:
            path, old, who = saved[on % len(saved)]
            for cell in two if "alice" in who else two[:1]:
                remove(cell, path)
                cell.save(f"s/old/{path.rpartition('/')[2]}", old, on, who=who)
        else:
            # A path has one list of readers here.
            path = folder + (name.upper() if who == ("bob",) else name)
            for cell in cells:
                cell.save(path, data, on, who=who)
            saved.append((path, data, who))

    def seen(cell: Desk) -> Any:
        cell.texts.update()
        principals = cell.principals("alice")
        told = report(cell.texts, cell.reader, principals)

        def shown(one: Any) -> Any:
            if one is None:
                return None
            what = (one.kind, one.key, one.event.id, one.version.id, one.file.id)
            if isinstance(one, FileQuestion):
                return (*what, one.candidate)
            earlier = one.earlier.id, one.earlier_file.id
            return (*what, *earlier, one.is_closed, one._is_derived)

        return (
            list(map(shown, questions(cell.texts, cell.reader, principals))),
            [
                (one.event.id, one.state, one.why, shown(one.reason))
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

    for turn in range(16):
        for one in questions(two[0].texts, two[0].reader, two[0].principals("bob")):
            copy_answer(two, answer_as_bob(two[0], one, chance.random()))
        first, second = map(seen, two)
        assert first == second, turn
        if not first[0]:
            break
        luck = chance.random()
        for cell in two:
            [one, *_] = questions(cell.texts, cell.reader, cell.principals("alice"))
            if isinstance(one, ReasonQuestion) and one.is_other_file and luck < 0.3:
                cell.store.append(one.different_files(cell.person("alice")))
            else:
                answer(cell, one, "alice", luck)
    else:
        pytest.fail("the questions have no end")


def answer_as_bob(
    cell: Desk, one: FileQuestion | ReasonQuestion, luck: float
) -> list[Draft]:
    bob = cell.person("bob")
    if isinstance(one, FileQuestion):
        drafts = one.yes(bob) if luck < 0.6 else one.no(bob)
    elif one.is_other_file and luck < 0.6:
        drafts = one.different_files(bob)
    else:
        drafts = one.because("So.", bob)
    cell.store.append(drafts)
    return drafts


def copy_answer(two: list[Desk], drafts: list[Draft]) -> None:
    """Write an answer of bob in the second cell too, if both ends of its Edge are
    there. The Decision and the evidence are about messages that alice cannot read."""
    known = {record.id for record in two[1].store.records()}
    edges = [one for one in drafts if one.model is Edge]
    if edges and all(
        {one.fields["subject_id"], one.fields["object_id"]} <= known for one in edges
    ):
        evidence = {"evidence": [{"description": "Bob knows."}]}
        two[1].store.append(
            Draft(Edge, one.id, one.fields | evidence) if one.model is Edge else one
            for one in drafts
            if one.model is not Decision
        )
