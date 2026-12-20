"""Checks exports against spec v0.2, as its section 8 defines a validator.

    from mekoria.validate import validate

    report = validate(["path/to/export"])
    print(report.result)  # valid, invalid or incomplete

The validator reads only files inside the directories it is given, and it opens
no network connection.
"""

import os
from collections.abc import Iterable, Mapping
from typing import Any

from mekoria.bag import MANIFEST
from mekoria.errors import UnsupportedVersion
from mekoria.validate.cell import by_cell, check_cell
from mekoria.validate.checkpoint import read_checkpoint
from mekoria.validate.content import check_content
from mekoria.validate.export import Export, read_export
from mekoria.validate.report import (
    CHECKS,
    NOTES,
    ExportSummary,
    Finding,
    NotMade,
    Recorder,
    Report,
)
from mekoria.validate.run import check_run
from mekoria.validate.times import note_times
from mekoria.values import Limits

__all__ = [
    "CHECKS",
    "NOTES",
    "ExportSummary",
    "Finding",
    "Limits",
    "NotMade",
    "Report",
    "UnsupportedVersion",
    "validate",
]


def validate(
    paths: Iterable[str | os.PathLike],
    *,
    checkpoints: Iterable[Mapping[str, Any]] = (),
    limits: Limits | None = None,
) -> Report:
    """Validate one or more exports, each the directory of a bag.

    checkpoints are the JSON objects of section 3.6 of the spec, for a caller who
    has them from somewhere else than the exports. The check `tree-checkpoint`
    compares each one with the exports of its cell.

    Raises UnsupportedVersion if an export follows another version of the spec,
    TypeError if paths is one path or checkpoints is one checkpoint, and OSError
    if a file cannot be read. Raises ValueError if there is no path, if a
    checkpoint does not follow the spec, or if no export is of its cell. When the
    manifest of an export cannot be used, that export can be of the cell, and the
    report says that `tree-checkpoint` was not made on it.
    """
    if isinstance(paths, str | os.PathLike):
        raise TypeError("paths is one path, not a list of paths")
    if isinstance(checkpoints, Mapping):
        raise TypeError("checkpoints is one checkpoint, not a list of them")
    given = [read_checkpoint(value) for value in checkpoints]
    report = Recorder()
    limits = Limits() if limits is None else limits
    exports = [read_export(path, limits, report) for path in paths]
    if not exports:
        raise ValueError("no export was given")
    usable = [export for export in exports if export.manifest is not None]
    cells = {export.run_manifest["cell_id"] for export in usable}
    unknown = {checkpoint.cell_id for checkpoint in given} - cells
    # An export with no usable manifest can be the one that was meant. The
    # report says that tree-checkpoint was not made on it.
    if unknown and len(usable) == len(exports):
        raise ValueError(f"a checkpoint is of cell {min(unknown)}, and no export is")

    distinct = _distinct(usable, report)
    runs = []
    for chosen in _runs(distinct, report):
        run = check_run(chosen, given, report)
        check_content(run, report)
        runs.append(run)
    for cell in by_cell(runs):
        check_cell(cell, report)
        note_times(cell, given, report)
    for export in exports:
        if export.manifest is None:
            reason = "it needs manifest-schema"
            missing = [name for name in CHECKS if name.startswith(_RUN_CHECKS)]
            report.skip(missing, export.path, reason)
    return report.report([export.summary() for export in exports])


_RUN_CHECKS = (
    *("reference-", "filter-", "relabel-target", "embed-target", "tombstone-"),
    *("series-", "ocfl-", "content-", "cell-", "record-id-unique"),
    *("version-pointer", "tree-checkpoint"),
)
"""How the names start of the checks that are made on a run, all or a part of them.
An export with no usable manifest is in no run."""


def _distinct(exports: list[Export], report: Recorder) -> list[Export]:
    """Leave out copies, and report exports that differ and share an id."""
    found: list[Export] = []
    by_id: dict[str, list[Export]] = {}
    for export in exports:
        others = by_id.setdefault(export.id, [])
        for other in others:
            if _is_copy(other, export):
                break
            message = f"{other.path} has the same export_id and is not a copy"
            report.fail("series-links", export.path, MANIFEST, message)
        else:
            others.append(export)
            found.append(export)
    return found


def _is_copy(one: Export, other: Export) -> bool:
    return (
        one.bag.files.keys() == other.bag.files.keys()
        and one.bag.directories == other.bag.directories
        and set(one.bag.others) == set(other.bag.others)
        and all(
            one.bag.digest(name) == other.bag.digest(name) for name in one.bag.files
        )
    )


def _runs(exports: list[Export], report: Recorder) -> list[list[Export]]:
    """Return every run that cannot be made longer (section 8.1)."""
    by_id: dict[str, Export] = {}
    for export in exports:
        by_id.setdefault(export.id, export)
    named = {export.previous_id for export in exports}

    def back_from(export: Export) -> list[Export]:
        run, seen = [export], {export.id}
        while (before := by_id.get(run[-1].previous_id)) is not None:
            if before.id in seen:
                break
            run.append(before)
            seen.add(before.id)
        return run[::-1]

    runs = []
    for export in exports:
        # An export whose id another one has too can be named, and not used.
        if export.id not in named or by_id[export.id] is not export:
            runs.append(back_from(export))
    reached = {id(export) for run in runs for export in run}
    for export in exports:
        # Only an export in a loop is in no run yet.
        if id(export) not in reached:
            run = back_from(export)
            runs.append(run)
            reached |= {id(one) for one in run}
    for export in _in_loops(exports, by_id):
        message = "its previous_export_id links lead back to it"
        report.fail("series-links", export.path, MANIFEST, message)
    return runs


def _in_loops(exports: list[Export], by_id: dict[str, Export]) -> list[Export]:
    """Return the exports whose links lead back to them. Each link is followed once."""
    found, followed = [], set()
    for export in exports:
        path: dict[int, Export] = {}
        current = export
        while current is not None and id(current) not in followed:
            followed.add(id(current))
            path[id(current)] = current
            current = by_id.get(current.previous_id)
        if current is not None and id(current) in path:
            links = list(path)
            found += [path[link] for link in links[links.index(id(current)) :]]
    return found
