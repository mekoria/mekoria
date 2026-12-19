"""Compares exports with checkpoints of their cell: spec sections 3.6 and 6.4."""

from bisect import bisect_left
from collections.abc import Iterator, Mapping
from typing import Any, NamedTuple

from mekoria.bag import MANIFEST
from mekoria.errors import NotIJson
from mekoria.tree import from_text
from mekoria.validate.export import Export
from mekoria.validate.schemas import errors
from mekoria.values import check_i_json, instant


class Checkpoint(NamedTuple):
    """What a cell's record tree was at one time."""

    cell_id: str
    created_at: str
    size: int
    root: bytes

    @property
    def created(self) -> int:
        return instant(self.created_at)


def read_checkpoint(value: Mapping[str, Any]) -> Checkpoint:
    """Return the checkpoint that a JSON object gives.

    Raises ValueError if it does not follow the spec, and TypeError if it is not an
    object. The value can come from `json.loads`, which checks less than `parse`.
    """
    if not isinstance(value, Mapping):
        raise TypeError(f"a checkpoint is a JSON object, not a {type(value).__name__}")
    wrong = "it is not a checkpoint of this spec version"
    try:
        check_i_json(dict(value))
        found = errors("checkpoint.schema.json", dict(value))
    except NotIJson as error:
        raise ValueError(f"{wrong}: {error}") from None
    except RecursionError:
        raise ValueError(f"{wrong}: its values are nested too deep") from None
    if found:
        # The name of a field in it can have any length.
        first = found[0] if len(found[0]) <= 300 else f"{found[0][:300]}…"
        raise ValueError(f"{wrong}: {first}")
    return _checkpoint(value, value)


def checkpoint_of(export: Export) -> Checkpoint:
    """Return the checkpoint that an export gives."""
    return _checkpoint(export.run_manifest, export.run_manifest["tree"])


def _checkpoint(about: Mapping[str, Any], tree: Mapping[str, Any]) -> Checkpoint:
    size, root = int(tree["size"]), from_text(tree["root"])
    return Checkpoint(about["cell_id"], about["created_at"], size, root)


def disagreements(
    export: Export, checkpoint: Checkpoint, roots: Mapping[int, bytes]
) -> Iterator[tuple[str, str]]:
    """Yield the place and a message for each rule of section 6.4 that an export
    and a checkpoint of its cell break.

    roots has the roots that the export gives, by the number of records. This
    compares the root only if it has the one for the checkpoint's size.
    """
    size, created = checkpoint.size, checkpoint.created
    has = f"tree.size is {export.size}, and a checkpoint from"
    if export.created == created and export.size != size:
        yield MANIFEST, f"{has} the same time has the size {size}"
    elif export.created < created and export.size > size:
        yield MANIFEST, f"{has} a later time has the size {size}"
    elif export.created > created and export.size < size:
        yield MANIFEST, f"{has} an earlier time has the size {size}"

    # The records that the checkpoint covers are those before this one.
    number = bisect_left(export.positions, size)
    if number:
        last = export.latest[number - 1]
        if instant(last["recorded_at"]) > created:
            message = f"a checkpoint of the first {size} records covers it, and it is"
            yield last["id"], f"{message} later than the checkpoint"
    if number < len(export.positions):
        first = export.earliest[number]
        if instant(first["recorded_at"]) <= created:
            message = f"a checkpoint of the first {size} records does not cover it, and"
            yield first["id"], f"{message} it is not later than the checkpoint"

    if size in roots and roots[size] != checkpoint.root:
        yield MANIFEST, f"the first {size} records do not have the root of a checkpoint"
