"""The manifest of an export and what else is not a record, as Pydantic models: spec
sections 3.6 and 6.2 to 6.4."""

from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from mekoria.models import CellId, Count, Digest, Text, Timestamp, Uuid, _Object
from mekoria.values import instant


class Filter(_Object):
    """What a filtered export may leave out, for a person to read."""

    description: Text


class Scope(_Object):
    """Which records and content an export holds (section 6.3)."""

    range: Literal["full", "incremental"]
    previous_export_id: Uuid | None = None
    content: Literal["included", "omitted"]
    filter: Filter | None = None

    @model_validator(mode="after")
    def _check_scope(self) -> Self:
        if (self.range == "incremental") != (self.previous_export_id is not None):
            raise ValueError("only an incremental export has a previous_export_id")
        if self.filter and self.content == "included":
            raise ValueError("an export with a filter cannot include content")
        return self


class RecordCounts(_Object):
    """The number of records of each type in an export."""

    source: Count
    document: Count
    version: Count
    edge: Count
    event: Count
    person: Count
    decision: Count
    tombstone: Count


class Tree(_Object):
    """The cell's record tree at the time of an export (section 6.2)."""

    base: Count
    """The first position that the export covers."""
    size: Count
    """The number of records that the cell had written. The export covers the
    positions from base to size - 1."""
    root: Digest
    """The root of the tree over those records."""


class TreeLine(_Object):
    """One line of tree.jsonl: a node of the tree that covers no record of the
    export (section 6.4)."""

    start: Count
    count: Annotated[Count, Field(ge=1)]
    hash: Digest

    @model_validator(mode="after")
    def _check_node(self) -> Self:
        if self.count & (self.count - 1):
            raise ValueError("its count is not a power of two")
        if self.start % self.count:
            raise ValueError("its start is not a multiple of its count")
        return self


class Checkpoint(_Object):
    """What a cell's record tree was at one time (section 3.6).

    Keep one apart from the exports. `mekoria.validate` checks exports against it.
    """

    _is_one_line: ClassVar[bool] = False

    spec_version: Literal["0.1"] = "0.1"
    cell_id: CellId
    created_at: Timestamp
    size: Count
    root: Digest


class Manifest(_Object):
    """What an export covers (section 6.2)."""

    _is_one_line: ClassVar[bool] = False

    spec_version: Literal["0.1"] = "0.1"
    export_id: CellId
    cell_id: CellId
    created_at: Timestamp
    actor_id: Uuid | None = None
    scope: Scope
    record_counts: RecordCounts
    tree: Tree

    @model_validator(mode="after")
    def _check_parts(self) -> Self:
        tree, held = self.tree, sum(dict(self.record_counts).values())
        if self.scope.previous_export_id == self.export_id:
            raise ValueError("scope.previous_export_id is the export itself")
        if self.scope.range == "full" and tree.base:
            raise ValueError("tree.base is not 0 in a full export")
        covered = tree.size - tree.base
        if covered < 0:
            raise ValueError("tree.base is higher than tree.size")
        if held > covered or (held < covered and not self.scope.filter):
            message = f"record_counts give {held} records, and tree covers {covered}"
            raise ValueError(message)
        return self

    def checkpoint(self) -> Checkpoint:
        """Return the checkpoint that the export gives (section 3.6)."""
        return Checkpoint(
            cell_id=self.cell_id,
            created_at=self.created_at,
            size=self.tree.size,
            root=self.tree.root,
        )

    def cannot_follow(self, before: "Manifest") -> str | None:
        """Return why this export cannot be the next one after another in a
        series (section 6.3), or None if it can.

        This does not compare `scope.previous_export_id` with the `export_id` of
        the other.
        """
        if self.cell_id != before.cell_id:
            return "its cell_id is not that of the export before"
        if (self.scope.filter is None) != (before.scope.filter is None):
            return "one of it and the export before has a filter"
        if self.scope.content != before.scope.content:
            return "its scope.content is not that of the export before"
        created, earlier = instant(self.created_at), instant(before.created_at)
        if created < earlier:
            return "its created_at is earlier than that of the export before"
        if self.tree.base != before.tree.size:
            return "its tree.base is not the tree.size of the export before"
        if created == earlier and self.tree.size != before.tree.size:
            return "its created_at is that of the export before, and not its tree.size"
        return None
