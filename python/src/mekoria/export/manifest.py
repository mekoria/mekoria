"""The manifest.json of an export as a Pydantic model: spec sections 6.2 to 6.4."""

from typing import Annotated, Any, ClassVar, Literal, Self

from pydantic import BeforeValidator, Field, model_validator

from mekoria.models import CellId, Digest, Text, Timestamp, Uuid, _Object
from mekoria.values import MAX_INTEGER, instant


def _whole(value: Any) -> Any:
    # JSON has one kind of number, and the schema takes 1.0 for an integer.
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


Count = Annotated[int, BeforeValidator(_whole), Field(ge=0, le=MAX_INTEGER)]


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


class Chain(_Object):
    """The part of the hash chain that an export covers (section 6.4)."""

    base: Digest | None
    head: Digest | None
    length: Count
    omitted: Count


class ChainLine(_Object):
    """One line of chain.jsonl: an Event or a Tombstone that the export covers."""

    hash: Digest | None = None
    """Its chain hash, if the export has it."""
    omitted: Digest | None = None
    """Its body digest, if a filter left it out."""

    @model_validator(mode="after")
    def _check_one(self) -> Self:
        if (self.hash is None) == (self.omitted is None):
            raise ValueError("it needs either hash or omitted")
        return self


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
    chain: Chain

    @model_validator(mode="after")
    def _check_parts(self) -> Self:
        chain, counts = self.chain, self.record_counts
        if self.scope.previous_export_id == self.export_id:
            raise ValueError("scope.previous_export_id is the export itself")
        if self.scope.range == "full" and chain.base is not None:
            raise ValueError("chain.base is not null in a full export")
        if chain.omitted and not self.scope.filter:
            raise ValueError("chain.omitted is not 0 in an export without a filter")
        if chain.length - chain.omitted != counts.event + counts.tombstone:
            raise ValueError("record_counts disagree with chain.length and omitted")
        if not chain.length and chain.head != chain.base:
            raise ValueError("chain.head is not chain.base, and the chain is empty")
        if chain.length and chain.head is None:
            raise ValueError("chain.head is null, and the chain is not empty")
        return self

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
        if instant(self.created_at) < instant(before.created_at):
            return "its created_at is earlier than that of the export before"
        if self.chain.base != before.chain.head:
            return "its chain.base is not the chain.head of the export before"
        return None
