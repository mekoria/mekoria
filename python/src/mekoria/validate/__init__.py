"""Checks exports against spec v0.1, as its section 8 defines a validator.

    from mekoria.validate import validate

    report = validate(["path/to/export"])
    print(report.result)  # valid, invalid or incomplete

The validator reads only files inside the directories it is given, and it opens
no network connection.
"""

import os
import re
from collections.abc import Iterable, Mapping

from mekoria.bag import MANIFEST
from mekoria.errors import UnsupportedVersion
from mekoria.validate.cell import by_cell, check_cell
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
    heads: Mapping[str, str] | None = None,
    limits: Limits | None = None,
) -> Report:
    """Validate one or more exports, each the directory of a bag.

    heads gives the cell's chain hash at the time of an export, by `export_id`,
    for a caller who has it from somewhere else. The check `chain-known-head`
    compares it.

    Raises UnsupportedVersion if an export follows another version of the spec,
    TypeError if paths is one path, and OSError if a file cannot be read. Raises
    ValueError if there is no path, if a hash in heads is malformed, or if heads
    names an export that was not given. When the manifest of an export cannot be
    used, that export can be the one that heads names, and the report says that
    `chain-known-head` was not made on it.
    """
    if isinstance(paths, str | os.PathLike):
        raise TypeError("paths is one path, not a list of paths")
    report = Recorder()
    limits = Limits() if limits is None else limits
    exports = [read_export(path, limits, report) for path in paths]
    if not exports:
        raise ValueError("no export was given")
    heads = dict(heads or {})
    usable = [export for export in exports if export.manifest is not None]
    for digest in heads.values():
        if not re.fullmatch("sha512:[0-9a-f]{128}", digest):
            raise ValueError(f"{digest} is not a chain hash: sha512: and 128 digits")
    unknown = heads.keys() - {export.id for export in usable}
    # An export with no usable manifest can be the one that was meant. The
    # report says that chain-known-head was not made on it.
    if unknown and len(usable) == len(exports):
        raise ValueError(f"no export has the export_id {min(unknown)}")

    distinct = _distinct(usable, report)
    runs = []
    for chosen in _runs(distinct, report):
        run = check_run(chosen, heads, report)
        check_content(run, report)
        runs.append(run)
    for cell in by_cell(runs):
        check_cell(cell, report)
    for export in exports:
        if export.manifest is None:
            reason = "it needs manifest-schema"
            missing = [name for name in CHECKS if name.startswith(_RUN_CHECKS)]
            report.skip(missing, export.path, reason)
    return report.report([export.summary() for export in exports])


_RUN_CHECKS = (
    *("reference-", "filter-", "chain-time", "relabel-target", "tombstone-"),
    *("series-", "ocfl-", "content-", "cell-", "record-id-unique"),
    *("version-numbers", "chain-known-head"),
)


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
