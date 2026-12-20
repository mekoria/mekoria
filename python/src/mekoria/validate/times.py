"""The note `time-order`: spec sections 3.5 and 8.6.

`seq` and `tree.size` give the order of a cell's records and exports. This compares
the times with that order. No check does: a clock can be wrong.
"""

from bisect import bisect_right
from collections import Counter
from itertools import accumulate
from typing import NamedTuple

from mekoria.bag import MANIFEST
from mekoria.validate.checkpoint import Checkpoint
from mekoria.validate.export import Export
from mekoria.validate.report import Recorder
from mekoria.validate.run import Run
from mekoria.values import instant

# What can be noted on a record. {} is the name of an export or a checkpoint.
_EARLIER = "its recorded_at is earlier than that of the record before it"
_AFTER_A_LATER_ONE = (
    "its recorded_at is later than the created_at of {}, which comes after it"
)
_BEFORE_AN_EARLIER_ONE = (
    "its recorded_at is earlier than the created_at of {}, which comes before it"
)
_DESTROYED_LATER = "its occurred_at is later than its recorded_at"
_DESTROYED_BEFORE = (
    "its occurred_at is earlier than the created_at of {}, which comes before it"
)


class _Moment(NamedTuple):
    """An export or a checkpoint, as a number of records and a time."""

    size: int
    created: int
    name: str
    path: str | None = None
    """The directory of an export. None for a checkpoint."""


class _Moments:
    """Exports and checkpoints of one cell, to find those around a position."""

    def __init__(self, moments: list[_Moment]) -> None:
        self.all = sorted(moments, key=lambda one: (one.size, one.created, one.name))
        self._sizes = [one.size for one in self.all]
        self._latest = list(
            accumulate(self.all, lambda a, b: b if b.created > a.created else a)
        )
        """The latest one of those up to each place."""
        self._earliest = list(
            accumulate(self.all[::-1], lambda a, b: b if b.created < a.created else a)
        )[::-1]
        """The earliest one of those from each place on."""

    def latest_up_to(self, size: int) -> _Moment | None:
        """Return the latest one with this number of records, or with fewer."""
        place = bisect_right(self._sizes, size)
        return self._latest[place - 1] if place else None

    def earliest_over(self, size: int) -> _Moment | None:
        """Return the earliest one with more records than this number."""
        place = bisect_right(self._sizes, size)
        return self._earliest[place] if place < len(self._earliest) else None


class _Found:
    """What is noted on the records of one export. There is one note of each kind,
    which names the first record and gives the number of the others: a wrong clock
    can be in every record."""

    def __init__(self) -> None:
        self._first: dict[str, tuple[str, _Moment | None]] = {}
        """The id of the first record and what it is compared with, by the kind."""
        self._number: Counter[str] = Counter()

    def add(self, record: dict, kind: str, other: _Moment | None = None) -> None:
        """Add a record. other is the export or the checkpoint it is compared with."""
        self._number[kind] += 1
        self._first.setdefault(kind, (record["id"], other))

    def note(self, export: str, report: Recorder) -> None:
        for kind, (id, other) in self._first.items():
            message = kind.format(other.name) if other else kind
            others = self._number[kind] - 1
            if others:
                more = f"the same in {others} more record{'s' if others > 1 else ''}"
                if other:
                    # Each of these records can disagree with another one.
                    moment = "export or checkpoint"
                    if kind == _DESTROYED_BEFORE:
                        moment = "export"
                    more = f"{more}, for this or another {moment}"
                message = f"{message} ({more})"
            report.note("time-order", export, id, message)


def note_times(
    runs: list[Run], checkpoints: list[Checkpoint], report: Recorder
) -> None:
    """Note where two times do not agree with the order of the records.

    runs are all the runs of one cell. checkpoints are those that the person gave, of
    any cell.
    """
    cell = runs[0].exports[0].run_manifest["cell_id"]
    # Once each, because runs can share exports.
    exports = {
        id(export): export
        for run in runs
        for export in run.exports
        if export.run_manifest["cell_id"] == cell
    }.values()
    written = [
        _Moment(export.size, export.created, f"export {export.id}", export.path)
        for export in exports
    ]
    made = [
        _Moment(one.size, one.created, f"the checkpoint of {one.created_at}")
        for one in checkpoints
        if one.cell_id == cell
    ]
    moments, of_exports = _Moments(written + made), _Moments(written)
    # The seq of a record gives its place, so the records need a run with an order.
    in_order = [run for run in runs if run.has_right_order]
    for run in in_order:
        _note_neighbours(run, report)
    placed = {id(export) for run in in_order for export in run.exports}
    for export in exports:
        if id(export) in placed:
            _note_records(export, moments, of_exports, report)
    _note_moments(moments, runs[0].exports[-1].path, report)


def _note_neighbours(run: Run, report: Recorder) -> None:
    """Compare each record of a run with the one before it."""
    found: dict[str, _Found] = {}
    last = None
    for export, record in run.in_order:
        recorded = instant(record["recorded_at"])
        if last is not None and recorded < last:
            found.setdefault(export.path, _Found()).add(record, _EARLIER)
        last = recorded
    for path, one in found.items():
        one.note(path, report)


def _note_records(
    export: Export, moments: _Moments, of_exports: _Moments, report: Recorder
) -> None:
    """Compare the records of an export with the exports and the checkpoints."""
    found = _Found()
    for record in export.in_order:
        seq, recorded = record["seq"], instant(record["recorded_at"])
        after, before = moments.earliest_over(seq), moments.latest_up_to(seq)
        if after and recorded > after.created:
            found.add(record, _AFTER_A_LATER_ONE, after)
        if before and recorded < before.created:
            found.add(record, _BEFORE_AN_EARLIER_ONE, before)
        if record["type"] != "tombstone":
            continue
        occurred = instant(record["occurred_at"])
        if occurred > recorded:
            found.add(record, _DESTROYED_LATER)
        # The cell still had the content when it began the export (section 7.3).
        before = of_exports.latest_up_to(seq)
        if before and occurred < before.created:
            found.add(record, _DESTROYED_BEFORE, before)
    found.note(export.path, report)


def _note_moments(moments: _Moments, last: str, report: Recorder) -> None:
    """Compare the exports and the checkpoints with each other.

    If the one with fewer records is the later one, a clock of the cell was wrong, or
    someone cut off its last records. The note is on that one if it is an export, and
    else on the other one. last is for two checkpoints.
    """
    for one in moments.all:
        other = moments.earliest_over(one.size)
        if other and one.created > other.created:
            message = (
                f"{one.name} is later than {other.name}, and its record tree has fewer "
                f"records, {one.size} and not {other.size}"
            )
            report.note("time-order", one.path or other.path or last, MANIFEST, message)
