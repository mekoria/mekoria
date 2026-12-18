"""Reads the records and the content of one export."""

import hashlib
import os
from collections.abc import Callable, Hashable, Iterator
from enum import StrEnum
from pathlib import Path
from typing import Any, TypeVar, overload

from mekoria.bag import CHAIN, MANIFEST, Bag, content_name
from mekoria.errors import (
    ContentUnavailable,
    ExportError,
    LimitReached,
    UnsupportedVersion,
)
from mekoria.export.manifest import ChainLine, Manifest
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
from mekoria.values import Limits, canonical, instant, next_chain_hash, sha512

R = TypeVar("R", bound=Record)
T = TypeVar("T")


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
    has as many records as the manifest gives. `chained` also checks the hash
    chain. Nothing here checks the checksums of the bag, or compares one record
    with another in any other way. `mekoria.validate` does.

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
        self._created = instant(self.manifest.created_at)
        self._after: int | None = None
        """The created_at of the export before, if a Series opened this one."""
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

        The order of the records has no meaning. Raises ExportError at the first
        line that does not follow the spec, and LimitReached at one over a limit.
        A file with too few or too many records raises ExportError at its end.
        """
        names = [name for name, model in MODELS.items() if kind in (model, Record)]
        if not names:
            raise TypeError(f"{kind!r} is not the class of a record, such as Version")
        return (record for name in names for record in self._read_records(name))

    def _read_records(self, record_type: str) -> Iterator[Record]:
        def read(line: bytes) -> Record:
            record = read_record(line, self._bag.limits)
            if record.type != record_type:
                raise ValueError(f"it is a record of type {record.type}")
            if record.cell_id != self.manifest.cell_id:
                raise ValueError("its cell_id is not that of the export")
            recorded = instant(record.recorded_at)
            if recorded > self._created:
                raise ValueError(
                    "its recorded_at is later than the export's created_at"
                )
            if self._after is not None and recorded <= self._after:
                raise ValueError("its recorded_at is not later than the export before")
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

    def chained(
        self, only: Callable[[Event | Tombstone], bool] | None = None
    ) -> Iterator[Event | Tombstone]:
        """Yield the Events and the Tombstones in the order of the hash chain.

        This first checks `chain.jsonl` as section 6.4 says: each line is the
        record after the one before, no record is earlier than one before it, and
        the lines agree with the manifest. It yields nothing if a check fails. A
        filtered export has lines without a record, and this yields nothing for
        them.

        It reads every record before it yields the first one, and keeps them in
        memory until the last one is yielded: about 3 kB for a small record, and
        more for a larger one. With only, it yields and keeps those for which only
        returns True, and each other record takes about 0.7 kB. The check is
        still of them all.

        Raises ExportError where the chain does not follow the spec, TypeError if
        only returns something other than True or False, and what `records`
        raises.
        """

        def keep(record: Event | Tombstone) -> Event | Tombstone | None:
            if only is None:
                return record
            answer = only(record)
            if not isinstance(answer, bool):
                raise TypeError(f"only returned {answer!r}, which is not a bool")
            return record if answer else None

        yield from self._chain(keep)

    def _chain(self, keep: Callable[[Event | Tombstone], T | None]) -> list[T]:
        """Check the chain, and return what keep returns for each Event and
        Tombstone, without the None values, in the order of the chain.

        Only what keep returns stays in memory, with two hashes for each record.
        """
        waiting: dict[str, tuple[str | None, int, T | None]] = {}
        for kind in (Event, Tombstone):
            for record in self.records(kind):
                times = instant(record.recorded_at)
                waiting[record.chain_hash()] = (record.prev_hash, times, keep(record))
        chain = self.manifest.chain
        previous, latest, length, omitted = chain.base, None, 0, 0
        found: list[T] = []

        def read(text: bytes) -> None:
            nonlocal previous, latest, length, omitted
            line = read_object(ChainLine, text, self.limits)
            length += 1
            if line.omitted is not None:
                omitted += 1
                previous = next_chain_hash(previous, line.omitted)
                return
            if line.hash not in waiting:
                raise ValueError("no record left has this chain hash")
            before, recorded, kept = waiting.pop(line.hash)
            if before != previous:
                message = "the prev_hash of its record is not the hash before it"
                raise ValueError(message)
            if latest is not None and recorded < latest:
                raise ValueError("its record is earlier than one before it")
            previous, latest = line.hash, recorded
            if kept is not None:
                found.append(kept)

        for _ in self._read_lines(CHAIN, read):
            pass
        # The manifest's numbers agree with the number of Events and Tombstones, so
        # no record is left if the lines agree with them.
        if (length, omitted) != (chain.length, chain.omitted):
            message = f"it has {length} lines, {omitted} of them omitted, and the "
            message += f"manifest gives {chain.length} and {chain.omitted}"
            raise ExportError(f"{self._place(CHAIN)}: {message}")
        if previous != chain.head:
            message = "its last chain hash is not the chain.head of the manifest"
            raise ExportError(f"{self._place(CHAIN)}: {message}")
        return found

    # The three methods below read the export's Versions on the first call, and two
    # of them its Tombstones.

    def content_path(self, version: Version) -> Path | None:
        """Return the file with a Version's content, or None if there is none.

        This does not check the bytes. `content_state` does. Raises ValueError if
        this export does not hold the Version, and what `records` raises.
        """
        name = self._content_name(version)
        return Path(self._bag.files[name]) if name else None

    def _content_name(self, version: Version) -> str | None:
        if not isinstance(version, Version) or not self._holds(version):
            raise ValueError(f"{self.path} does not hold this Version {version.id}")
        pointer = version.content
        if not isinstance(pointer, Embedded):
            return None
        if self.manifest.scope.content != "included":
            return None
        name = content_name(version.document_id, pointer.version, pointer.path)
        return name if name in self._bag.files else None

    def content_state(self, version: Version) -> ContentState:
        """Return the state of the content of a Version that this export holds.

        This reads the content once to check its digest, a part at a time, and
        keeps the digest. A Tombstone in a later export of the series is not known
        here: use `Series.content_state` for that. Raises ValueError if this export
        does not hold the Version, and what `records` raises.
        """
        name = self._content_name(version)
        digest = f"sha512:{self._bag.digest(name)}" if name else None
        return self._state(version, digest)

    def read_content(self, version: Version) -> bytes:
        """Return the content of a Version that this export holds.

        Raises ContentUnavailable if its state is not *verified*, ValueError if
        this export does not hold the Version, and what `records` raises. The
        content can be larger than the memory: use `content_state` and
        `content_path` then.
        """
        path = self.content_path(version)
        data = path.read_bytes() if path else None
        state = self._state(version, None if data is None else sha512(data))
        if data is None or state is not ContentState.VERIFIED:
            raise ContentUnavailable(version, state)
        return data

    def _state(self, version: Version, digest: str | None) -> ContentState:
        """Apply the table of section 6.6. digest is that of the bytes, if any."""
        pointer = version.content
        if digest is not None and digest != pointer.digest:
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
