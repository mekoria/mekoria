"""Reads a full export and the incremental exports that build on it as one."""

import os
from bisect import bisect_left
from collections.abc import Iterable, Iterator
from itertools import pairwise
from pathlib import Path
from typing import Any, overload

from mekoria.bag import MANIFEST
from mekoria.errors import ContentUnavailable, ExportError
from mekoria.export.reader import ContentState, Export, Once, Pointer, R
from mekoria.models import Embedded, Event, Labels, Record, Version
from mekoria.values import Limits, instant

_REMOVED = object()
"""The value of a label that an Event removed. A label can be null."""


class Relabels:
    """What `relabeled` Events changed, to give effective labels (section 3.4)."""

    def __init__(self) -> None:
        self._last: dict[str, dict[str, Any]] = {}
        """The last value that Events gave each label, by the target's id."""

    def add(self, target_id: str, changes: dict[str, Any]) -> None:
        """Add the `changes` of an Event. Events are added in the order of `seq`."""
        labels = self._last.setdefault(target_id, {})
        labels.update(dict.fromkeys(changes.get("unset", ()), _REMOVED))
        labels.update(changes.get("set", {}))

    def labels(self, record: Record) -> Labels:
        """Return the labels of a record after the Events that were added."""
        changes = self._last.get(record.id)
        if changes is None:
            return record.labels
        labels = {**record.labels.to_dict(), **changes}
        return Labels.model_validate(
            {name: value for name, value in labels.items() if value is not _REMOVED}
        )


class Series:
    """The exports of one series (section 6.3), opened to read them as one.

    Give the full export and every incremental export after it, in any order.
    Opening reads the manifests, and checks that each export builds on the one
    before.

    The labels of a record, and the pointer and the state of a Version's content,
    are those at the end of the last export given. Reading checks what `Export`
    does, and that each record is later than the export before its own. It does not
    check the record tree, or compare one record with another. `mekoria.validate`
    does.

    Raises ValueError if the exports are not those of one whole series, and what
    `Export` raises.
    """

    def __init__(
        self, paths: Iterable[str | os.PathLike], limits: Limits | None = None
    ) -> None:
        if isinstance(paths, str | os.PathLike):
            raise TypeError("paths is one path, not a list of paths")
        self._limits = Limits() if limits is None else limits
        self.exports: tuple[Export, ...] = _in_order(
            [Export(path, self._limits) for path in paths]
        )
        """The exports, the full one first.

        Each one also refuses a record that is not later than the export before.
        """
        self._times = [instant(one.manifest.created_at) for one in self.exports]
        for position, (before, export) in enumerate(pairwise(self.exports)):
            if message := export.manifest.cannot_follow(before.manifest):
                raise ExportError(f"{export.path / MANIFEST}: {message}")
            export._after = self._times[position]
        self._once = Once()

    def __repr__(self) -> str:
        return f"Series({[str(export.path) for export in self.exports]!r})"

    @property
    def limits(self) -> Limits:
        """How much of a file the exports read."""
        return self._limits

    # What the cell needs to know of the series to write the next export.

    @property
    def cell_id(self) -> str:
        """The cell that wrote the exports."""
        return self.exports[0].manifest.cell_id

    @property
    def cut(self) -> str:
        """The `created_at` of the last export.

        The next export covers the records with a later `recorded_at`.
        """
        return self.exports[-1].manifest.created_at

    @property
    def next_seq(self) -> int:
        """The `seq` of the first record that the next export covers.

        It is the number of records that the cell had written at the last export.
        """
        return self.exports[-1].manifest.tree.size

    def destroyed(self) -> frozenset[str]:
        """Return the ids of the Versions that a Tombstone of the series targets.

        The first call reads the Tombstones, and raises what `records` raises.
        """
        return self._once.get(
            "destroyed",
            lambda: frozenset().union(*(one.destroyed() for one in self.exports)),
        )

    @overload
    def records(self) -> Iterator[Record]: ...
    @overload
    def records(self, kind: type[R]) -> Iterator[R]: ...
    def records(self, kind: type[Record] = Record) -> Iterator[Record]:
        """Yield the records of one type, such as `Version`, or all of them.

        A record has the labels that it was written with. `labels` gives those
        that it has now. This raises what `Export.records` raises.
        """
        found = [export.records(kind) for export in self.exports]
        return (record for records in found for record in records)

    def labels(self, record: Record) -> Labels:
        """Return the effective labels of a record of the series (section 3.4).

        They are the labels that it was written with and the changes of every
        `relabeled` Event that targets it, in the order of their `seq`. The first
        call reads the Events.

        Raises ValueError if the series does not hold the record, ExportError if
        two `relabeled` Events have the same `seq`, and what `records` raises.
        """
        self._holder(record)
        return self._once.get("relabels", self._read_relabels).labels(record)

    def _read_relabels(self) -> "Relabels":
        found = Relabels()
        # Each export covers the positions after those of the export before.
        for export in self.exports:
            # Not the Events themselves, which take six times the memory.
            changes = {}
            for event in export.records(Event):
                if event.changes is None:
                    continue
                if event.seq in changes:
                    message = f"two relabeled Events have the seq {event.seq}"
                    raise ExportError(f"{export.path}: {message}")
                changes[event.seq] = (event.target_id, event.changes.to_dict())
            for _, change in sorted(changes.items()):
                found.add(*change)
        return found

    def _holder(self, record: Record) -> Export:
        """Return the export that has a record."""
        # The first one that was not written before the record. Export checks that
        # its records are later than the export before.
        position = bisect_left(self._times, instant(record.recorded_at))
        if position == len(self._times) or not self.exports[position]._holds(record):
            raise ValueError(f"the series does not hold this {record.type} {record.id}")
        return self.exports[position]

    def pointer(self, version: Version) -> Pointer:
        """Return the effective content pointer of a Version of the series
        (section 4.3).

        It is the `content` of the Version, or that of the `embedded` Event that
        targets it. Raises ValueError if the series does not hold the Version, and
        what `records` raises.
        """
        return self._pointer(version)[1]

    def _pointer(self, version: Version) -> tuple[Export, Pointer]:
        """Return a Version's pointer, and the export that has the bytes if any has:
        the one with the pointer record."""
        holder = self._holder(version)
        if isinstance(version.content, Embedded):
            return holder, version.content
        found = self._once.get("embedded", self._read_embedded)
        return found.get(version.id, (holder, version.content))

    def _read_embedded(self) -> dict[str, tuple[Export, Pointer]]:
        found: dict[str, tuple[Export, Pointer]] = {}
        for export in self.exports:
            for target, pointer in export._embedded().items():
                found.setdefault(target, (export, pointer))
        return found

    def content_path(self, version: Version) -> Path | None:
        """Return the file with a Version's content, or None if there is none.

        This does not check the bytes or the Tombstones. `content_state` does.
        Raises what `pointer` raises.
        """
        export, pointer = self._pointer(version)
        return export._content_path(version, pointer)

    def content_state(self, version: Version) -> ContentState:
        """Return the state of the content of a Version of the series.

        A Tombstone in a later export counts, unless the content is *missing* or
        *corrupt* in the export that must have it. This reads the content as
        `Export.content_state` does, and raises the same errors.
        """
        export, pointer = self._pointer(version)
        return self._state(version, export._content_state(version, pointer))

    def read_content(self, version: Version) -> bytes:
        """Return the content of a Version of the series.

        Raises ContentUnavailable if its state is not *verified*, and what
        `pointer` raises.
        """
        export, pointer = self._pointer(version)
        data = None
        try:
            data = export._read_content(version, pointer)
            state = ContentState.VERIFIED
        except ContentUnavailable as error:
            state = error.state
        state = self._state(version, state)
        if data is None or state is not ContentState.VERIFIED:
            raise ContentUnavailable(version, state)
        return data

    def _state(self, version: Version, state: ContentState) -> ContentState:
        """Return the state in the series, from that in the export of the pointer."""
        if state in (ContentState.CORRUPT, ContentState.MISSING):
            return state
        return ContentState.DESTROYED if version.id in self.destroyed() else state


def _in_order(exports: list[Export]) -> tuple[Export, ...]:
    """Return the exports with each one after the one that it builds on."""
    if not exports:
        raise ValueError("no export was given")
    ids = set()
    after: dict[str | None, Export] = {}
    for export in exports:
        if export.manifest.export_id in ids:
            raise ValueError(f"{export.path}: another export has its export_id")
        ids.add(export.manifest.export_id)
        # A full export builds on None.
        before = export.manifest.scope.previous_export_id
        other = after.setdefault(before, export)
        if other is not export:
            both = f"{other.path} and {export.path}"
            if before is None:
                raise ValueError(f"{both} are full exports, and a series has one")
            raise ValueError(f"{both} build on one export, so they are in two series")
    if None not in after:
        raise ValueError("no full export was given, and a series starts with one")
    found = [after.pop(None)]
    while found[-1].manifest.export_id in after:
        found.append(after.pop(found[-1].manifest.export_id))
    for before, export in after.items():
        if before not in ids:
            raise ValueError(
                f"{export.path}: it builds on {before}, which is not given"
            )
    if after:
        paths = " and ".join(str(export.path) for export in after.values())
        raise ValueError(f"{paths} build on each other, and not on the full export")
    return tuple(found)
