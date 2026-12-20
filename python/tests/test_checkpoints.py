"""Checkpoints: what the validator compares with them, and what they show."""

import json
import tracemalloc
from pathlib import Path

import pytest
from bag_writer import json_file, seal, sha512, write, write_bag
from golden_bag import GOLDEN_BAG
from honest_cell import DAY, HOUR, HonestCell, timestamp
from spec_support import UUID_V7, leaf_hash, tree_root
from test_validate_faults import records_of

from mekoria.cli import CHECKPOINT_BYTES, main
from mekoria.export import Export
from mekoria.validate import validate

MANIFEST = "data/manifest.json"


class Scene:
    """Two exports of a cell that wrote at four times, with a checkpoint of each.

    The first export covers records 0 to 4, and the second one records 5 to 7.
    """

    def __init__(self, directory: Path, **options) -> None:
        self.cell = cell = HonestCell(directory)
        source = cell.source()
        person = cell.person(source, "a@example.com")
        quote = cell.document(source, "quote")
        self.right = [self.checkpoint(0, 0), self.checkpoint(3, cell.clock)]
        cell.clock += HOUR
        one = cell.version(quote, "1", b"one")
        cell.event(person, one)
        self.right.append(self.checkpoint(5, cell.clock))
        cell.clock += HOUR
        first = cell.export(**options)
        cell.clock += DAY
        two = cell.version(quote, "2", b"two")
        self.right.append(self.checkpoint(6, cell.clock))
        cell.clock += HOUR
        cell.edge(two, one)
        cell.event(person, two)
        self.right.append(self.checkpoint(8, cell.clock))
        cell.clock += HOUR
        self.paths = [first.path, cell.export(first, **options).path]
        self.right.append(self.checkpoint(8, cell.clock + DAY))
        self.ids = list(cell.records)

    def checkpoint(self, size: int, time: int) -> dict:
        records = list(self.cell.records.values())[:size]
        return {
            "spec_version": "0.2",
            "cell_id": self.cell.id,
            "created_at": timestamp(time),
            "size": size,
            "root": tree_root([leaf_hash(record) for record in records]),
        }


@pytest.fixture
def s(tmp_path) -> Scene:
    return Scene(tmp_path)


def failures(paths, *checkpoints) -> set[tuple[str, str]]:
    """Return the check and the place of each failure."""
    report = validate(paths, checkpoints=checkpoints)
    return {(finding.name, finding.where) for finding in report.failed}


def not_made(paths, *checkpoints) -> list[str]:
    """Return why tree-checkpoint was not made."""
    report = validate(paths, checkpoints=checkpoints)
    assert report.failed == [] and report.result == "incomplete"
    return [one.reason for one in report.not_made if one.name == "tree-checkpoint"]


def test_right_checkpoints(s):
    assert validate(s.paths, checkpoints=s.right).result == "valid"
    for checkpoint in s.right:
        assert validate(s.paths, checkpoints=[checkpoint]).result == "valid"
    # Those up to its size are all that one export can be compared with.
    assert validate(s.paths[:1], checkpoints=s.right[:3]).result == "valid"


def test_the_checkpoint_that_an_export_gives(s):
    for path in s.paths:
        manifest = Export(path).manifest
        checkpoint = manifest.checkpoint().to_dict()
        assert checkpoint["size"] == manifest.tree.size
        assert validate(s.paths, checkpoints=[checkpoint]).result == "valid"


FIRST, SECOND = DAY + 2 * HOUR, 2 * DAY + 4 * HOUR
"""When the cell wrote the exports. They cover 5 records and 8 records."""


@pytest.mark.parametrize(
    ("size", "time", "noted"),
    [
        (4, FIRST + 1, {0}),
        (4, FIRST, set()),
        (6, FIRST, set()),
        (6, FIRST - 1, {0}),
        (7, SECOND, set()),
        (7, SECOND + 1, {1}),
        # It has more records than the first export and fewer than the second one.
        (6, 30 * DAY, {1}),
        # The size is that of an export.
        (5, SECOND, set()),
        (5, SECOND + 1, {1}),
        (8, FIRST, set()),
        (8, FIRST - 1, {0}),
    ],
)
def test_a_checkpoint_at_another_time(s, size, time, noted):
    """A clock was wrong, or the checkpoint has fewer records than it must. Its root
    is right, so the result is valid."""
    checkpoint = s.checkpoint(size, time)
    report = validate(s.paths, checkpoints=[checkpoint])

    assert report.result == "valid"
    found = on_times(report)
    assert [one.export for one in found] == [str(s.paths[n]) for n in sorted(noted)]
    assert all(checkpoint["created_at"] in one.message for one in found)


def on_times(report) -> list:
    """Return the notes on the times of the exports and the checkpoints. Those on the
    times of the records are in test_validate_times.py."""
    notes = [one for one in report.notes if one.name == "time-order"]
    return [one for one in notes if one.where == MANIFEST]


def test_the_message_for_a_checkpoint_at_another_time(s):
    first, second = (path.name for path in s.paths)

    def notes(size: int, time: int) -> list[str]:
        report = validate(s.paths, checkpoints=[s.checkpoint(size, time)])
        return [one.message for one in on_times(report)]

    end = "and its record tree has fewer records"
    early, late = timestamp(FIRST - 1), timestamp(SECOND + 1)
    assert notes(6, FIRST - 1) == [
        f"export {first} is later than the checkpoint of {early}, {end}, 5 and not 6"
    ]
    assert notes(6, SECOND + 1) == [
        f"the checkpoint of {late} is later than export {second}, {end}, 6 and not 8"
    ]


def test_two_checkpoints_that_do_not_agree_on_the_time(s):
    """The exports cover no more than the two, and were written before them."""
    s.cell.source("another")
    more, same = s.checkpoint(9, SECOND + 2), s.checkpoint(8, SECOND + 1)
    fewer = s.checkpoint(8, SECOND + 3)

    report = validate(s.paths, checkpoints=[fewer, more, same])

    assert report.failed == [] and report.result == "incomplete"
    [note] = on_times(report)
    assert note.export == str(s.paths[-1])
    assert note.message == (
        f"the checkpoint of {fewer['created_at']} is later than the checkpoint of "
        f"{more['created_at']}, and its record tree has fewer records, 8 and not 9"
    )


@pytest.mark.parametrize("place", range(6))
def test_a_wrong_root(s, place):
    wrong = s.right[place] | {"root": f"sha512:{sha512(b'another')}"}
    assert failures(s.paths, wrong) == {("tree-checkpoint", MANIFEST)}
    # It is found beside right ones too.
    assert failures(s.paths, *s.right, wrong) == {("tree-checkpoint", MANIFEST)}


def test_a_checkpoint_says_nothing_about_later_records(tmp_path):
    s = Scene(tmp_path / "one")
    s.cell.records[s.ids[6]]["salt"] = "0" * 64
    changed = [s.cell.export().path]
    assert validate(changed, checkpoints=s.right[:4]).result == "valid"
    for checkpoint in s.right[4:]:
        assert failures(changed, checkpoint) == {("tree-checkpoint", MANIFEST)}


def test_a_root_that_the_exports_do_not_give(s):
    reason = "the run does not give the root of the first {} records"
    # A checkpoint from after the last export.
    s.cell.clock += 2 * DAY
    s.cell.source("another")
    later = s.checkpoint(9, s.cell.clock)
    assert not_made(s.paths, later) == [reason.format(9)]
    assert not_made(s.paths, *s.right, later) == [reason.format(9)]
    # The second export has one hash for the first four records.
    assert not_made(s.paths[1:], s.right[1]) == [reason.format(3)]
    # Its time is before the exports, so they lack records or a clock was wrong.
    early = s.checkpoint(9, DAY)
    assert not_made(s.paths, early) == [reason.format(9)]
    noted = on_times(validate(s.paths, checkpoints=[early]))
    assert [one.export for one in noted] == [str(path) for path in s.paths]


def test_a_note_says_how_far_the_checkpoints_reach(s):
    def reach(*checkpoints) -> list[str]:
        report = validate(s.paths, checkpoints=checkpoints)
        found = [one for one in report.notes if one.name == "checkpoint-reach"]
        assert all(one.export == str(s.paths[-1]) for one in found)
        assert all(one.where == MANIFEST for one in found)
        return [one.message for one in found]

    assert reach() == reach(s.right[-1]) == reach(*s.right) == []
    message = "the largest checkpoint that was compared covers {} of the 8 records"
    assert reach(s.right[0]) == [message.format(0)]
    assert reach(*s.right[:3]) == [message.format(5)]
    # One that cannot be compared shows nothing.
    assert reach(s.right[3], s.checkpoint(9, s.cell.clock + DAY)) == [message.format(6)]
    assert reach(s.checkpoint(9, s.cell.clock + DAY)) == []


def test_a_failure_says_which_checkpoint_it_is(s):
    wrong = [one | {"root": s.right[0]["root"]} for one in s.right[3:5]]
    report = validate(s.paths, checkpoints=[*s.right, *wrong])
    assert len(report.failed) == 2
    for checkpoint, finding in zip(wrong, report.failed, strict=True):
        assert checkpoint["created_at"] in finding.message


def test_the_last_export_alone_gives_the_root_of_the_one_before(s):
    for checkpoint in s.right[2:]:
        assert not_made(s.paths[1:], checkpoint) == []


def test_a_hash_that_covers_both_sides_of_a_checkpoint(tmp_path):
    """The filter leaves out the last four of eight records."""
    s = Scene(tmp_path / "other")
    s.cell = cell = HonestCell(tmp_path)
    source = cell.source()
    right = []
    for number in range(7):
        labels = {"confidentiality": "restricted"} if number > 2 else None
        cell.document(source, str(number), labels)
        right.append(s.checkpoint(number + 2, cell.clock))
        cell.clock += HOUR
    path = cell.export(keep=lambda record: not record["labels"]).path
    lines = (path / "data/tree.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["count"] for line in lines] == [4]
    reason = "the run does not give the root of the first {} records"
    for checkpoint in right:
        size = checkpoint["size"]
        if 4 < size < 8:
            assert not_made([path], checkpoint) == [reason.format(size)]
        else:
            assert validate([path], checkpoints=[checkpoint]).result == "valid"


def test_checkpoints_of_two_cells(tmp_path):
    one, two = Scene(tmp_path / "one"), Scene(tmp_path / "two")
    two.cell = HonestCell(tmp_path / "two", seed=1)
    two.cell.source()
    # It is later than the other cell's exports, and covers fewer records.
    two.cell.clock += 30 * DAY
    other = two.cell.export().path
    both = [one.right[-1], two.checkpoint(1, two.cell.clock)]
    assert both[0]["cell_id"] != both[1]["cell_id"]
    report = validate([*one.paths, other], checkpoints=both)
    assert report.result == "valid"
    assert "time-order" not in {note.name for note in report.notes}
    with pytest.raises(ValueError, match=f"of cell {two.cell.id}, and no export is"):
        validate(one.paths, checkpoints=both)


def test_an_export_with_no_usable_manifest(s):
    write(s.paths[0] / MANIFEST, "{")
    seal(s.paths[0])
    for checkpoint in (s.right[0], s.right[0] | {"cell_id": UUID_V7}):
        report = validate(s.paths[:1], checkpoints=[checkpoint])
        assert {finding.name for finding in report.failed} == {"manifest-schema"}
        assert "tree-checkpoint" in {one.name for one in report.not_made}


@pytest.mark.parametrize(
    "change",
    [
        {"size": -1},
        {"size": True},
        {"size": 1.5},
        {"root": "sha512:00"},
        {"root": None},
        {"created_at": "2026-02-30T00:00:00Z"},
        {"spec_version": "0.1"},
        {"note": "x"},
    ],
)
def test_what_is_not_a_checkpoint(s, change, tmp_path, capsys):
    wrong = s.right[0] | change
    with pytest.raises(ValueError, match="not a checkpoint of this spec version"):
        validate(s.paths, checkpoints=[wrong])
    file = tmp_path / "wrong.json"
    write(file, json_file(wrong))
    assert main(["validate", "--checkpoint", str(file), str(s.paths[0])]) == 2
    assert capsys.readouterr().err.startswith(f"mekoria validate: {file}: ")


def test_a_checkpoint_with_values_that_cannot_be_compared(s):
    """json.loads gives such values, and the command refuses them before."""
    deep: list = []
    for _ in range(5_000):
        deep = [deep]
    for change in (
        {"size": 2**53},
        {"size": 10**400},
        {"size": float("inf")},
        {"size": float("nan")},
        {"root": deep},
        {"root": "\ud800"},
    ):
        with pytest.raises(ValueError, match="not a checkpoint of this spec version"):
            validate(s.paths, checkpoints=[s.right[0] | change])


def test_the_message_for_a_long_name_is_short(s):
    wrong = s.right[0] | {"x" * 100_000: 1}
    with pytest.raises(ValueError, match="not a checkpoint of this spec") as caught:
        validate(s.paths, checkpoints=[wrong])
    assert len(str(caught.value)) < 400


def test_a_file_of_the_largest_size(s, tmp_path, capsys):
    file = tmp_path / "padded.json"
    text = json.dumps(s.right[2])
    command = ["validate", "--checkpoint", str(file), str(s.paths[0])]
    write(file, text.ljust(CHECKPOINT_BYTES))
    assert main(command) == 0
    write(file, text.ljust(CHECKPOINT_BYTES + 1))
    assert main(command) == 2
    message = f"{file}: a JSON text is over {CHECKPOINT_BYTES} bytes"
    assert message in capsys.readouterr().err


def test_only_the_start_of_a_large_file_is_read(s, tmp_path, capsys):
    large = tmp_path / "large.json"
    with large.open("wb") as file:
        file.truncate(64 * CHECKPOINT_BYTES)
    tracemalloc.start()
    status = main(["validate", "--checkpoint", str(large), str(s.paths[0])])
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert status == 2
    assert f"{large}: a JSON text is over " in capsys.readouterr().err
    assert peak < 4 * CHECKPOINT_BYTES


def test_one_checkpoint_is_not_a_list_of_them(s):
    with pytest.raises(TypeError, match="checkpoints is one checkpoint"):
        validate(s.paths, checkpoints=s.right[0])
    with pytest.raises(TypeError, match="is a JSON object, not a str"):
        validate(s.paths, checkpoints=["x"])


def test_the_command_with_checkpoints(s, tmp_path, capsys):
    paths = [str(path) for path in s.paths]
    assert main(["inspect", "--json", *paths]) == 0
    shown = json.loads(capsys.readouterr().out)["exports"]
    options = []
    for number, export in enumerate(shown):
        file = tmp_path / f"{number}.json"
        write(file, json.dumps(export["checkpoint"]))
        options += ["--checkpoint", str(file)]
    assert main(["validate", *options, *paths]) == 0
    capsys.readouterr()

    write(file, json_file(s.right[-1] | {"root": s.right[0]["root"]}))
    assert main(["validate", *options, *paths]) == 1
    assert "tree-checkpoint (1)\n" in capsys.readouterr().out


# What someone who holds a bag can change, and write every checksum again


def of_type(records: list[dict], name: str) -> list[dict]:
    return [record for record in records if record["type"] == name]


def sent(records: list[dict]) -> dict:
    """Return the Event that says that the quote was sent."""
    [event] = [r for r in records if r.get("action") == "sent_external"]
    return event


def stated(records: list[dict]) -> dict:
    """Return the first Decision whose reason a person stated."""
    return next(
        decision
        for decision in of_type(records, "decision")
        if decision["reason"]["kind"] == "stated"
    )


def swap_the_sent_quote(records, content):
    data = b"another quote, with another price"
    digest = f"sha512:{sha512(data)}"
    [quote] = [r for r in records if r["id"] == sent(records)["target_id"]]
    assert quote["content"]["digest"] in content
    quote["content"]["digest"] = digest
    content[digest] = data


def rewrite_the_reason(records, content):
    stated(records)["reason"]["text"] = "顧客の依頼により値引きした。"


def remove_the_decision(records, content):
    records.remove(stated(records))


def remove_an_edge(records, content):
    records.remove(of_type(records, "edge")[0])


def rename_the_sender(records, content):
    [sender] = [r for r in records if r["id"] == sent(records)["actor_id"]]
    sender["display_name"] = "別の人"


CHANGES = [
    swap_the_sent_quote,
    rewrite_the_reason,
    remove_the_decision,
    remove_an_edge,
    rename_the_sender,
]


def rewrite(change, path: Path, has_new_tree: bool) -> Path:
    """Write the golden bag again with a change to its records and content."""
    manifest = json.loads((GOLDEN_BAG / MANIFEST).read_bytes())
    records = records_of(GOLDEN_BAG)
    files = [p for p in (GOLDEN_BAG / "data/ocfl").rglob("content/*") if p.is_file()]
    content = {f"sha512:{sha512(p.read_bytes())}": p.read_bytes() for p in files}
    change(records, content)
    for name in manifest["record_counts"]:
        manifest["record_counts"][name] = len(of_type(records, name))
    if has_new_tree:
        for position, record in enumerate(records):
            record["seq"] = position
        root = tree_root([leaf_hash(record) for record in records])
        manifest["tree"] |= {"size": len(records), "root": root}
    write_bag(path, manifest, [], records, content)
    return path


def golden_checkpoint() -> dict:
    return Export(GOLDEN_BAG).manifest.checkpoint().to_dict()


def test_the_golden_bag_without_a_change(tmp_path):
    path = rewrite(lambda records, content: None, tmp_path / "bag", True)
    assert validate([path], checkpoints=[golden_checkpoint()]).result == "valid"


@pytest.mark.parametrize("change", CHANGES)
def test_a_change_is_seen_with_the_right_checkpoint(change, tmp_path):
    # With the old tree, the bag alone shows it.
    path = rewrite(change, tmp_path / "old-tree", False)
    [found] = {name for name, _ in failures([path])}
    assert found == ("tree-omitted" if "remove" in change.__name__ else "tree-root")

    # The bag alone shows nothing if the tree is written again.
    path = rewrite(change, tmp_path / "new-tree", True)
    assert validate([path]).result == "valid"
    checkpoint = golden_checkpoint()
    if "remove" in change.__name__:
        # It has fewer records than the checkpoint, so it cannot be compared.
        size = checkpoint["size"]
        reason = f"the run does not give the root of the first {size} records"
        assert not_made([path], checkpoint) == [reason]
    else:
        found = {name for name, _ in failures([path], checkpoint)}
        assert found == {"tree-checkpoint"}
