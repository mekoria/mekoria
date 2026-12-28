"""The timeline of a file. Alice sends from a mailbox of her own. Bob can open the
folders of both, and not her mailbox."""

import os
import random
import shutil
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import test_triage
from conftest import APP, CELL, READER, conninfo
from test_access import decision, event
from test_reasons import BOTH, send_versions, share
from test_run import Fixed, found
from test_series import copy_answer, keep_id, remove, say_no
from test_texts import REQUEST, day, quote
from test_triage import Desk

from mekoria import ids
from mekoria.models import AccessEntry, Version
from mekoria.sdk import Draft, FoundVersion
from mekoria.sdk.fs import FsConnector
from mekoria_core import (
    FileQuestion,
    Principal,
    Reader,
    ReasonQuestion,
    Store,
    Timeline,
    TimelineEntry,
    questions,
    restore_store,
    take_back,
    timeline,
    timelines,
)

desk, two = test_triage.desk, test_triage.two


def get(desk: Desk, version: str, who: str = "alice") -> Timeline:
    desk.texts.update()
    return timeline(desk.texts, desk.reader, desk.principals(who), version)


def lines(desk: Desk, version: str, who: str = "alice") -> list[str]:
    return [shown(one) for one in get(desk, version, who).entries]


def path(one: Version) -> str:
    return f"{one.location}/{one.filename}".lstrip("/")


def shown(one: TimelineEntry) -> str:
    """An entry in one line: the day, what happened, the number, the file, how it is
    known, and the rest."""
    parts = [str(int(one.at[8:10])), one.kind, f"#{one.number or '?'}"]
    parts += [path(one.file) if one.file else "-", one.known_by or "-"]
    if one.copy:
        text = {True: "", False: " (other text)", None: " (not compared)"}[one.is_same]
        parts.append(f"as {one.copy.filename}{text}")
    parts += [f"also {path(each)}" for each in one.also_at]
    parts += [f"“{each.reason.text}”" for each in one.reasons]
    parts += ["moved"] * one.is_moved + ["denied"] * one.is_denied
    return " ".join(parts)


def others(desk: Desk, version: str) -> list[str]:
    return [path(one) for one in get(desk, version).others]


def words(desk: Desk, version: str, who: str = "bob") -> list[str]:
    """The reasons that come without a send."""
    entries = get(desk, version, who).entries
    return [each.reason.text for one in entries if not one.copy for each in one.reasons]


# One file


def test_a_file_that_was_sent_twice(desk):
    """Both sends are older than the 14 days of the questions."""
    for on in (2, 4, 6):
        file = desk.save("s/q.xlsx", quote(1, str(on)), on, who=BOTH)
        if on != 4:
            desk.send("q.xlsx", quote(1, str(on)), on + 1)
    share(desk)
    desk.today("2026-09-01T00:00:00Z")
    assert desk.ask_all() == []
    assert lines(desk, file) == [
        "2 saved #1 s/q.xlsx path",
        "3 sent #1 s/q.xlsx path as q.xlsx",
        "4 saved #2 s/q.xlsx path",
        "6 saved #3 s/q.xlsx path",
        "7 sent #3 s/q.xlsx path as q.xlsx “New price.”",
    ]
    assert lines(desk, file, "bob") == [
        "2 saved #1 s/q.xlsx path",
        "4 saved #2 s/q.xlsx path",
        "6 saved #3 s/q.xlsx path",
        "7 reason #3 s/q.xlsx path “New price.”",
    ]


def test_what_an_entry_has(desk):
    file = desk.save("s/q.xlsx", quote(1), 2)
    copy = desk.save("t/copy.xlsx", quote(1, style=1), 3)
    sent = desk.send("q.xlsx", quote(1), 4)
    line = get(desk, file)
    [saved, send] = line.entries
    assert saved == TimelineEntry(
        kind="saved",
        at=day(2),
        file=desk.store._version(file),
        number=1,
        known_by="path",
        also_at=(desk.store._version(copy),),
    )
    assert send == TimelineEntry(
        kind="sent",
        at=day(4),
        file=desk.store._version(file),
        number=1,
        known_by="path",
        event=sent,
        copy=desk.store._version(sent.target_id),
        is_same=True,
    )
    names = {one.display_name for one in line.people.values()}
    assert names == {"alice", "x@out.example"}
    assert line.people == desk.reader.people(desk.principals("alice"), [sent.id])
    assert (line.others, line.has_more) == ((), False)


def test_a_file_that_gets_its_old_text_again(desk):
    for on, text in ((1, ""), (2, ""), (3, "x"), (4, "")):
        file = desk.save("s/q.xlsx", quote(1, *text, style=on), on)
    desk.send("q.xlsx", quote(1, style=9), 5)
    assert lines(desk, file) == [
        "1 saved #1 s/q.xlsx path",
        "3 saved #2 s/q.xlsx path",
        "4 saved #1 s/q.xlsx path",
        "5 sent #1 s/q.xlsx path as q.xlsx",
    ]


def test_a_date_in_the_future(desk):
    """A send counts from the moment when the cell learned of it, and its shared reason
    too. The time of a file stays as it is."""
    desk.save("s/q.xlsx", quote(1), 5, who=BOTH)
    desk.send("q.xlsx", quote(1), 6)
    desk.save("s/q.xlsx", quote(1, "2"), 8, who=BOTH)
    late = desk.send("q.xlsx", quote(1, "2"), 9, date="2136-03-06T00:00:00Z")
    share(desk)
    connector = Fixed()
    readers = [AccessEntry(principal_kind="user", principal=one) for one in BOTH]
    fields = {"version": "9", "location": "/s", "filename": "q.xlsx"}
    fields |= {"occurred_at": "2099-01-01T00:00:00Z", "content": quote(1, "3")}
    connector.found = [found("s/q.xlsx", access=tuple(readers), **fields)]
    desk.store.run(connector, keeps=lambda _: True)
    source = ids.source_id(CELL, connector.kind, connector.account)
    file = ids.version_id(ids.document_id(source, "s/q.xlsx"), "9")
    for who, kind in (("alice", "sent"), ("bob", "reason")):
        [*_, send, last] = get(desk, file, who).entries
        assert (send.kind, send.at) == (kind, late.occurred_at)
        assert (last.kind, last.number) == ("saved", 3)


def test_other_events_and_decisions(desk):
    """An app can write them. Those about the whole file have no number."""
    file = desk.save("s/q.xlsx", quote(1), 5)
    sent = desk.send("q.xlsx", quote(1), 6)
    me, document = desk.person("alice"), desk.store._version(file).document_id
    relabeled = event(me, file, "relabeled", confidentiality="internal")
    [approved, _] = desk.store.append([event(me, file, "approved"), relabeled])
    shared_by_list = decision(sent.id, me)
    fields = shared_by_list.fields | {"labels": {"x-shared-as": ["a list"]}}
    inferred = decision(file, me)
    reason = {"kind": "inferred", "text": "Secret.", "confidence": "low"}
    reason["evidence"] = [{"record_id": sent.id}]
    desk.store.append(
        [
            decision(document, me),
            decision(approved.id, me),
            replace(shared_by_list, fields=fields),
            replace(inferred, fields=inferred.fields | {"reason": reason}),
        ]
    )
    found = [line.partition(" ")[2] for line in lines(desk, file)]
    assert found == [
        "saved #1 s/q.xlsx path",
        "sent #1 s/q.xlsx path as q.xlsx “Cheaper.”",
        "approved #1 s/q.xlsx path “Cheaper.”",
        "reason #? s/q.xlsx path “Cheaper.”",
    ]


def test_a_version_that_the_person_may_not_see(desk):
    file = desk.save("s/q.xlsx", quote(1), 5, who=("bob",))
    for id in (file, ids.uuid7()):
        with pytest.raises(ValueError, match=f"the person may see no Version {id}"):
            get(desk, id)


def test_the_reader_of_another_cell(desk, monkeypatch):
    file = desk.save("s/q.xlsx", quote(1), 5)
    monkeypatch.setattr(desk.reader, "cell_id", ids.uuid7())
    with pytest.raises(ValueError, match="another cell"):
        get(desk, file)


# Files that belong together


def test_versions_that_are_files_of_their_own(desk):
    for on, name in ((1, "q_v1"), (3, "q_v2"), (6, "q_v3")):
        file = desk.save(f"s/{name}.xlsx", quote(1, name), on, who=BOTH)
        if on > 1:
            desk.send(f"{name}.xlsx", quote(1, name), on + 1)
    share(desk)
    assert lines(desk, file) == [
        "1 saved #1 s/q_v1.xlsx name",
        "3 saved #2 s/q_v2.xlsx person",
        "4 sent #2 s/q_v2.xlsx person as q_v2.xlsx",
        "6 saved #3 s/q_v3.xlsx path",
        "7 sent #3 s/q_v3.xlsx path as q_v3.xlsx “New price.”",
    ]
    # The Edge between v2 and v3 has the sends as evidence, which bob cannot see.
    assert lines(desk, file, "bob")[1] == "3 saved #2 s/q_v2.xlsx name"

    for on, name in ((1, "q_v1"), (3, "q_v2"), (6, "q_v3")):
        desk.save(f"s/旧/{name}.xlsx", quote(1, name), on, who=BOTH)
        remove(desk, f"s/{name}.xlsx")
    file = desk.save("s/q_v4.xlsx", quote(1, "q_v4"), 9, who=BOTH)
    assert lines(desk, file) == [
        "1 saved #1 s/旧/q_v1.xlsx name",
        "3 saved #2 s/旧/q_v2.xlsx name",
        "4 sent #2 s/旧/q_v2.xlsx name as q_v2.xlsx",
        "6 saved #3 s/旧/q_v3.xlsx name",
        "7 sent #3 s/旧/q_v3.xlsx name as q_v3.xlsx “New price.”",
        "9 saved #4 s/q_v4.xlsx path",
    ]
    assert lines(desk, file, "bob") == [
        "1 saved #1 s/旧/q_v1.xlsx name",
        "3 saved #2 s/旧/q_v2.xlsx name",
        "6 saved #3 s/旧/q_v3.xlsx name",
        "7 reason #3 s/旧/q_v3.xlsx name “New price.” moved",
        "9 saved #4 s/q_v4.xlsx path",
    ]
    [alice] = get(desk, file, "bob").people.values()
    assert alice.display_name == "alice" and alice.identifiers


@pytest.mark.parametrize("answers", ["yes", "no", "yes no", "no yes"])
def test_the_last_answer_about_two_files_counts(desk, answers):
    first = desk.save("s/a.xlsx", quote(1), 1)
    second = desk.save("s/a_v2.xlsx", quote(1, "2"), 2)
    desk.send("x.csv", b"x", 3)
    for one in answers.split():
        if one == "yes":
            desk.write_edge("derived_from", second, first)
        else:
            by = {"kind": "rule", "rule": "version-name", "rule_version": "1"}
            desk.withdraw(desk.write_edge("derived_from", second, first, decided_by=by))
    line = get(desk, second)
    are_together = answers.endswith("yes")
    assert len(line.entries) == 1 + are_together
    assert [path(one) for one in line.others] == ["s/a.xlsx"] * (not are_together)
    if are_together:
        assert line.entries[0].known_by == "person"


def test_a_link_of_a_file_that_is_known_by_its_name(desk):
    """And so on, from link to link."""
    draft = desk.save("t/first.xlsx", quote(1), 1)
    plan = desk.save("t/plan.xlsx", quote(1, "0"), 2)
    first = desk.save("s/q_v1.xlsx", quote(1, "1"), 3)
    desk.send("x.csv", b"x", 3)
    desk.write_edge("derived_from", first, plan)
    desk.write_edge("derived_from", plan, draft)
    file = desk.save("s/q_v2.xlsx", quote(1, "2"), 4)
    assert lines(desk, file) == [
        "1 saved #1 t/first.xlsx name",
        "2 saved #2 t/plan.xlsx name",
        "3 saved #3 s/q_v1.xlsx name",
        "4 saved #4 s/q_v2.xlsx path",
    ]
    # From the other side, only the name of the last file is a guess.
    assert lines(desk, draft) == [
        "1 saved #1 t/first.xlsx path",
        "2 saved #2 t/plan.xlsx person",
        "3 saved #3 s/q_v1.xlsx person",
    ]


@pytest.mark.parametrize("last", ["v3", "plan"])
def test_different_files_and_a_link_behind_them(desk, last):
    """`q_v2` and `q_v3` are different files, and `q_v4` was made from `q_v3`, or from a
    plan that was. By its name alone, it could be a version of `q_v2`."""
    [first, second, third] = [
        desk.save(f"s/q_{name}.xlsx", quote(1, name), on)
        for on, name in ((1, "v1"), (3, "v2"), (5, "v3"))
    ]
    desk.send("q_v2.xlsx", quote(1, "v2"), 4)
    desk.send("q_v3.xlsx", quote(1, "v3"), 6)
    say_no(desk)
    fourth = desk.save("s/q_v4.xlsx", quote(1, "v4"), 7)
    # Someone opens the series again with a link between two of its files.
    if last == "plan":
        plan = desk.save("s/plan.xlsx", quote(1, "plan"), 6)
        desk.write_edge("derived_from", plan, third)
        desk.write_edge("derived_from", fourth, plan)
        desk.write_edge("derived_from", fourth, first)
    else:
        desk.write_edge("derived_from", fourth, third)
    with_third = ["s/q_v3.xlsx", *["s/plan.xlsx"] * (last == "plan"), "s/q_v4.xlsx"]

    def places(version: str) -> set[str]:
        return {path(one.file) for one in get(desk, version).entries if one.file}

    assert not places(second) & set(with_third)
    assert places(third) == places(fourth) >= set(with_third)
    assert "s/q_v2.xlsx" not in places(third)
    # The plan has no such name, so nobody would look for it.
    without = {"s/q_v1.xlsx"} - places(second)
    assert set(others(desk, second)) == {"s/q_v3.xlsx", "s/q_v4.xlsx", *without}
    assert "s/q_v2.xlsx" in others(desk, third)


def test_an_edge_that_says_something_else(desk):
    """Only `derived_from` says that two files belong together."""
    first = desk.save("s/a.xlsx", quote(1), 1)
    second = desk.save("t/b.xlsx", quote(1, "2"), 2)
    desk.send("x.csv", b"x", 3)
    desk.write_edge("near_duplicate_of", second, first, similarity=0.9)
    assert lines(desk, second) == ["2 saved #1 t/b.xlsx path"]


@pytest.mark.parametrize("now", ["s/a.xlsx", "archive/2025/q_v1.xlsx"])
def test_a_document_that_is_renamed_or_moved(desk, now):
    """Some sources keep the id of such a file. All its names and folders count."""
    for on, place in ((1, "s/q_v1.xlsx"), (2, now)):
        file = keep_id(desk, place, bytes([on]), on)
    [folder, name] = now.rsplit("/", 1)
    after = f"{folder}/{name.replace('_v1', '').replace('.', '_v2.')}"
    desk.save("s/q_v2.xlsx", b"c", 3)
    desk.save(after, b"d", 4)
    assert lines(desk, file) == [
        "1 saved #1 s/q_v1.xlsx path",
        f"2 saved #2 {now} path",
        "3 saved #3 s/q_v2.xlsx name",
        f"4 saved #4 {after} name",
    ]


def test_the_same_folders_in_another_source(desk):
    """Its files are no versions of these ones."""
    desk.save("s/q_v1.xlsx", quote(1, "1"), 1, account="b")
    desk.save("s/旧/q_v0.xlsx", quote(1, "0"), 1, account="b")
    file = desk.save("s/q_v2.xlsx", quote(1, "2"), 2)
    assert lines(desk, file) == ["2 saved #1 s/q_v2.xlsx path"]
    assert others(desk, file) == []


def test_different_files_closes_the_folder(desk):
    """As for the questions. What it left out is in `others`."""
    for on, name in ((1, "q_v1"), (3, "q_v2"), (5, "q_v3")):
        desk.save(f"s/{name}.xlsx", quote(1, name), on)
        if on > 1:
            desk.send(f"{name}.xlsx", quote(1, name), on + 1)
    say_no(desk)
    file = desk.save("s/q_v4.xlsx", quote(1, "4"), 8)
    assert lines(desk, file) == ["8 saved #1 s/q_v4.xlsx path"]
    assert others(desk, file) == ["s/q_v1.xlsx", "s/q_v2.xlsx", "s/q_v3.xlsx"]


def test_files_in_folders_below(desk):
    """They count if they are all in one folder, such as `旧/`. Otherwise each customer
    can have one."""
    desk.save("s/旧/q_v1.xlsx", quote(1, "1"), 1)
    desk.save("s/旧/q_v2.xlsx", quote(1, "2"), 2)
    file = desk.save("s/q_v4.xlsx", quote(1, "4"), 8)
    assert lines(desk, file) == [
        "1 saved #1 s/旧/q_v1.xlsx name",
        "2 saved #2 s/旧/q_v2.xlsx name",
        "8 saved #3 s/q_v4.xlsx path",
    ]
    assert others(desk, file) == []
    beta = desk.save("s/BETA/q_v3.xlsx", quote(1, "3"), 5)
    assert lines(desk, file) == ["8 saved #1 s/q_v4.xlsx path"]
    found = ["s/旧/q_v1.xlsx", "s/旧/q_v2.xlsx", "s/BETA/q_v3.xlsx"]
    assert others(desk, file) == found
    # From below, only the folder above counts.
    assert lines(desk, beta) == [
        "5 saved #1 s/BETA/q_v3.xlsx path",
        "8 saved #2 s/q_v4.xlsx name",
    ]
    # The same name in another folder is no other version.
    desk.save("s/q_v3.xlsx", quote(1, "3"), 9)
    assert others(desk, beta) == ["s/q_v3.xlsx"]


def test_the_top_folder(desk):
    """It is no folder below itself."""
    desk.save("旧/q_v1.xlsx", quote(1, "1"), 1)
    desk.save("q_v2.xlsx", quote(1, "2"), 2)
    file = desk.save("q_v3.xlsx", quote(1, "3"), 3)
    assert lines(desk, file) == [
        "1 saved #1 旧/q_v1.xlsx name",
        "2 saved #2 q_v2.xlsx name",
        "3 saved #3 q_v3.xlsx path",
    ]


def test_a_template_for_two_customers(desk):
    """The send of ACME is from before BETA had the file, so it is not in the timeline
    of BETA."""
    acme = desk.save("s/ACME/quote.xlsx", quote(1), 2)
    sent = desk.send("quote.xlsx", quote(1), 4)
    desk.save("s/BETA/quote.xlsx", quote(1), 6)
    beta = desk.save("s/BETA/quote.xlsx", quote(1, "BETA"), 7)
    desk.send("quote.xlsx", quote(1, "BETA"), 8)
    assert lines(desk, beta) == [
        "6 saved #1 s/BETA/quote.xlsx path also s/ACME/quote.xlsx",
        "7 saved #2 s/BETA/quote.xlsx path",
        "8 sent #2 s/BETA/quote.xlsx path as quote.xlsx",
    ]
    expected = [
        "2 saved #1 s/ACME/quote.xlsx path also s/BETA/quote.xlsx",
        "4 sent #1 s/ACME/quote.xlsx path as quote.xlsx",
    ]
    assert lines(desk, acme) == lines(desk, sent.target_id) == expected


# What was sent


def test_a_copy_that_was_sent_under_another_name(desk):
    file = desk.save("s/q_v3.xlsx", quote(1), 4)
    desk.send("Quotation.xlsx", quote(1), 6)
    sent = "6 sent #1 s/q_v3.xlsx path as Quotation.xlsx"
    assert lines(desk, file)[1:] == [sent]
    # Another file has the name, so it is the one that was sent.
    copy = desk.save("out/Quotation.xlsx", quote(1), 5)
    assert lines(desk, file)[1:] == [
        "6 sent #1 out/Quotation.xlsx content as Quotation.xlsx"
    ]
    assert lines(desk, copy)[1:] == [
        "6 sent #1 out/Quotation.xlsx path as Quotation.xlsx"
    ]


def test_a_yes_counts_for_its_file(desk):
    """Also if the attachment is saved in another folder, under its own name."""
    desk.save("other.xlsx", quote(2), 1)
    file = desk.save("s/q.xlsx", quote(1), 4)
    sent = desk.send("Quotation.xlsx", quote(1, "x"), 6)
    desk.store.append(desk.ask_file().yes(desk.person("alice")))
    expected = [
        "4 saved #1 s/q.xlsx path",
        "6 sent #1 s/q.xlsx path as Quotation.xlsx (other text)",
    ]
    assert lines(desk, file) == lines(desk, sent.target_id) == expected
    desk.save("out/Quotation.xlsx", quote(1, "x"), 5)
    assert lines(desk, file) == expected
    # From the sent copy, both files are there, and the one with its name comes first.
    assert lines(desk, sent.target_id) == [
        expected[0],
        "5 saved #2 out/Quotation.xlsx path",
        "6 sent #2 out/Quotation.xlsx path as Quotation.xlsx",
    ]

    # The answer names the old path, so the same bytes count after a move.
    file = desk.save("2025/q.xlsx", quote(1), 4)
    remove(desk, "s/q.xlsx")
    assert lines(desk, file) == [line.replace("s/", "2025/") for line in expected]


@pytest.mark.parametrize("name", ["s/plan.xlsx", "s/plan.pdf", "s/plan_v1.xlsx"])
def test_a_yes_for_a_file_that_is_not_in_the_timeline(desk, name):
    """The send is in the timeline of each file that had what was sent, and there it has
    the number of this content."""
    desk.save("other.xlsx", quote(2), 1)
    said = desk.save("t/q.xlsx", quote(1), 4)
    data = b"%PDF" if name.endswith("pdf") else quote(1, "x")
    copy = f"q.{name[-4:].lstrip('.')}"
    desk.send(copy, data, 6)
    desk.store.append(desk.ask_file().yes(desk.person("alice")))
    text = "not compared" if name.endswith("pdf") else "other text"
    file = desk.save(name, quote(1, "y"), 2)
    assert lines(desk, file) == [f"2 saved #1 {name} path"]
    desk.save(name, data, 5)
    sent = f"6 sent #2 t/q.xlsx content as {copy} ({text})"
    expected = [f"2 saved #1 {name} path", f"5 saved #2 {name} path", sent]
    assert lines(desk, file) == expected
    assert lines(desk, said)[1:] == [f"6 sent #1 t/q.xlsx path as {copy} ({text})"]
    if name == "s/plan_v1.xlsx":
        following = desk.save("s/plan_v2.xlsx", quote(1, "z"), 7)
        assert lines(desk, following) == [
            *(line.replace(" path", " name") for line in expected),
            "7 saved #3 s/plan_v2.xlsx path",
        ]


def test_a_file_that_was_renamed_after_the_send(desk):
    """Someone saves the attachment later, under the name that the file had."""
    desk.save("s/q.xlsx", quote(1), 2)
    sent = desk.send("q.xlsx", quote(1), 4)
    file = desk.save("s/q_ACME.xlsx", quote(1), 2)
    remove(desk, "s/q.xlsx")
    copy = desk.save("archive/q.xlsx", quote(1), 6)
    expected = [
        "2 saved #1 s/q_ACME.xlsx path also archive/q.xlsx",
        "4 sent #1 s/q_ACME.xlsx path as q.xlsx",
    ]
    assert lines(desk, file) == lines(desk, sent.target_id) == expected
    assert lines(desk, copy) == ["6 saved #1 archive/q.xlsx path also s/q_ACME.xlsx"]


def test_a_file_that_was_moved_and_has_a_new_time(desk):
    desk.save("s/q.xlsx", quote(1), 2)
    desk.send("q.xlsx", quote(1), 4)
    file = desk.save("2025/q.xlsx", quote(1), 6)
    remove(desk, "s/q.xlsx")
    assert lines(desk, file) == [
        "4 sent #1 2025/q.xlsx path as q.xlsx",
        "6 saved #1 2025/q.xlsx path",
    ]


def test_a_send_that_was_taken_back(desk):
    file = desk.save("s/q.xlsx", quote(1), 5)
    sent = desk.send("q.xlsx", quote(1), 6)
    lost = desk.send("else.csv", b"a", 7)
    for one in (sent, lost):
        desk.store.append(take_back(desk.store, one, desk.person("alice")))
    saved = ["5 saved #1 s/q.xlsx path"]
    assert lines(desk, file) == lines(desk, sent.target_id) == saved
    assert get(desk, lost.target_id).entries == ()


# What was perhaps sent


def test_maybe_sent(desk):
    """The answer can come months later, and a wrong "no" can be corrected."""
    file = desk.save("s/q.xlsx", quote(1), 5)
    sent = [desk.send("q.pdf", b"%PDF " + bytes([on]), on) for on in (6, 7)]
    desk.today("2026-09-01T00:00:00Z")
    me = desk.person("alice")
    maybe = "7 maybe sent #1 s/q.xlsx path as q.pdf (not compared)"
    assert lines(desk, file)[1:] == [maybe.replace("7", "6", 1), maybe]
    assert lines(desk, sent[1].target_id) == ["7 sent #? - - as q.pdf (not compared)"]

    [entry] = get(desk, sent[0].target_id).entries
    assert entry.question and entry.question.file.id == file
    desk.store.append(entry.question.yes(me))
    assert lines(desk, file)[1:] == [
        "6 sent #1 s/q.xlsx path as q.pdf (not compared)",
        maybe,
    ]
    for reply, expected in (
        (FileQuestion.no, f"{maybe} denied"),
        (FileQuestion.yes, maybe.replace("maybe ", "")),
    ):
        question = get(desk, file).entries[-1].question
        assert question
        desk.store.append(reply(question, me))
        assert lines(desk, file)[-1] == expected


def test_a_pdf_that_was_saved_beside_the_workbook(desk):
    """The cell knows it as the PDF, and nobody is asked about the workbook."""
    book = desk.save("s/q.xlsx", quote(1), 4)
    pdf = desk.save("s/q.pdf", b"%PDF", 5)
    desk.send("q.pdf", b"%PDF", 6)
    assert desk.ask_all() == []
    maybe = "6 maybe sent #1 s/q.xlsx path as q.pdf (not compared)"
    assert lines(desk, book)[1:] == [maybe]
    assert lines(desk, pdf)[1:] == ["6 sent #1 s/q.pdf path as q.pdf"]
    # A version with the time of the PDF, and then one that was saved after it. The PDF
    # can be of either of the two.
    desk.save("s/q.xlsx", quote(1, "2"), 5)
    assert lines(desk, book)[2:] == [maybe.replace("#1", "#2")]
    desk.save("s/q.xlsx", quote(1, "3"), 6)
    assert lines(desk, book)[3:] == [maybe.replace("#1", "#?")]


def test_a_pdf_that_was_sent_again(desk):
    """It was made before the first send, so it is of the version from then."""
    desk.save("s/q.xlsx", quote(1), 2)
    desk.send("q.pdf", b"%PDF", 3)
    file = desk.save("s/q.xlsx", quote(1, "2"), 6)
    desk.send("q.pdf", b"%PDF", 9)
    assert lines(desk, file) == [
        "2 saved #1 s/q.xlsx path",
        "3 maybe sent #1 s/q.xlsx path as q.pdf (not compared)",
        "6 saved #2 s/q.xlsx path",
        "9 maybe sent #1 s/q.xlsx path as q.pdf (not compared)",
    ]


def test_a_copy_with_another_name_and_another_text(desk):
    """The person is asked about it, and it is in no timeline of the file until then."""
    file = desk.save("s/q.xlsx", quote(1), 4)
    sent = desk.send("Quotation.xlsx", quote(1, "x"), 6)
    assert desk.ask_file().file.id == file
    assert lines(desk, file) == ["4 saved #1 s/q.xlsx path"]
    [entry] = get(desk, sent.target_id).entries
    assert entry.file is None and entry.question


@pytest.mark.parametrize("copy", ["q.xlsx", "q.pdf"])
def test_a_copy_whose_file_a_person_named(desk, copy):
    """Another file is more like it, or is the only one that has its name now. Nobody
    has to say no to that one."""
    desk.save("other.xlsx", quote(2), 1)
    desk.save("s/q.xlsx", quote(1, "a", "b"), 4)
    desk.send(copy, quote(1, "x") if copy == "q.xlsx" else b"%PDF", 6)
    question = desk.ask_file()
    file = desk.save("s/q_ACME.xlsx", quote(1, "a", "b"), 4)
    remove(desk, "s/q.xlsx")
    beta = desk.save("s/BETA/q.xlsx", quote(1, "x", "y"), 5)
    [_, maybe] = get(desk, beta).entries
    assert maybe.kind == "maybe sent" and maybe.question
    desk.store.append(question.yes(desk.person("alice")))
    assert desk.ask_all() == []
    assert lines(desk, beta) == ["5 saved #1 s/BETA/q.xlsx path"]
    [_, sent] = lines(desk, file)
    assert sent.startswith(f"6 sent #1 s/q_ACME.xlsx path as {copy}")


def test_a_pdf_that_was_saved_elsewhere(desk):
    file = desk.save("s/q.xlsx", quote(1), 4)
    desk.save("t/q.pdf", b"%PDF", 5)
    desk.send("q.pdf", b"%PDF", 6)
    assert lines(desk, file) == ["4 saved #1 s/q.xlsx path"]


def test_a_pdf_of_another_customer(desk):
    acme = desk.save("s/q.xlsx", quote(1), 2)
    desk.save("s/BETA/q.pdf", b"%PDF", 5)
    beta = desk.save("s/BETA/q.xlsx", quote(2), 6)
    desk.send("q.pdf", b"%PDF", 7)
    assert lines(desk, acme) == ["2 saved #1 s/q.xlsx path"]
    # Two files with different bytes have the name.
    assert lines(desk, beta) == ["6 saved #1 s/BETA/q.xlsx path"]


@pytest.mark.parametrize("is_copy", [False, True])
def test_content_that_was_destroyed(desk, is_copy):
    """The first version was sent, with other bytes. The cell cannot know that any more,
    so it names no version."""
    desk.save("other.xlsx", quote(2), 1)
    first = desk.save("s/q.xlsx", quote(1), 2)
    second = desk.save("s/q.xlsx", quote(1, "2"), 4)
    sent = desk.send("q.xlsx", quote(1, style=1), 6)
    assert lines(desk, second)[2:] == ["6 sent #1 s/q.xlsx path as q.xlsx"]
    gone = sent.target_id if is_copy else first
    desk.store.destroy([gone], actor_id=desk.person("alice"), policy=REQUEST)
    text = "not compared" if is_copy else "other text"
    expected = f"6 maybe sent #? s/q.xlsx path as q.xlsx ({text})"
    assert lines(desk, second)[2:] == [expected]


def test_the_last_ten_copies(desk):
    file = desk.save("s/quote.xlsx", quote(1), 1)
    for on in range(2, 16):
        desk.send("quote.pdf", b"%PDF " + bytes([on]), on)
    me = desk.person("alice")

    def seen() -> tuple[list[int], list[int], bool]:
        line = get(desk, file)
        maybe = [one for one in line.entries if one.question]
        days = [(int(one.at[8:10]), one.is_denied) for one in maybe]
        return (
            [on for on, is_denied in days if not is_denied],
            [on for on, is_denied in days if is_denied],
            line.has_more,
        )

    assert seen() == (list(range(6, 16)), [], True)
    for _ in range(4):
        [*_, last] = [
            one for one in get(desk, file).entries if one.question and not one.is_denied
        ]
        assert last.question
        desk.store.append(last.question.no(me))
    assert seen() == (list(range(2, 12)), [12, 13, 14, 15], False)
    for one in get(desk, file).entries:
        if one.question and not one.is_denied:
            desk.store.append(one.question.no(me))
    assert seen() == ([], list(range(6, 16)), True)


def test_copies_of_other_files_with_the_name(desk, monkeypatch):
    """Each of 12 customers has a `quote.xlsx`, and got a copy with one changed cell.
    The copies of the others do not take the places."""
    monkeypatch.setattr(timelines, "_SHOWN", 1)

    def data(number: int, *more: str) -> bytes:
        return quote(number, *(f"{number}/{place}" for place in range(9)), *more)

    files = [desk.save(f"s/k{n}/quote.xlsx", data(n), 1) for n in range(12)]
    for number in range(12):
        desk.send("quote.xlsx", data(number, "changed"), 2 + number)
    for number, file in enumerate(files):
        [_, sent] = lines(desk, file)
        assert sent.startswith(f"{2 + number} maybe sent #1 s/k{number}/quote.xlsx")
    monkeypatch.setattr(timelines, "_LOOKED", 11)
    line = get(desk, files[0])
    assert len(line.entries) == 1 and line.has_more


# A shared reason after a move


def move(desk: Desk, *steps: str) -> tuple[str, list[str]]:
    """Move `s/q.xlsx`, whose reason is shared, and return the last Version, with the
    reasons that Bob gets there. A step is the next path. With `+`, a new version is
    saved there, with `-`, the file there is deleted, and with `!`, the moved file is
    also changed. Otherwise it keeps its time."""
    at, on, file = "s/q.xlsx", 12, ""
    for step in steps:
        on += 1
        if step[0] == "+":
            desk.save(step[1:], quote(1, "3"), on, who=BOTH)
            continue
        if step[0] == "-":
            remove(desk, step[1:])
            continue
        [is_changed, to] = step[0] == "!", step.lstrip("!")
        data = quote(1, "x", "y") if is_changed else quote(1, "x")
        # The cell knows the first path already with this time.
        is_new = is_changed or to == "s/q.xlsx"
        file = desk.save(to, data, on if is_new else 8, who=BOTH)
        remove(desk, at)
        at = to
    return file, words(desk, file)


@pytest.mark.parametrize(
    ("steps", "is_kept"),
    [
        (["s/旧/q.xlsx"], True),
        (["s/旧/q.xlsx", "+s/q.xlsx"], True),
        (["s/旧/q.xlsx", "s/q.xlsx"], True),
        # The last file at the old path was another one.
        (["s/旧/q.xlsx", "+s/q.xlsx", "-s/q.xlsx"], False),
        # Bob does not see it any more. It has no list of places to look at.
        (["s/旧/q.xlsx", "s/旧/2025/q.xlsx"], False),
        (["s/q_v2.xlsx"], False),
        (["s/旧/q_20260310.xlsx"], False),
        (["s_2025/q.xlsx"], False),
        (["done/q.xlsx"], False),
        (["!s/旧/q.xlsx"], False),
    ],
)
def test_common_moves(desk, steps, is_kept):
    send_versions(desk)
    [shared, _] = share(desk)
    file, found = move(desk, *steps)
    assert found == ["New price."] * is_kept
    # Alice reads it at the send, and once.
    entries = get(desk, file).entries
    reasons = [each for one in entries for each in one.reasons]
    if steps[0][0] != "!":
        assert [one.reason.text for one in reasons] == ["New price."]
        assert words(desk, file, "alice") == []

    desk.store.append(take_back(desk.store, shared, desk.person("alice")))
    assert words(desk, file) == words(desk, file, "alice") == []


def price_lists(desk: Desk) -> str:
    """Two versions of `s/prices.xlsx` are sent, and Alice shares a reason. Return the
    second one, which only she can open."""
    for on, text in ((2, "Feb"), (5, "Mar")):
        file = desk.save("s/prices.xlsx", quote(1, text), on)
        desk.send("prices.xlsx", quote(1, text), on + 1)
    share(desk, "ACME gets 10 % off.")
    return file


def test_a_file_that_is_moved_each_month(desk):
    """It takes the place of the one from the month before. The reasons about the older
    ones are gone after each move, and come back with the next file at the old path."""
    months, file = ["Feb", "Mar", "Apr"], ""
    desk.save("s/q.xlsx", quote(1, "Jan"), 5, who=BOTH)
    desk.send("q.xlsx", quote(1, "Jan"), 6)
    for number, month in enumerate(months):
        on = 8 + 3 * number
        desk.save("s/q.xlsx", quote(1, month), on, who=BOTH)
        desk.send("q.xlsx", quote(1, month), on + 1)
        if file:
            assert words(desk, file) == months[:number]
        share(desk, month)
        file = desk.save("s/旧/q.xlsx", quote(1, month), on, who=BOTH)
        remove(desk, "s/q.xlsx")
        assert words(desk, file) == [month]


@pytest.mark.parametrize("is_changed", [False, True])
def test_a_copy_below(desk, is_changed):
    """Carol can open only the folder of BETA. As long as the first file is there, she
    reads nothing. Then it is deleted, and the cell takes the copy for the moved file.
    Alice was told that people with the same content can read the reason. If the first
    file was changed before, the copy cannot be that one."""
    price_lists(desk)
    beta = desk.save("s/BETA/prices.xlsx", quote(1, "Mar"), 8, who=("carol",))
    if is_changed:
        desk.save("s/prices.xlsx", quote(1, "Apr"), 9)
    assert words(desk, beta, "carol") == []
    remove(desk, "s/prices.xlsx")
    expected = ["ACME gets 10 % off."] * (not is_changed)
    assert words(desk, beta, "carol") == expected


@pytest.mark.parametrize("name", ["s/ACME/prices.xlsx", "s/prices_2026.xlsx"])
def test_a_copy_below_with_another_one(desk, name):
    """A second copy below, which Carol cannot open, or a new name in the folder."""
    price_lists(desk)
    beta = desk.save("s/BETA/prices.xlsx", quote(1, "Mar"), 8, who=("carol",))
    desk.save(name, quote(1, "Mar"), 9, who=("bob",))
    remove(desk, "s/prices.xlsx")
    assert words(desk, beta, "carol") == []


@pytest.mark.parametrize("first", ["t/prices.xlsx", "s/ACME/prices.xlsx"])
def test_a_second_copy_that_came_from_elsewhere(desk, first):
    """Its source keeps the id of a file that is moved. It counts as a copy below, also
    if the cell first got these bytes in another folder."""
    price_lists(desk)
    beta = desk.save("s/BETA/prices.xlsx", quote(1, "Mar"), 8, who=("carol",))
    keep_id(desk, first, quote(1, "Mar"), 9)
    keep_id(desk, "s/ACME/prices.xlsx", quote(1, "Mar"), 10)
    remove(desk, "s/prices.xlsx")
    assert words(desk, beta, "carol") == []


@pytest.mark.parametrize("on", [1, 7])
def test_a_copy_that_came_from_elsewhere(desk, on):
    """Its source keeps its id. If the cell had these bytes for it before the reason, it
    is not the moved file, although it came to the folder below only later."""
    mine, data = ("carol",), quote(1, "Mar")
    if on == 1:
        keep_id(desk, "t/prices.xlsx", data, on, who=mine)
    price_lists(desk)
    if on == 7:
        keep_id(desk, "t/prices.xlsx", data, on, who=mine)
    beta = keep_id(desk, "s/BETA/prices.xlsx", data, 8, who=mine)
    remove(desk, "s/prices.xlsx")
    assert words(desk, beta, "carol") == ["ACME gets 10 % off."] * (on == 7)


def test_a_copy_in_another_source(desk):
    """It is not below the first file, whatever its path is."""
    price_lists(desk)
    copy = desk.save(
        "s/BETA/prices.xlsx", quote(1, "Mar"), 8, who=("carol",), account="b"
    )
    remove(desk, "s/prices.xlsx")
    assert words(desk, copy, "carol") == []


@pytest.mark.parametrize("name", ["s/ACME/prices.xlsx", "s/prices_2026.xlsx"])
def test_a_copy_below_with_another_one_in_another_source(desk, name):
    """The first file was not moved there, so this one changes nothing."""
    price_lists(desk)
    beta = desk.save("s/BETA/prices.xlsx", quote(1, "Mar"), 8, who=("carol",))
    desk.save(name, quote(1, "Mar"), 9, who=("bob",), account="b")
    remove(desk, "s/prices.xlsx")
    assert words(desk, beta, "carol") == ["ACME gets 10 % off."]


def test_a_moved_file_that_changes_again(desk):
    """The reason is about the first version with the same bytes, not about a later
    one."""
    send_versions(desk)
    share(desk)
    moved, _ = move(desk, "s/旧/q.xlsx")
    desk.save("s/旧/q.xlsx", quote(1, "x"), 14, who=BOTH)
    file = desk.save("s/旧/q.xlsx", quote(1, "3"), 15, who=BOTH)
    assert lines(desk, file, "bob") == [
        "8 saved #1 s/旧/q.xlsx path",
        "9 reason #1 s/旧/q.xlsx path “New price.” moved",
        "15 saved #2 s/旧/q.xlsx path",
    ]
    [_, reason, _] = get(desk, file, "bob").entries
    assert reason.file and reason.file.id == moved


def test_a_copy_from_before_the_reason(desk):
    """Its time changes later, which makes another Version with the same bytes. And it
    counts as a copy, so that no other one gets the reason."""
    for on, text in ((2, "Feb"), (5, "Mar")):
        desk.save("s/prices.xlsx", quote(1, text), on)
        desk.send("prices.xlsx", quote(1, text), on + 1)
    beta = desk.save("s/BETA/prices.xlsx", quote(1, "Mar"), 5, who=("carol",))
    [one, *_] = [one for one in desk.ask_all() if isinstance(one, ReasonQuestion)]
    assert one.file.location == "/s"
    me = desk.person("alice")
    desk.store.append(one.because("ACME gets 10 % off.", me, is_shared=True))
    desk.save("s/BETA/prices.xlsx", quote(1, "Mar"), 8, who=("carol",))
    acme = desk.save("s/ACME/prices.xlsx", quote(1, "Mar"), 8, who=("bob",))
    remove(desk, "s/prices.xlsx")
    assert words(desk, beta, "carol") == words(desk, acme) == []


@pytest.mark.parametrize("is_changed", [False, True])
def test_a_next_version_that_begins_as_a_copy(desk, is_changed):
    """If the cell sees it before someone changes it, it can be the first file under a
    new name. So nobody gets the reason in the folder below."""
    send_versions(desk)
    share(desk)
    if not is_changed:
        desk.save("s/q_v2.xlsx", quote(1, "x"), 11, who=BOTH)
    following = desk.save("s/q_v2.xlsx", quote(1, "3"), 12, who=BOTH)
    file, found = move(desk, "s/旧/q.xlsx")
    assert found == words(desk, following) == ["New price."] * is_changed


@pytest.mark.parametrize("before", [["Mar"], ["Mar", "Apr"]])
@pytest.mark.parametrize("is_saved_again", [False, True])
def test_a_copy_beside_from_before_the_reason(desk, before, is_saved_again):
    """It cannot be the first file. But if a run finds these bytes there again, someone
    can have given the first file this name."""
    for on, text in enumerate(before, 1):
        desk.save("s/prices_2026.xlsx", quote(1, text), on)
    price_lists(desk)
    beta = desk.save("s/BETA/prices.xlsx", quote(1, "Mar"), 8, who=("carol",))
    if is_saved_again:
        desk.save("s/prices_2026.xlsx", quote(1, "Mar"), 9)
    remove(desk, "s/prices.xlsx")
    expected = ["ACME gets 10 % off."] * (not is_saved_again)
    assert words(desk, beta, "carol") == expected


def test_a_file_that_is_still_there(desk):
    """Bob can open both. Nothing was moved, so the reason is not about the copy, also
    after the copy has other bytes. If the first folder is open to Alice only, he does
    not get the reason below it either."""
    send_versions(desk)
    share(desk)
    desk.save("s/BETA/q.xlsx", quote(1, "x"), 11, who=BOTH)
    beta = desk.save("s/BETA/q.xlsx", quote(1, "BETA"), 12, who=BOTH)
    assert words(desk, beta) == []
    desk.save("s/q.xlsx", quote(1, "x"), 13)
    assert words(desk, beta) == []
    desk.save("s/q.xlsx", quote(1, "3"), 14)
    assert words(desk, beta) == []


class Folders:
    """Folders on the disk, which the real connector reads. Each letter in lists is a
    person who can open a folder, and `a` is Alice."""

    def __init__(self, desk: Desk, root: Path, lists: dict[str, str]) -> None:
        self.desk = desk
        self.root = root
        self.lists = lists
        for one in lists:
            (root / one[1:]).mkdir(parents=True)
        self.connector = FsConnector(root, account="share", access=self._entries)

    def _entries(self, location: str) -> tuple[AccessEntry, ...] | None:
        who = self.lists.get(location, "")
        entries = (AccessEntry(principal_kind="user", principal=one) for one in who)
        return tuple(entries) or None

    def save(self, name: str, data: bytes, on: int, hour: int = 0) -> None:
        file = self.root / name
        file.write_bytes(data)
        at = datetime.fromisoformat(day(on)).timestamp() + 3600 * hour
        os.utime(file, (at, at))

    def run(self) -> None:
        self.desk.store.run(self.connector, keeps=lambda _: True)
        self.desk.texts.update()

    def principals(self, who: str) -> list[Principal]:
        one = Principal(ids.source_id(CELL, "fs", "share"), "user", who)
        return [*self.desk.principals("alice"), one] if who == "a" else [one]

    def share(self, location: str) -> None:
        """Share a reason about the file in a folder, for the first question."""
        self.desk.texts.update()
        [one, *_] = questions(self.desk.texts, self.desk.reader, self.principals("a"))
        assert isinstance(one, ReasonQuestion) and one.file.location == location
        me = self.desk.person("alice")
        self.desk.store.append(one.because("ACME gets 10 % off.", me, is_shared=True))

    def words(self, who: str, location: str) -> list[str]:
        """The reasons that a person reads at the last file of a folder."""
        [*_, file] = [
            one.id
            for one in self.desk.store.records()
            if isinstance(one, Version) and one.location == location
        ]
        line = timeline(self.desk.texts, self.desk.reader, self.principals(who), file)
        return [each.reason.text for one in line.entries for each in one.reasons]


@pytest.mark.parametrize("is_closed", [False, True])
def test_a_folder_that_is_not_listed(desk, tmp_path, is_closed):
    """The cell cannot tell it from one whose files were moved. So a reason goes to no
    folder above."""
    folders = Folders(desk, tmp_path / "share", {"/s": "ad", "/s/ACME": "a"})
    for on, text in ((7, "Feb"), (10, "Mar")):
        folders.save("s/prices.xlsx", quote(1, text), on)
        folders.save("s/ACME/prices.xlsx", quote(1, text), on, hour=1)
        folders.run()
        desk.send("prices.xlsx", quote(1, text), on + 1)
    folders.share("/s/ACME")
    if is_closed:
        folders.lists["/s/ACME"] = ""
        folders.run()
    else:
        acme = folders.root / "s/ACME"
        acme.chmod(0)
        try:
            folders.run()
        finally:
            acme.chmod(0o755)
        assert folders.connector.unreadable
    assert folders.words("d", "/s") == []


@pytest.mark.parametrize("folder", ["BETA", "ベータ"])
@pytest.mark.parametrize(
    ("steps", "is_told"),
    [
        ("move", True),
        ("copy, run, rename", False),
        ("copy, rename", False),
        ("rename, run, copy back", False),
        ("copy, run, change, run, rename", False),
        # The cell cannot tell this from a file that was deleted.
        ("copy, run, change, rename", True),
        # A run cannot open one of the two.
        ("copy, lock below, rename, run, open below", False),
        ("copy, rename, lock new, run, open new", False),
        # The next version begins as a copy.
        ("next, run, move", False),
        ("next, move", False),
    ],
)
def test_a_new_name_in_the_old_folder(desk, tmp_path, folder, steps, is_told):
    """The copy for BETA does not get the reason about the first file. A run brings the
    files in the order of their paths, so the one in BETA comes before the new name, and
    the one in ベータ after it, whatever was done first."""
    folders = Folders(desk, tmp_path / "share", {"/s": "a", f"/s/{folder}": "d"})
    file = folders.root / "s/prices.xlsx"
    for on, text in ((7, "Feb"), (10, "Mar")):
        folders.save("s/prices.xlsx", quote(1, text), on)
        folders.run()
        desk.send("prices.xlsx", quote(1, text), on + 1)
    folders.share("/s")
    new, below = file.with_name("prices_2026.xlsx"), file.parent / folder / file.name
    do: dict[str, Callable[[], object]] = {
        "run": folders.run,
        "copy": lambda: shutil.copy2(file, below),
        "copy back": lambda: shutil.copy2(new, below),
        "next": lambda: shutil.copy2(file, new),
        "rename": lambda: file.rename(new),
        "move": lambda: file.rename(below),
        "change": lambda: folders.save("s/prices.xlsx", quote(1, "Apr"), 13),
        "lock below": lambda: below.chmod(0),
        "open below": lambda: below.chmod(0o644),
        "lock new": lambda: new.chmod(0),
        "open new": lambda: new.chmod(0o644),
    }
    for step in [*steps.split(", "), "run"]:
        do[step]()
    expected = ["ACME gets 10 % off."] * is_told
    assert folders.words("d", f"/s/{folder}") == expected


@pytest.mark.parametrize("is_late", [False, True])
def test_a_run_during_the_call(desk, monkeypatch, is_late):
    """It saves a second copy below and closes the old file. Either the old file still
    has a list, or the second copy counts."""
    price_lists(desk)
    beta = desk.save("s/BETA/prices.xlsx", quote(1, "Mar"), 8, who=("carol",))
    desk.texts.update()
    whole = timelines._without_a_list

    def run() -> None:
        desk.save("s/ACME/prices.xlsx", quote(1, "Mar"), 9, who=("bob",))
        remove(desk, "s/prices.xlsx")

    def with_a_run(*given: Any) -> set[str]:
        if not is_late:
            run()
        found = whole(*given)
        if is_late:
            run()
        return found

    monkeypatch.setattr(timelines, "_without_a_list", with_a_run)
    given = desk.principals("carol")
    line = timeline(desk.texts, desk.reader, given, beta)
    assert [one.kind for one in line.entries] == ["saved"]


def test_decisions_that_nobody_shared(desk):
    """After a move, neither one of another app nor one that software worked out comes,
    also if the second one has the label of a shared reason. `Reader` shows that one to
    nobody."""
    file = desk.save("s/q.xlsx", quote(1), 5, who=BOTH)
    sent = desk.send("q.xlsx", quote(1), 6)
    [one, other] = [decision(file, desk.person("alice")) for _ in range(2)]
    reason = {"kind": "inferred", "text": "Secret.", "confidence": "low"}
    reason["evidence"] = [{"record_id": sent.id}]
    labels = {"x-shared-reason": True}
    fields = one.fields | {"reason": reason, "labels": labels}
    desk.store.append([replace(one, fields=fields), other])
    assert words(desk, file) == ["Cheaper."]
    moved = desk.save("s/旧/q.xlsx", quote(1), 5, who=BOTH)
    remove(desk, "s/q.xlsx")
    assert words(desk, moved) == []


def test_a_restored_cell(desk, server, new_database, tmp_path, monkeypatch):
    """Nobody sees anything before the first run, which brings the lists."""
    send_versions(desk)
    share(desk)
    file, _ = move(desk, "s/旧/q.xlsx", "+s/q.xlsx")
    before = [lines(desk, file, who) for who in BOTH]
    assert before[1] == [
        "8 saved #1 s/旧/q.xlsx path also s/q.xlsx",
        "9 reason #1 s/旧/q.xlsx path “New price.” moved",
    ]
    desk.store.export(tmp_path / "exports", content=False)
    desk.store.close()
    name = new_database("TEMPLATE template0")
    kept = {"content": tmp_path / "content", "keys": tmp_path / "keys"}
    options = {"app_role": APP, "reader_role": READER, **kept}
    restore_store(conninfo(server, name), tmp_path / "exports", **options)
    with (
        Store(conninfo(server, name, "app"), **kept) as store,
        Reader(conninfo(server, name, READER)) as reader,
    ):
        restored = Desk(store, reader, monkeypatch)
        with pytest.raises(ValueError, match="may see no Version"):
            get(restored, file)
        size = store.size()
        restored.send("q.xlsx", quote(1), 3)
        restored.send("q.xlsx", quote(1, "x"), 9)
        restored.save("s/旧/q.xlsx", quote(1, "x"), 8, who=BOTH)
        restored.save("s/q.xlsx", quote(1, "3"), 14, who=BOTH)
        assert store.size() == size
        assert [lines(restored, file, who) for who in BOTH] == before


# Against a model


@dataclass
class File:
    """What the model knows of a path: what is there now, and in which run the cell got
    each version. A person can do several things between two runs."""

    data: str | None = None
    is_new: bool = False
    """Whether the last run has not seen it."""
    versions: list[tuple[int, str, str]] = field(default_factory=list)
    readers: tuple[str, ...] = ()

    def runs(self, data: str) -> list[int]:
        """The runs that found this content."""
        return [run for run, one, _ in self.versions if one == data]


@dataclass
class Reason:
    run: int
    """The next run after it."""
    path: str
    data: str
    text: str
    record: Any
    is_back: bool = False


def split(path: str) -> tuple[str, str]:
    [folder, _, name] = path.rpartition("/")
    return folder, name


def is_told(files: dict[str, File], one: Reason, who: str, place: str) -> bool:
    """Whether a person reads a reason at a file, as decision 0014 says."""
    if one.is_back or one.path == place:
        return not one.is_back
    old, [there, name] = files[one.path], split(one.path)
    is_changed = old.versions[-1][1] != one.data
    if (who not in old.readers or not is_changed) if old.readers else is_changed:
        return False
    same = {
        path: runs
        for path, file in files.items()
        if path != one.path and (runs := file.runs(one.data))
    }
    below = [
        path
        for path in same
        if split(path)[1] == name and split(split(path)[0])[0] == there
    ]
    beside = [run for path in same if split(path)[0] == there for run in same[path]]
    return (
        below == [place]
        and min(same[place]) >= one.run
        and all(run < one.run for run in beside)
    )


@pytest.mark.parametrize("seed", [7, 9, 12, 16, 29, 34])
def test_moves_against_a_model(desk, seed):
    """Three people open folders. Files are saved, copied, moved, renamed and deleted,
    get a new time, and folders are closed and opened. A run finds what happened since
    the last one, in the order of the paths, and gives all lists at its end, as the one
    for a folder does. The model never asks the store."""
    chance = random.Random(seed)
    people = ("bob", "carol", "dave")
    folders = ("s", "s/old", "s/BETA", "s/old/2025", "t")
    names = ("prices.xlsx", "terms.xlsx")
    contents = {one: quote(1, one) for one in "abc"}
    readers = {
        one: tuple(chance.sample(people, chance.choice([1, 1, 2, 3])))
        for one in folders
    }
    desk.send("x.csv", b"x", 1)
    [me, source] = desk.person("alice"), ids.source_id(CELL, "fixed", "a")
    files: dict[str, File] = {}
    reasons: list[Reason] = []
    closed: set[str] = set()

    class Folder(Fixed):
        def lists_of(self, documents: Any) -> Any:
            return {one: entries(one) for one in documents}

    def entries(path: str) -> tuple[AccessEntry, ...] | None:
        who = files[path].readers if path in files else ()
        found = (AccessEntry(principal_kind="user", principal=one) for one in who)
        return tuple(found) or None

    def put(path: str, data: str) -> None:
        file = files.setdefault(path, File())
        [file.data, file.is_new] = data, True

    def step(run: int) -> None:
        """Do one thing before a run."""
        there = {path: file.data for path, file in sorted(files.items()) if file.data}
        luck = chance.random()
        if not there or luck < 0.16:
            path = f"{chance.choice(folders)}/{chance.choice(names)}"
            return put(path, chance.choice("abc"))
        path = chance.choice(list(there))
        [file, data] = files[path], there[path]
        [folder, name] = split(path)
        below = [one for one in folders if split(one)[0] == folder] or folders
        if luck < 0.48:
            is_move = luck < 0.34
            where = folders if is_move and chance.random() < 0.25 else below
            to = f"{chance.choice(where)}/{name}"
            if to != path:
                file.data = None if is_move else data
                put(to, data)
        elif luck < 0.53:
            put(path, data)
        elif luck < 0.65:
            mark = "next-" if luck < 0.57 else "new-"
            if name in names:
                file.data = data if mark == "next-" else None
                put(f"{folder}/{mark}{name}", data)
                if chance.random() < 0.6:
                    # Before that, someone made a copy.
                    put(f"{chance.choice(below)}/{name}", data)
        elif luck < 0.7:
            closed.symmetric_difference_update({chance.choice(folders)})
        elif luck < 0.72:
            file.data = None
        elif luck < 0.95 or not reasons:
            if file.is_new:
                return
            draft = decision(file.versions[-1][2], me)
            text = f"reason {len(reasons)}"
            said = {"kind": "stated", "text": text, "stated_by": me}
            more = {"reason": said, "labels": {"x-shared-reason": True}}
            [record] = desk.store.append([replace(draft, fields=draft.fields | more)])
            reasons.append(Reason(run, path, data, text, record))
        else:
            one = chance.choice(reasons)
            desk.store.append(take_back(desk.store, one.record, me))
            one.is_back = True

    def find(run: int) -> Iterator[FoundVersion]:
        """Give what a run finds."""
        for path, file in sorted(files.items()):
            if not file.data or not file.is_new:
                continue
            id = ids.version_id(ids.document_id(source, path), str(run))
            file.versions.append((run, file.data, id))
            file.is_new = False
            [folder, name] = split(path)
            fields = {"version": str(run), "filename": name, "location": f"/{folder}"}
            fields |= {"occurred_at": day(1 + run % 28), "access": entries(path) or ()}
            yield found(path, content=contents[file.data], **fields)

    followed = 0
    connector = Folder()
    for run in range(30):
        for _ in range(chance.choice([1, 1, 2, 3])):
            step(run)
        for path, file in files.items():
            is_open = file.data and split(path)[0] not in closed
            file.readers = readers[split(path)[0]] if is_open else ()
        connector.found = list(find(run))
        desk.store.run(connector, keeps=lambda _: False)
        desk.texts.update()
        for path, file in files.items():
            for who in file.readers:
                told = Counter(words(desk, file.versions[-1][2], who))
                expected = [one for one in reasons if is_told(files, one, who, path)]
                assert told == Counter(one.text for one in expected), (path, who)
                followed += sum(one.path != path for one in expected)
    assert followed


@pytest.mark.parametrize("seed", [1, 2, 5, 7, 9, 12])
def test_the_same_timeline_without_what_is_hidden(two, seed, monkeypatch):
    """The second cell never had the files, the mails and the answers of Bob that Alice
    cannot read. The answer "different files" is left out: decision 0011 accepts that
    she can notice it. So is a shared reason after a move: see decision 0014."""
    chance = random.Random(seed)
    if seed % 2:
        monkeypatch.setattr(timelines, "_SHOWN", 2)
        monkeypatch.setattr(timelines, "_LOOKED", 3)
    changes = [(), ("x",), ("y",), ("z", "w")]
    contents = [
        quote(number, *changed, style=style)
        for number in (1, 2)
        for changed in changes
        for style in (0, 1)
    ]
    owner: dict[str, tuple[str, ...]] = {}
    at: dict[str, bytes] = {}
    saved: list[list[str]] = [[], []]
    two[0].today("2026-03-25T00:00:00Z")

    def cells(who: tuple[str, ...]) -> list[tuple[list[str], Desk]]:
        """The cells that get something, each with the files that it has."""
        both = list(zip(saved, two, strict=True))
        return both if "alice" in who else both[:1]

    def save(path: str, data: bytes, on: int) -> None:
        at[path] = data
        for files, cell in cells(owner[path]):
            files.append(cell.save(path, data, on, who=owner[path]))

    def pdf(name: str) -> bytes:
        return b"%PDF " + name.encode() + bytes([chance.choice(b"123")])

    readers = [("alice",), ("bob",), BOTH, BOTH, BOTH]
    folders = ("s", "s/old", "s/x")
    for on in range(1, 23):
        luck = chance.random()
        books = [one for one in sorted(at) if one.endswith("x")]
        if luck < 0.5 and at:
            who = chance.choice(BOTH)
            mine = [one for one in sorted(at) if who in owner[one]]
            if not mine:
                continue
            place = chance.choice(mine)
            [name, data] = split(place)[1], at[place]
            if chance.random() < 0.2:
                data = chance.choice(contents)
            if chance.random() < 0.4 and name.endswith("x"):
                name = f"{name[:-5]}.pdf"
                data = pdf(name)
            for _, cell in cells((who,)):
                cell.send(name, data, on, owner=who)
        elif luck > 0.75 and books:
            place = f"{chance.choice(books)[:-5]}.pdf"
            owner.setdefault(place, chance.choice(readers))
            save(place, pdf(split(place)[1]), on)
        else:
            name = chance.choice(["a_v1", "a_v2", "a_v3", "c"])
            place = f"{chance.choice(folders)}/{name}.xlsx"
            owner.setdefault(place, chance.choice(readers))
            save(place, chance.choice(contents), on)

    def reply(cell: Desk, one: Any, who: str, luck: float, text: str) -> list[Draft]:
        me = cell.person(who)
        if isinstance(one, FileQuestion):
            drafts = one.yes(me) if luck < 0.6 else one.no(me)
        elif luck < 0.2 and one.is_other_file and who == "alice":
            drafts = one.different_files(me)
        else:
            drafts = one.because(text, me, is_shared=who == "alice" and luck < 0.8)
        cell.store.append(drafts)
        return drafts

    def told(cell: Desk, version: str) -> Any:
        line = get(cell, version)
        entries = [
            (shown(one), one.event and one.event.id, one.question and one.question.key)
            for one in line.entries
        ]
        return entries, [one.id for one in line.others], line.has_more, line.people

    for turn in range(6):
        for cell in two:
            cell.texts.update()
        for one in questions(two[0].texts, two[0].reader, two[0].principals("bob"))[:3]:
            copy_answer(two, reply(two[0], one, "bob", chance.random(), "Bob."))
        [luck, place] = chance.random(), chance.random()
        for cell in two:
            for one in cell.ask_all()[:1]:
                reply(cell, one, "alice", luck, f"Alice {turn}.")
        if turn > 2 and luck < 0.7:
            old = chance.choice(sorted(at))
            to = f"{chance.choice(folders)}/{split(old)[1]}"
            if to != old and owner.setdefault(to, owner[old]) == owner[old]:
                save(to, at.pop(old), 23 + turn)
                for _, cell in cells(owner[old]):
                    remove(cell, old)
        elif turn > 2:
            for files, cell in zip(saved, two, strict=True):
                target = saved[1][int(place * len(saved[1]))]
                assert target in files
                if not timelines._why_no_text(cell.store, target):
                    me = cell.person("alice")
                    cell.store.destroy([target], actor_id=me, policy=REQUEST)
        seen = [
            sorted(
                one.id
                for one in cell.reader.records(cell.principals("alice"))
                if isinstance(one, Version)
            )
            for cell in two
        ]
        assert seen[0] == seen[1]
        for version in chance.sample(seen[0], min(10, len(seen[0]))):
            [first, second] = (told(cell, version) for cell in two)
            assert first == second, (turn, version)
