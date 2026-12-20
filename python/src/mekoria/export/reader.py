"""Reads the records and the content of one export."""

import hashlib
import os
from collections.abc import Callable, Hashable, Iterator
from enum import StrEnum
from pathlib import Path
from typing import Any, TypeVar, overload

from mekoria.bag import (
    MANIFEST,
    TREE,
    Bag,
    inventory_name,
    stored_contents,
    stored_name,
)
from mekoria.errors import (
    ContentUnavailable,
    ExportError,
    LimitReached,
    UnsupportedVersion,
)
from mekoria.export.manifest import Manifest, TreeLine
from mekoria.models import (
    MODELS,
    Embedded,
    Event,
    Fingerprint,
    Record,
    Referenced,
    Tombstone,
    Version,
    read_object,
    read_record,
    short_message,
)
from mekoria.schema import SPEC_VERSION
from mekoria.tree import Piece, Stack, from_text, leaf_hash, to_text
from mekoria.values import Limits, canonical, parse, sha512

R = TypeVar("R", bound=Record)
T = TypeVar("T")
Pointer = Embedded | Referenced | Fingerprint
"""A content pointer (section 4.3)."""


class ContentState(StrEnum):
    """The state of a Version's content in an export (section 6.6)."""

    VERIFIED = "verified"
    """The export has the bytes, and their digest matches."""
    CORRUPT = "corrupt"
    """The export has bytes, and their digest does not match. This is an error."""
    MISSING = "missing"
    """The export has no bytes and does not say why. This is an error."""
    DESTROYED = "intentionally destroyed"
    """A Tombstone of the export targets the Version."""
    OMITTED = "intentionally omitted"
    """The export holds records only."""
    FINGERPRINT = "fingerprint only"
    """The cell kept a digest of the content only."""
    EXTERNAL = "unverified external"
    """The content is outside the export, at the `uri` of the pointer."""


class Once:
    """Values that are read from a file when they are first asked for, and kept.

    If a file does not follow the spec, it is not read again either: each call
    raises a new error with the same message.
    """

    def __init__(self) -> None:
        self._values: dict[Hashable, Any] = {}
        self._errors: dict[Hashable, tuple[type[Exception], str]] = {}

    def get(self, key: Hashable, read: Callable[[], T]) -> T:
        if key not in self._values and key not in self._errors:
            try:
                self._values[key] = read()
            except (ExportError, LimitReached) as error:
                # Not the error itself, which keeps the line in memory.
                self._errors[key] = (type(error), str(error))
        if key in self._errors:
            error_type, message = self._errors[key]
            raise error_type(message)
        return self._values[key]


class Export:
    """One export, opened to read it.

    Opening reads the manifest and the names of the files. The records are read
    one line at a time, when they are asked for.

    Reading checks each record alone and against the manifest, and that each file
    has as many records as the manifest gives. Nothing here checks the checksums
    of the bag or the record tree, or compares one record with another.
    `mekoria.validate` does.

    Raises ExportError if the manifest does not follow the spec,
    UnsupportedVersion if the export follows another version of it, LimitReached
    if the manifest is over a limit, and OSError if a file cannot be read.
    """

    def __init__(self, path: str | os.PathLike, limits: Limits | None = None) -> None:
        # Absolute, because the files are read later, and the working directory can
        # change before that.
        self._bag = Bag(Path(path).absolute(), Limits() if limits is None else limits)
        self.path = Path(self._bag.path)
        self.manifest: Manifest = self._read_manifest()
        self._once = Once()

    def __repr__(self) -> str:
        return f"Export({str(self.path)!r})"

    @property
    def limits(self) -> Limits:
        """How much of a file the export reads."""
        return self._bag.limits

    def _place(self, name: str) -> str:
        return str(self.path / name)

    def _read_manifest(self) -> Manifest:
        where = self._place(MANIFEST)
        if MANIFEST not in self._bag.files:
            raise ExportError(f"{where}: the file is missing")

        def check_version(value: Any) -> None:
            version = value.get("spec_version") if isinstance(value, dict) else None
            if isinstance(version, str) and version != SPEC_VERSION:
                raise UnsupportedVersion(
                    f"{where}: the export follows spec version {version[:60]!r}, and "
                    f"this package reads version {SPEC_VERSION} only"
                )

        try:
            data = self._bag.read(MANIFEST)
            return read_object(Manifest, data, self._bag.limits, check_version)
        except LimitReached as error:
            raise LimitReached(f"{where}: {error}") from None
        except ValueError as error:
            raise ExportError(f"{where}: {short_message(error)}") from None

    @overload
    def records(self) -> Iterator[Record]: ...
    @overload
    def records(self, kind: type[R]) -> Iterator[R]: ...
    def records(self, kind: type[Record] = Record) -> Iterator[Record]:
        """Yield the records of one type, such as `Version`, or all of them.

        The order in which they come has no meaning: the `seq` of each record gives
        the order in which the cell wrote them. Raises ExportError at the first
        line that does not follow the spec, and LimitReached at one over a limit.
        A file with too few or too many records raises ExportError at its end.
        """
        names = [name for name, model in MODELS.items() if kind in (model, Record)]
        if not names:
            raise TypeError(f"{kind!r} is not the class of a record, such as Version")
        return (record for name in names for record in self._read_records(name))

    def _read_records(self, record_type: str) -> Iterator[Record]:
        tree = self.manifest.tree

        def read(line: bytes) -> Record:
            record = read_record(line, self._bag.limits)
            if record.type != record_type:
                raise ValueError(f"it is a record of type {record.type}")
            if record.cell_id != self.manifest.cell_id:
                raise ValueError("its cell_id is not that of the export")
            if not tree.base <= record.seq < tree.size:
                raise ValueError("its seq is not one that the export covers")
            return record

        name, number = f"data/records/{record_type}.jsonl", 0
        for record in self._read_lines(name, read):
            number += 1
            yield record
        expected = getattr(self.manifest.record_counts, record_type)
        if number != expected:
            message = f"it has {number} records, and the manifest gives {expected}"
            raise ExportError(f"{self._place(name)}: {message}")

    def _read_lines(self, name: str, read: Callable[[bytes], T]) -> Iterator[T]:
        """Yield what read returns for each line. Its errors get the line's place."""
        if name not in self._bag.files:
            raise ExportError(f"{self._place(name)}: the file is missing")
        number = 0
        with open(self._bag.files[name], "rb") as file:
            # A line as long as the limit has its line feed after it.
            while line := file.readline(self._bag.limits.json_bytes + 1):
                number += 1
                where = f"{self._place(name)}:{number}"
                try:
                    value = read(line)
                    if not line.endswith(b"\n"):
                        raise ValueError("the file does not end with a line feed")
                except LimitReached as error:
                    raise LimitReached(f"{where}: {error}") from None
                except ValueError as error:
                    raise ExportError(f"{where}: {short_message(error)}") from None
                yield value

    def _holds(self, record: Record) -> bool:
        # The whole record, because a copy can have the id and other fields. Its
        # class can be a subclass of the model.
        models = (model for model in MODELS.values() if isinstance(record, model))
        kind = next(models, Record)
        held = self._once.get(kind, lambda: frozenset(map(_digest, self.records(kind))))
        return _digest(record) in held

    def destroyed(self) -> frozenset[str]:
        """Return the ids of the Versions that a Tombstone of the export targets.

        A Version can be in an earlier export of the series. The first call reads
        the Tombstones, and raises what `records` raises.
        """
        return self._once.get(
            "destroyed",
            lambda: frozenset(found.target_id for found in self.records(Tombstone)),
        )

    def _embedded(self) -> dict[str, Embedded]:
        """Return the pointer that an `embedded` Event of the export gives each
        Version, by the Version's id. A Version can be in an earlier export.

        The first call reads the Events, and raises what `records` raises.
        """

        def read() -> dict[str, Embedded]:
            found = [
                (event.seq, event.target_id, event.content)
                for event in self.records(Event)
                if event.content
            ]
            pointers: dict[str, Embedded] = {}
            for _, target, pointer in sorted(found, key=lambda one: one[0]):
                # Of two Events for one Version, which is an error, the first counts.
                pointers.setdefault(target, pointer)
            return pointers

        return self._once.get("embedded", read)

    def _stack(self) -> Stack:
        """Return the nodes of the record tree that cover what the cell had written.

        The writer makes the next export from them. This reads every record and
        `tree.jsonl`. Raises ExportError if they do not give the root of the
        manifest, and what `records` raises.
        """

        def read(text: bytes) -> Piece:
            line = read_object(TreeLine, text, self.limits)
            return Piece(line.start, line.count, from_text(line.hash))

        pieces = list(self._read_lines(TREE, read))
        for record in self.records():
            pieces.append(Piece(record.seq, 1, leaf_hash(record.to_dict())))
        stack, end = Stack(), 0
        for piece in sorted(pieces):
            if piece.start != end:
                break
            stack.add(piece)
            end = piece.end
        tree = self.manifest.tree
        if end != tree.size or to_text(stack.root()) != tree.root:
            message = "it and the records do not give the tree.root of the manifest"
            raise ExportError(f"{self._place(TREE)}: {message}")
        return stack

    def _inventory(self, document: str) -> Any:
        """Return the JSON value of the inventory of a Document's object, or None if
        the export has none.

        Raises ExportError if it is not JSON, and LimitReached if it is over a limit.
        """
        name = inventory_name(document)
        if name not in self._bag.files:
            return None
        try:
            return parse(self._bag.read(name), self.limits)
        except LimitReached as error:
            raise LimitReached(f"{self._place(name)}: {error}") from None
        except ValueError as error:
            raise ExportError(f"{self._place(name)}: {error}") from None

    # The four methods below read the export's Versions on the first call, its Events
    # if the Version was not embedded when it was written, and two of them its
    # Tombstones. Three read the inventory of the Document's object, once, to find the
    # file. They know nothing of a later export of the series: its `embedded` Events
    # and its Tombstones are for `Series`.

    def pointer(self, version: Version) -> Pointer:
        """Return the effective content pointer of a Version that this export holds
        (section 4.3).

        It is the `content` of the Version, or that of the `embedded` Event of
        this export that targets it. An Event in a later export of the series is
        not known here: use `Series.pointer` for that. Raises ValueError if this
        export does not hold the Version, and what `records` raises.
        """
        if not isinstance(version, Version) or not self._holds(version):
            raise ValueError(f"{self.path} does not hold this Version {version.id}")
        if isinstance(version.content, Embedded):
            return version.content
        return self._embedded().get(version.id, version.content)

    def content_path(self, version: Version) -> Path | None:
        """Return the file with a Version's content, or None if there is none.

        This does not check the bytes. `content_state` does. Raises what `pointer`
        raises, and ExportError if the inventory that says where the file is cannot
        be read.
        """
        return self._content_path(version, self.pointer(version))

    def content_state(self, version: Version) -> ContentState:
        """Return the state of the content of a Version that this export holds.

        This reads the content once to check its digest, a part at a time, and
        keeps the digest. A Tombstone in a later export of the series is not known
        here: use `Series.content_state` for that. Raises what `content_path` raises.
        """
        return self._content_state(version, self.pointer(version))

    def read_content(self, version: Version) -> bytes:
        """Return the content of a Version that this export holds.

        Raises ContentUnavailable if its state is not *verified*, and what
        `content_path` raises. The content can be larger than the memory: use
        `content_state` and `content_path` then.
        """
        return self._read_content(version, self.pointer(version))

    # These take the pointer, because a Series finds it in another export than the
    # one that holds the Version.

    def _content_name(self, version: Version, pointer: Pointer) -> str | None:
        if not isinstance(pointer, Embedded):
            return None
        if self.manifest.scope.content != "included":
            return None
        document = version.document_id
        contents = self._once.get(
            ("contents", document), lambda: stored_contents(self._inventory(document))
        )
        name = stored_name(document, contents.get(version.id))
        return name if name in self._bag.files else None

    def _content_path(self, version: Version, pointer: Pointer) -> Path | None:
        name = self._content_name(version, pointer)
        return Path(self._bag.files[name]) if name else None

    def _content_state(self, version: Version, pointer: Pointer) -> ContentState:
        name = self._content_name(version, pointer)
        digest = f"sha512:{self._bag.digest(name)}" if name else None
        return self._state(version, pointer, digest)

    def _read_content(self, version: Version, pointer: Pointer) -> bytes:
        path = self._content_path(version, pointer)
        data = path.read_bytes() if path else None
        digest = None if data is None else sha512(data)
        state = self._state(version, pointer, digest)
        if data is None or state is not ContentState.VERIFIED:
            raise ContentUnavailable(version, state)
        return data

    def _state(
        self, version: Version, pointer: Pointer, digest: str | None
    ) -> ContentState:
        """Apply the table of section 6.6. digest is that of the bytes, if any."""
        # An Event's pointer has the digest of the Version's own. If it does not,
        # the bytes are still checked against what the Version says.
        if digest is not None and digest != version.content.digest:
            return ContentState.CORRUPT
        if version.id in self.destroyed():
            return ContentState.DESTROYED
        if isinstance(pointer, Fingerprint):
            return ContentState.FINGERPRINT
        if isinstance(pointer, Referenced):
            return ContentState.EXTERNAL
        if digest is not None:
            return ContentState.VERIFIED
        if self.manifest.scope.content == "omitted":
            return ContentState.OMITTED
        return ContentState.MISSING


def _digest(record: Record) -> bytes:
    """Return a digest that is the same for equal records."""
    return hashlib.sha512(canonical(record.to_dict()).encode()).digest()
