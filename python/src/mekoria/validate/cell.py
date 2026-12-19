"""The checks across runs of one cell: spec section 8.5."""

from collections import defaultdict

from mekoria.bag import MANIFEST
from mekoria.tree import Piece, Stack, roots
from mekoria.validate.checkpoint import checkpoint_of, disagreements
from mekoria.validate.export import UNREADABLE, Export
from mekoria.validate.report import Recorder
from mekoria.validate.run import Run
from mekoria.values import canonical, instant


def _exports(runs: list[Run]) -> list[Export]:
    """Return each export once, because runs can share exports."""
    found = {id(export): export for run in runs for export in run.exports}
    return list(found.values())


def check_cell(runs: list[Run], report: Recorder) -> None:
    """Make the checks of section 8.5 on all the runs of one cell."""
    _check_destroyed(_exports(runs), report)
    if len(runs) < 2:
        return
    _check_records(runs, report)
    good = [run for run in runs if run.has_right_tree]
    for run in runs:
        if not run.has_right_tree:
            checks = ("cell-tree", "cell-checkpoint", "cell-filter-kept")
            reason = "a check of the record tree failed or was not made"
            report.skip(checks, run.exports[-1].path, reason)
    _check_tree(good, report)
    _check_checkpoints(good, report)
    _note_not_compared(good, report)
    _check_filter(good, report)


def _check_destroyed(exports: list[Export], report: Recorder) -> None:
    for holder in exports:
        if not holder.complete:
            report.skip("cell-destroyed", holder.path, UNREADABLE)
        for record in holder.records:
            if record["type"] != "tombstone":
                continue
            occurred = instant(record["occurred_at"])
            recorded = instant(record["recorded_at"])
            for export in exports:
                if occurred <= export.created < recorded:
                    message = (
                        "its recorded_at is later than the created_at of export "
                        f"{export.id}, and its occurred_at is not"
                    )
                    report.fail("cell-destroyed", holder.path, record["id"], message)


def _check_records(runs: list[Run], report: Recorder) -> None:
    first: dict[str, tuple[Run, dict]] = {}
    for run in runs:
        for id, record in run.held.items():
            _, other = first.setdefault(id, (run, record))
            # Runs that share an export share its record objects.
            if other is not record and canonical(other) != canonical(record):
                export = run.exports[run.place[id]]
                message = "another run has a different record with this id"
                report.fail("cell-record", export.path, id, message)
        if not run.is_complete:
            report.skip("cell-record", run.exports[-1].path, UNREADABLE)


def _check_tree(runs: list[Run], report: Recorder) -> None:
    """Compare the hash that each export has or gives for each node.

    Where two exports differ in a node, they also differ in one below it that is a
    record or a line in one of them. So this reports records and lines only, and
    it needs to compute no node but those that some export has a line for.
    """
    exports = _exports(runs)
    lines = {
        (piece.start, piece.count)
        for export in exports
        for piece in export.pieces or ()
        if piece.count > 1
    }
    known: dict[tuple[int, int], tuple[bytes, Export | None]] = {}
    """The first hash found for a node, and the export if it has the node as a
    record or a line."""

    def compare(node: Piece, holder: Export | None) -> None:
        found, other = known.setdefault((node.start, node.count), (node.hash, holder))
        export = holder or other
        if found != node.hash and export:
            message = "another run has something else at this position of the tree"
            place = export.place_of(node.start)
            report.fail("cell-tree", export.path, place, message)

    for export in exports:
        stack = Stack()
        for piece in export.pieces or ():
            compare(piece, export)
            for node in stack.add(piece):
                if (node.start, node.count) in lines:
                    compare(node, None)


def _check_checkpoints(runs: list[Run], report: Recorder) -> None:
    """Compare each export with the checkpoint of each one in another run."""
    exports = _exports(runs)
    runs_of = defaultdict(set)
    for number, run in enumerate(runs):
        for export in run.exports:
            runs_of[id(export)].add(number)
    for export in exports:
        others = [
            (other, checkpoint_of(other))
            for other in exports
            if not runs_of[id(export)] & runs_of[id(other)]
        ]
        known = roots(export.pieces or (), {one.size for _, one in others})
        for other, checkpoint in others:
            for where, message in disagreements(export, checkpoint, known):
                message = f"{message}, which export {other.id} gives"
                report.fail("cell-checkpoint", export.path, where, message)


def _note_not_compared(runs: list[Run], report: Recorder) -> None:
    """Note each run that gives no root for the size at which a smaller one ends.

    If it gives the root, cell-checkpoint compared it. Without it, the records
    that one of the two runs has only a hash for can differ between them, unless
    the comparisons with other runs rule that out, which this does not look at.
    """
    smaller: dict[int, list[Export]] = defaultdict(list)
    """The last export of each run, by its size."""
    for run in runs:
        smaller[run.exports[-1].size].append(run.exports[-1])
    for run in runs:
        last = run.exports[-1]
        given = {piece.end for export in run.exports for piece in export.pieces or ()}
        missing = [size for size in smaller.keys() - given if 0 < size < last.size]
        if not missing:
            continue
        size, number = max(missing), sum(len(smaller[one]) for one in missing)
        message = f"it does not give the root of the first {size} records, to compare"
        message = f"{message} it with export {smaller[size][0].id}"
        if number > 1:
            others = "1 other export" if number == 2 else f"{number - 1} other exports"
            message = f"{message}, and none to compare with {others}"
        report.note("cell-not-compared", last.path, MANIFEST, message)


def _check_filter(runs: list[Run], report: Recorder) -> None:
    targeting = [
        record
        for export in _exports(runs)
        for record in export.records
        if record["type"] == "tombstone"
        or record.get("action") in ("relabeled", "embedded")
    ]
    for run in runs:
        if not run.is_filtered:
            continue
        held = {record["seq"] for record in run.held.values()}
        for record in targeting:
            if record["seq"] in held or record["target_id"] not in run.held:
                continue
            for export in run.exports:
                if export.base <= record["seq"] < export.size:
                    message = (
                        f"the filter left out {record['id']}, and the run has "
                        "the record it targets"
                    )
                    where = export.place_of(record["seq"])
                    report.fail("cell-filter-kept", export.path, where, message)


def by_cell(runs: list[Run]) -> list[list[Run]]:
    """Group runs by the cell of their first export."""
    found = defaultdict(list)
    for run in runs:
        found[run.exports[0].run_manifest["cell_id"]].append(run)
    return list(found.values())
