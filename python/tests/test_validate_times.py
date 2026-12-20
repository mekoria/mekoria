"""The note `time-order`: where the times do not agree with the order of the records."""

import json
import random
import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import pytest
from honest_cell import DAY, HOUR, HonestCell, timestamp
from spec_support import leaf_hash, tree_root
from test_validate_faults import change_lines, records_of

from mekoria.validate import validate

MANIFEST = "data/manifest.json"
NEIGHBOUR = "its recorded_at is earlier than that of the record before it"
LATER = "its recorded_at is later than the created_at of {}, which comes after it"
BACKDATED = (
    "its recorded_at is earlier than the created_at of {}, which comes before it"
)
DESTROYED_LATER = "its occurred_at is later than its recorded_at"
DESTROYED_BEFORE = (
    "its occurred_at is earlier than the created_at of {}, which comes before it"
)
FOR_ANOTHER = ", for this or another export or checkpoint"


def notes_of(paths, **options) -> list[tuple[str, str, str]]:
    """Return the export, the place and the message of each note on times."""
    report = validate(paths, **options)
    assert report.failed == []
    notes = [one for one in report.notes if one.name == "time-order"]
    return [(one.export, one.where, one.message) for one in notes]


def checkpoint(cell: HonestCell, time: int | None = None) -> dict:
    """Return the checkpoint that a cell makes, at a time that its clock says."""
    leaves = [leaf_hash(record) for record in cell.records.values()]
    return {
        "spec_version": "0.2",
        "cell_id": cell.id,
        "created_at": timestamp(cell.clock if time is None else time),
        "size": len(leaves),
        "root": tree_root(leaves),
    }


def fewer(one, other) -> tuple[str, str, str]:
    """Return the note on an export that is later than one with more records."""
    sizes = [export.manifest["tree"]["size"] for export in (one, other)]
    message = (
        f"export {one.id} is later than export {other.id}, and its record tree has "
        f"fewer records, {sizes[0]} and not {sizes[1]}"
    )
    return str(one.path), MANIFEST, message


def test_records_whose_times_step_back(tmp_path):
    cell = HonestCell(tmp_path)
    cell.clock = 10 * DAY
    # The third one is earlier than the first one, and not than the second one.
    for number, step in enumerate([0, -DAY, HOUR, DAY, 0, -1, -1, DAY]):
        cell.clock += step
        cell.source(str(number))
    ids = list(cell.records)
    first = cell.export()
    # The time goes back to one that is later than some before it.
    cell.clock -= 1
    ids.append(cell.source("next")["id"])
    second = cell.export(first)

    within = (str(first.path), ids[1], f"{NEIGHBOUR} (the same in 2 more records)")
    assert notes_of([first.path]) == [within]
    assert notes_of([first.path, second.path]) == [
        within,
        # The record before is in the export before.
        (str(second.path), ids[8], NEIGHBOUR),
        (str(first.path), ids[7], LATER.format(f"export {second.id}")),
        (str(second.path), ids[8], BACKDATED.format(f"export {first.id}")),
        fewer(first, second),
    ]


@pytest.mark.parametrize(
    ("number", "end"),
    [
        (1, ""),
        (2, f" (the same in 1 more record{FOR_ANOTHER})"),
        (4, f" (the same in 3 more records{FOR_ANOTHER})"),
    ],
)
def test_records_that_are_later_than_their_export(number, end, tmp_path):
    cell = HonestCell(tmp_path)
    cell.source("first")
    cell.clock += 1
    late = [cell.source(str(n)) for n in range(number)]
    cell.clock -= 1
    export = cell.export()

    message = LATER.format(f"export {export.id}") + end
    assert notes_of([export.path]) == [(str(export.path), late[0]["id"], message)]


def test_a_note_on_records_that_do_not_agree_with_different_exports(tmp_path):
    """The second record comes after the export that the note names. It is later than
    the other one only, so the note does not say that it is later than both."""
    cell = HonestCell(tmp_path)
    cell.clock = 5 * DAY
    late = cell.source("first")
    cell.clock = 2 * DAY
    first = cell.export()
    cell.clock = 9 * DAY
    cell.source("second")
    cell.clock = 6 * DAY
    paths = [first.path, cell.export().path]

    found = [note for note in notes_of(paths) if note[0] == str(paths[1])]

    end = f" (the same in 1 more record{FOR_ANOTHER})"
    message = LATER.format(f"export {first.id}") + end
    assert found == [(str(paths[1]), late["id"], message)]


def test_a_record_that_is_later_than_a_checkpoint_before_it_was_exported(tmp_path):
    """The clock was ahead, and then right again. No other record shows it."""
    cell = HonestCell(tmp_path)
    cell.source("first")
    cell.clock += 9 * DAY
    late = cell.source("second")
    made = checkpoint(cell, 2 * DAY)
    path = cell.export().path

    assert notes_of([path]) == []
    message = LATER.format(f"the checkpoint of {made['created_at']}")
    assert notes_of([path], checkpoints=[made]) == [(str(path), late["id"], message)]


@pytest.mark.parametrize("by_checkpoint", [True, False])
def test_a_record_that_is_dated_before_what_it_comes_after(by_checkpoint, tmp_path):
    """The record before it is older still, so the two records agree."""
    cell = HonestCell(tmp_path)
    cell.source("first")
    cell.clock = 10 * DAY
    first, made = cell.export(), checkpoint(cell)
    cell.clock = 5 * DAY
    late = cell.source("second")
    cell.clock = 11 * DAY
    whole, next_one = cell.export(), cell.export(first)

    name = f"export {first.id}"
    if by_checkpoint:
        name = f"the checkpoint of {made['created_at']}"
        paths, options = [whole.path], {"checkpoints": [made]}
    else:
        paths, options = [first.path, next_one.path], {}
    expected = (str(paths[-1]), late["id"], BACKDATED.format(name))
    assert notes_of(paths, **options) == [expected]
    assert notes_of([whole.path]) == []
    # The two exports do not have to be in one run.
    if not by_checkpoint:
        assert notes_of([whole.path, first.path]) == [
            (str(whole.path), late["id"], BACKDATED.format(name))
        ]


def destroyed(tmp_path, *, occurred: int, first: int, recorded: int):
    """Return two exports, and the Tombstone that is in the second one."""
    cell = HonestCell(tmp_path)
    source = cell.source()
    person = cell.person(source, "a@example.com")
    version = cell.version(cell.document(source, "x"), "1")
    cell.clock = first
    before = cell.export()
    cell.clock = recorded
    tombstone = cell.destroy(person, version)
    tombstone["occurred_at"] = timestamp(occurred)
    cell.clock = max(cell.clock, occurred)
    return before, cell.export(before), tombstone


def test_a_tombstone_that_says_that_the_content_was_destroyed_later(tmp_path):
    """The check `tombstone-early` needs the time, so it could be made up."""
    before, after, tombstone = destroyed(
        tmp_path, first=2 * DAY, recorded=3 * DAY, occurred=3 * DAY + 1
    )
    assert notes_of([before.path, after.path]) == [
        (str(after.path), tombstone["id"], DESTROYED_LATER)
    ]


def test_a_tombstone_that_says_that_an_earlier_export_had_no_content(tmp_path):
    """The cell wrote the export after it destroyed the content (section 7.3)."""
    before, after, tombstone = destroyed(
        tmp_path, first=2 * DAY, recorded=3 * DAY, occurred=2 * DAY - 1
    )
    message = DESTROYED_BEFORE.format(f"export {before.id}")
    assert notes_of([before.path, after.path]) == [
        (str(after.path), tombstone["id"], message)
    ]


def test_a_checkpoint_says_nothing_about_when_content_was_destroyed(tmp_path):
    """It holds no content, and a cell can make one between the two."""
    cell = HonestCell(tmp_path)
    source = cell.source()
    person = cell.person(source, "a@example.com")
    version = cell.version(cell.document(source, "x"), "1")
    cell.clock = 3 * DAY
    made = checkpoint(cell)
    tombstone = cell.destroy(person, version)
    tombstone["occurred_at"] = timestamp(2 * DAY)

    assert notes_of([cell.export().path], checkpoints=[made]) == []


def test_times_that_are_the_same(tmp_path):
    cell = HonestCell(tmp_path)
    source = cell.source()
    person = cell.person(source, "a@example.com")
    version = cell.version(cell.document(source, "x"), "1")
    first, made = cell.export(), [checkpoint(cell)]
    cell.destroy(person, version)
    made.append(checkpoint(cell))
    paths = [first.path, cell.export(first).path, cell.export().path]

    assert notes_of(paths, checkpoints=made) == []


def test_the_order_is_not_known(tmp_path):
    cell = HonestCell(tmp_path)
    for number in range(3):
        cell.clock -= HOUR
        cell.source(str(number))
    first = cell.export()
    change = {"seq": 1}
    change_lines(first.path, "records/source.jsonl", lambda r: r[0].update(change))

    report = validate([first.path])

    assert "tree-seq" in {one.name for one in report.failed}
    assert "time-order" not in {one.name for one in report.notes}


def test_the_order_is_not_known_in_one_of_two_runs(tmp_path):
    """The notes are for a run (section 8.6). The first export is in both runs, and
    only the second export has two records with one seq."""
    cell = HonestCell(tmp_path)
    cell.clock = 5 * DAY
    late = cell.source("1")
    cell.clock = 3 * DAY
    early = cell.source("2")
    first = cell.export()
    cell.clock = 6 * DAY
    for number in "34":
        cell.source(number)
    paths = [first.path] + [cell.export(first).path for _ in range(2)]
    noted = [
        (str(first.path), early["id"], NEIGHBOUR),
        (str(first.path), late["id"], LATER.format(f"export {first.id}")),
    ]
    assert notes_of(paths) == notes_of(paths[:1]) == noted

    def change(lines):
        lines[0]["seq"] = lines[1]["seq"]

    change_lines(paths[1], "records/source.jsonl", change)
    for chosen, expected in ((paths[:2], []), (paths, noted)):
        report = validate(chosen)
        failed = {one.export for one in report.failed if one.name == "tree-seq"}
        assert failed == {str(paths[1])}
        found = [one for one in report.notes if one.name == "time-order"]
        assert [(one.export, one.where, one.message) for one in found] == expected


def test_an_export_in_a_run_without_an_order_is_compared_with_others(tmp_path):
    """Its own records have no known place. Its `tree.size` still says which records of
    another run come before it, and only its `created_at` disagrees with them."""
    cell = HonestCell(tmp_path)
    cell.clock = 3 * DAY
    ids = [cell.source("1")["id"]]
    cell.clock = 4 * DAY
    first = cell.export()
    ids += [cell.source(number)["id"] for number in "23"]
    good = cell.export(first)
    cell.clock = 2 * DAY
    bad = cell.export(first)
    assert notes_of([first.path, good.path]) == []

    def change(lines):
        lines[0]["seq"] = lines[1]["seq"]

    change_lines(bad.path, "records/source.jsonl", change)
    report = validate([first.path, good.path, bad.path])

    failed = {one.export for one in report.failed if one.name == "tree-seq"}
    assert failed == {str(bad.path)}
    found = [one for one in report.notes if one.name == "time-order"]
    later = LATER.format(f"export {bad.id}")
    assert sorted((one.export, one.where, one.message) for one in found) == sorted(
        [
            (str(first.path), ids[0], later),
            fewer(first, bad),
            (
                str(good.path),
                ids[1],
                f"{later} (the same in 1 more record{FOR_ANOTHER})",
            ),
        ]
    )


def test_an_export_of_another_cell(tmp_path):
    """The clocks of two cells have nothing to do with each other."""
    cell, other = HonestCell(tmp_path), HonestCell(tmp_path, seed=1)
    cell.source()
    cell.clock += DAY
    first = cell.export()
    for number in range(2):
        other.source(str(number))
    second = other.export(first)
    assert second.created < first.created

    report = validate([first.path, second.path])

    assert "series-cell" in {one.name for one in report.failed}
    assert "time-order" not in {one.name for one in report.notes}


def test_exports_that_do_not_agree_on_the_time(tmp_path):
    """The last records are gone from a later export, or the clock was wrong. The
    records do not show it."""
    cell = HonestCell(tmp_path)
    cell.source("1")
    shorter = [cell.export()]
    cell.clock += DAY
    cell.source("2")
    whole = cell.export()
    last = cell.source("3")
    longest = cell.export()
    del cell.records[last["id"]]
    cell.clock += DAY
    shorter += [cell.export(), cell.export()]

    paths = [one.path for one in (*shorter, whole, longest)]
    # Two exports are later than the one with the most records. The first one of all
    # is earlier, and the one at the same time is not later. The last record is dated
    # before the two exports that do not have it.
    expected = [fewer(one, longest) for one in shorter[1:]]
    for chosen in (paths, paths[::-1]):
        found = notes_of(chosen)
        assert sorted(one for one in found if one[1] == MANIFEST) == sorted(expected)
        [other] = [one for one in found if one[1] != MANIFEST]
        assert other[:2] == (str(longest.path), last["id"])


# The list in section 8.6, read with no thought for speed


def time(text: str) -> datetime:
    return datetime.fromisoformat(text)


def expected_notes(paths: list[Path], checkpoints: list[dict]) -> dict:
    """Return the ids of the records that each kind of note is on, by the export and
    the kind. For the last kind they are the sizes of what is later."""
    exports = []
    for path in paths:
        manifest = json.loads((path / MANIFEST).read_bytes())
        exports.append((str(path), manifest, records_of(path)))
    written = [(m["tree"]["size"], m["created_at"], path) for path, m, _ in exports]
    made = [(one["size"], one["created_at"], None) for one in checkpoints]
    found = defaultdict(list)
    for path, manifest, records in exports:
        # The records of the series so far, which the run holds.
        series, named = list(records), manifest
        while named := next(
            (
                one
                for one in exports
                if one[1]["export_id"] == named["scope"].get("previous_export_id")
            ),
            None,
        ):
            series += named[2]
            named = named[1]
        for record in records:
            seq, recorded = record["seq"], time(record["recorded_at"])
            earlier = [one for one in series if one["seq"] < seq]
            if earlier:
                before = max(earlier, key=lambda one: one["seq"])
                if recorded < time(before["recorded_at"]):
                    found[path, NEIGHBOUR].append(record["id"])
            if any(size > seq and recorded > time(t) for size, t, _ in written + made):
                found[path, LATER].append(record["id"])
            if any(size <= seq and recorded < time(t) for size, t, _ in written + made):
                found[path, BACKDATED].append(record["id"])
            if record["type"] == "tombstone":
                occurred = time(record["occurred_at"])
                if occurred > recorded:
                    found[path, DESTROYED_LATER].append(record["id"])
                if any(size <= seq and occurred < time(t) for size, t, _ in written):
                    found[path, DESTROYED_BEFORE].append(record["id"])
    for size, created, path in written + made:
        if any(size < n and time(created) > time(t) for n, t, _ in written + made):
            found[path, MANIFEST].append(size)
    return found


KINDS = (NEIGHBOUR, LATER, BACKDATED, DESTROYED_LATER, DESTROYED_BEFORE)


@pytest.mark.parametrize("seed", range(40))
def test_the_notes_are_those_that_the_spec_lists(seed, tmp_path):
    rng = random.Random(seed)
    cell = HonestCell(tmp_path, seed)
    source = cell.source()
    person = cell.person(source, "a@example.com")
    document = cell.document(source, "x")
    exports, checkpoints, versions = [cell.export()], [], []
    for number in range(rng.randrange(6, 30)):
        # The datetime type of Python has no nanoseconds.
        step = rng.choice([0, 1000, HOUR, HOUR, DAY, -HOUR])
        cell.clock = max(0, cell.clock + step)
        action = rng.randrange(6)
        if action < 2:
            versions.append(cell.version(document, str(number)))
        elif action == 2 and versions:
            tombstone = cell.destroy(person, versions.pop())
            if rng.random() < 0.6:
                other = max(0, cell.clock + rng.choice([HOUR, -HOUR, -DAY]))
                tombstone["occurred_at"] = timestamp(other)
        elif action == 3:
            checkpoints.append(checkpoint(cell))
        else:
            exports.append(cell.export(rng.choice([*exports, None])))
    some = rng.sample(exports, rng.randint(1, len(exports)))
    for chosen in (exports, some):
        paths = [export.path for export in chosen]
        found = notes_of(paths, checkpoints=checkpoints)
        expected = expected_notes(paths, checkpoints)

        on_manifests = [one for one in found if one[1] == MANIFEST]
        for export in chosen:
            path = str(export.path)
            own = f"export {export.id} is later than "
            is_noted = any(message.startswith(own) for *_, message in on_manifests)
            assert is_noted == ((path, MANIFEST) in expected)
        # Checkpoints with one size and one time have the same note.
        made = [m for *_, m in on_manifests if m.startswith("the checkpoint of ")]
        assert bool(made) == ((None, MANIFEST) in expected)
        assert len(made) <= len(expected.get((None, MANIFEST), []))

        on_records = {}
        for path, id, message in found:
            if id == MANIFEST:
                continue
            [kind] = [
                kind
                for kind in KINDS
                if re.match(re.escape(kind).replace(r"\{\}", ".+"), message)
            ]
            another = FOR_ANOTHER if "{}" in kind else ""
            if kind == DESTROYED_BEFORE:
                another = ", for this or another export"
            end = rf" \(the same in (\d+) more records?{another}\)$"
            more = re.search(end, message)
            assert bool(more) == message.endswith(")")
            assert (path, kind) not in on_records
            on_records[path, kind] = (id, int(more[1]) + 1 if more else 1)
        assert on_records == {
            key: (ids[0], len(ids))
            for key, ids in expected.items()
            if key[1] != MANIFEST
        }
