"""Writes an export as a BagIt bag: spec sections 6 and 7."""

import hashlib
import json
import os
from collections import Counter
from collections.abc import (
    Callable,
    Collection,
    Generator,
    Iterable,
    Iterator,
    Sequence,
)
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from io import BytesIO
from itertools import chain
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, BinaryIO, Literal, NamedTuple

from mekoria.bag import (
    INVENTORY,
    LAYOUT,
    LAYOUT_CONFIG,
    LAYOUT_CONFIG_FILE,
    LAYOUT_FILE,
    MANIFEST,
    OCFL,
    TREE,
    content_file,
    content_place,
    inventory_name,
    object_directory,
)
from mekoria.errors import ExportError, LimitReached
from mekoria.export.disk import flush_directory, flush_tree
from mekoria.export.manifest import Filter, Manifest, RecordCounts, Scope, Tree
from mekoria.export.reader import Export
from mekoria.export.series import Series
from mekoria.ids import uuid7
from mekoria.labels import Relabels
from mekoria.models import (
    Decision,
    Document,
    Edge,
    Embedded,
    Event,
    Labels,
    Record,
    Tombstone,
    Version,
    check_limits,
    record_from_dict,
    short_message,
)
from mekoria.rules import references
from mekoria.schema import RECORD_TYPES, SPEC_VERSION, context
from mekoria.tree import EMPTY_ROOT, Piece, Stack, leaf_hash, missing_nodes, to_text
from mekoria.validate import Report, validate
from mekoria.values import Limits

_CHUNK = 1024 * 1024

Content = Callable[[Version], bytes | os.PathLike | BinaryIO]
"""Gives the bytes of a Version's content, the path of a file that has them, or an open
binary file, which is read to its end and closed."""


@dataclass(frozen=True)
class RecordFilter:
    """Chooses the records of a filtered export (section 6.3)."""

    description: str
    """What the filter leaves out, for a person to read. The manifest has it."""
    keeps: Callable[[Record, Labels], bool]
    """Called with each record and its effective labels at the time of the export
    (section 3.4), which are not those of the record if an Event relabeled it. It
    returns whether the export can hold the record, as True or False: another value
    raises a TypeError. It can be called more than once with a record, and must give
    the same answer each time."""


class _Pointer(NamedTuple):
    """What the writer needs of a record that embeds a Version (section 4.3)."""

    seq: int
    version_id: str
    recorded_at: str
    digest: str


class _Block(NamedTuple):
    """What an inventory says of one version of an object (section 7.2)."""

    created: str
    message: str
    """The id of the Version."""
    digest: str
    """The digest of the file in hexadecimal. "" if the version is empty."""
    file: str
    """The name of the file. "" if the version is empty."""


def _pointer(record: Record) -> _Pointer | None:
    """Return what a record says of the Version that it embeds, or None if it does
    not embed one."""
    if not isinstance(record, Version | Event):
        return None
    if not isinstance(record.content, Embedded):
        return None
    version = record.id if isinstance(record, Version) else record.target_id
    digest = record.content.digest
    return _Pointer(record.seq, version, record.recorded_at, digest)


def write_export(
    path: str | os.PathLike,
    records: Iterable[Record],
    *,
    created_at: str,
    content: Content | None,
    cell_id: str | None = None,
    previous: Series | None = None,
    filter: RecordFilter | None = None,
    actor_id: str | None = None,
    export_id: str | None = None,
    check: bool = True,
    limits: Limits | None = None,
) -> Export:
    """Write an export to a new directory, and return it opened.

    records are all that the cell had written when it began the export, in any
    order. With previous, the export is incremental: it is added to that series, and
    records are those that the cell wrote after the series' last export. Their `seq`
    are the next positions of the cell's record tree, each once: from 0, or from
    `previous.next_seq`. created_at is what the clock of the cell said when it began
    the export, and is not compared with the times of the records or of previous. The
    hash of each record stays in memory, which takes about 300 bytes for a record, and
    each Version whose content is written takes about 11 kB more. With previous, this
    reads every record of the series' last export, whose hashes are a part of the
    tree, and takes about 230 bytes for each of those.

    cell_id is needed without previous. With previous, the cell is that of the
    series, and a cell_id that names another one raises a ValueError.

    content is called once for each Version whose content the export holds: each
    one that the records embed and that no Tombstone of the records targets. A
    record embeds a Version if it is the Version and has an `embedded` pointer, or
    if it is an `embedded` Event that targets the Version, which can then be one of
    previous. None writes an export of the records only.

    With filter, the export is filtered: it holds the records that filter keeps, and
    with content, the content of the Versions that they embed. records are still all
    of them, because the export has the hashes of those that are left out, and
    because their `relabeled` Events give the labels that filter is asked with. Two
    rules of section 6.3 come before what filter answers. A Version is left out if
    its Document is not in the series, a Document if its Source is not, and an
    `embedded` Event if its target is not. A `relabeled` or an `embedded` Event or
    a Tombstone is kept if its target is in the series, and with content, so are the
    bytes that the `embedded` Event names: filter cannot leave them out. Three more
    rules are of this writer, because an id can confirm a guess at what a record that
    is left out says (section 6.4). A `relabeled` Event or a Tombstone is left out if
    its target is not in the series, another Event if one of its recipients is not, and
    an Edge or a Decision if any record that it names is not. These rules do not look at
    the `actor_id` of a record, at the target of another Event, at the `source_id` of a
    Person or an Event, and at the Persons in the `access` of a Version: filter has to
    leave out such a record if it must not name them. A filtered export keeps all the
    records in memory. Every export of a series has a filter or none has.

    The export is validated with those of previous before it gets its name, which
    reads all of them, content included, and keeps all their records in memory:
    about 3 kB for a short one. check=False leaves this out. The export is then
    only as good as the records and previous: validate it.

    limits are those that the export is written, validated and opened with, or the
    default ones if it is None. With previous, they are those of the series, and limits
    that are not the same raise a ValueError. No record over them is written, also with
    check=False. Of the other new files, only the manifest is compared with them then.

    The files are written in a directory beside path whose name starts with
    `.mekoria-`, and which is renamed when all is done. If this raises an error,
    there is nothing at path. The exception is a disk that fails after the rename, if
    the export cannot be renamed back: then a complete export stays at path. If the
    process is killed, the directory can stay.

    Every file is flushed to the disk before the export gets its name. So a power loss
    does not leave a part of an export at path, if the disk and the file system keep
    what they were told to flush. The name is flushed before this returns, but not on
    Windows, and not if this process cannot read the directory that the export is in.
    The whole export can then be gone after a power loss.

    Raises FileExistsError if there is something at path, ValueError if the
    records or the arguments cannot make an export, LimitReached if a record that the
    export would hold is over one of the limits, ExportError if the export is not valid
    or if one of the limits keeps the validator from checking all of it, and what
    reading previous and content raise. Also raises ExportError if an object of previous
    gains a version, and its inventory is gone, does not have the digest that its digest
    file gives, or is not the same as the copy that the last version of the object has.
    With check=False, this does not find an object that is gone as a whole.

    An export of previous can have a record over the limits, if it was written with
    others. This raises LimitReached if it reads that record. It reads all of them in
    the last export; with filter, all of them in every export; and with content and an
    `embedded` Event, the Versions in every export. If it does not read that record, the
    validator does. This raises ExportError then if the record is over `json_bytes` or
    `json_depth`, and not with check=False. The manifest of the new export is read here
    too, and raises LimitReached if it is over a limit that the validator has not
    compared it with.
    """
    # Absolute, because content can change the working directory.
    target = Path(path).absolute()
    _check_free(target)
    if previous is not None and not isinstance(previous, Series):
        raise TypeError(f"previous is a {type(previous).__name__}, not a Series")
    if filter is not None and not isinstance(filter, RecordFilter):
        raise TypeError(f"filter is a {type(filter).__name__}, not a RecordFilter")
    earlier = previous.exports if previous is not None else ()
    if previous is not None:
        if limits is not None and limits != previous.limits:
            raise ValueError("the limits are not those of previous")
        limits = previous.limits
    elif limits is None:
        limits = Limits()
    _check_outside(target, earlier)
    draft = _draft(
        earlier,
        export_id=uuid7() if export_id is None else export_id,
        cell_id=cell_id,
        created_at=created_at,
        actor_id=actor_id,
        content="omitted" if content is None else "included",
        filter=None if filter is None else Filter(description=filter.description),
    )
    with TemporaryDirectory(prefix=".mekoria-", dir=target.parent) as directory:
        # Not the directory itself, which only its owner can read.
        bag = Path(directory, "export")
        _write_bag(_Files(bag), draft, records, earlier, content, filter, limits)
        if check:
            paths = [export.path for export in earlier]
            report = validate([*paths, bag], limits=limits)
            if report.result != "valid":
                raise ExportError(_problem(report, str(bag)))
        flush_tree(bag)
        _check_free(target)
        os.rename(bag, target)
        try:
            export = Export(target, limits)
            flush_directory(target.parent)
            return export
        except BaseException:
            # Back to the directory that is deleted.
            os.rename(target, bag)
            raise


def _check_free(target: Path) -> None:
    if os.path.lexists(target):
        raise FileExistsError(f"{target} exists, and an export never replaces it")


def _check_outside(target: Path, earlier: Iterable[Export]) -> None:
    """Check that the new export would not be a part of an earlier one."""
    parent = target.parent.resolve()
    above = [os.stat(directory) for directory in (parent, *parent.parents)]
    for export in earlier:
        found = os.stat(export.path)
        if any(os.path.samestat(found, directory) for directory in above):
            raise ValueError(f"{target} is inside the export {export.path}")


def _write_bag(
    files: "_Files",
    draft: Manifest,
    records: Iterable[Record],
    earlier: Sequence[Export],
    content: Content | None,
    filter: RecordFilter | None,
    limits: Limits,
) -> None:
    leaves = _Leaves(earlier[-1]._stack() if earlier else Stack(), draft.tree.base)
    written = _Records(draft, earlier, leaves, limits, has_content=content is not None)
    written.write(files, records, filter)
    manifest = draft.model_copy(
        update={"tree": leaves.write(files), "record_counts": written.counts()}
    )
    files.write_json(MANIFEST, manifest.to_dict())
    if content is not None:
        written.find_targets(files)
        _write_content(files, written, earlier, content)
    _write_tags(files, manifest)


def _draft(
    earlier: Sequence[Export],
    *,
    export_id: str,
    cell_id: str | None,
    content: Literal["included", "omitted"],
    filter: Filter | None,
    **fields: Any,
) -> Manifest:
    """Return the manifest that the export would have with no records."""
    before = earlier[-1].manifest if earlier else None
    if cell_id is None:
        if not before:
            raise ValueError("an export without previous needs a cell_id")
        cell_id = before.cell_id
    for export in earlier:
        if export.manifest.export_id == export_id:
            raise ValueError(f"the export_id is that of {export.path}")
    size = before.tree.size if before else 0
    root = before.tree.root if before else to_text(EMPTY_ROOT)
    manifest = Manifest(
        export_id=export_id,
        cell_id=cell_id,
        scope=Scope(
            range="incremental" if before else "full",
            previous_export_id=before.export_id if before else None,
            content=content,
            filter=filter,
        ),
        record_counts=RecordCounts(**dict.fromkeys(RECORD_TYPES, 0)),
        tree=Tree(base=size, size=size, root=root),
        **fields,
    )
    if before and (message := manifest.cannot_follow(before)):
        raise ValueError(f"the export cannot follow previous: {message}")
    return manifest


class _Files:
    """Writes the files of a new bag, and keeps their checksums and sizes."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self.digests: dict[str, str] = {}
        self.sizes: dict[str, int] = {}

    @contextmanager
    def open(self, name: str) -> Generator["_File", None, None]:
        path = self._root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "xb") as opened:
            file = _File(opened)
            yield file
        self.digests[name] = file.digest.hexdigest()
        self.sizes[name] = file.size

    def write(self, name: str, data: str | bytes) -> None:
        with self.open(name) as file:
            file.write(data.encode("utf-8") if isinstance(data, str) else data)

    def write_json(self, name: str, value: dict[str, Any]) -> None:
        # Section 7.2 allows no \u escape that JSON does not need.
        self.write(name, json.dumps(value, ensure_ascii=False, indent=2) + "\n")

    def read_lines(self, name: str) -> Iterator[Any]:
        """Yield the JSON value of each line of a file that was written."""
        with open(self._root / name, "rb") as file:
            yield from map(json.loads, file)


class _File:
    def __init__(self, file: BinaryIO) -> None:
        self._file = file
        self.digest = hashlib.sha512()
        self.size = 0

    def write(self, data: bytes) -> None:
        self._file.write(data)
        self.digest.update(data)
        self.size += len(data)


class _Leaves:
    """The records that the export covers, as leaves of the record tree."""

    def __init__(self, before: Stack, base: int) -> None:
        self._before = before
        """The nodes that cover the positions below base."""
        self._base = base
        self._found: dict[int, bytes] = {}
        """The hash of the record at each position."""
        self.held: list[int] = []
        """The positions of the records that the export holds."""

    def add(self, record: Record) -> None:
        """Add a record that the export holds or leaves out, in any order."""
        name = f"{record.type} {record.id}"
        if record.seq < self._base:
            message = f"its seq is {record.seq}, and the next one after the last"
            raise ValueError(f"{name}: {message} export of previous is {self._base}")
        if record.seq in self._found:
            raise ValueError(f"{name}: another record has the seq {record.seq}")
        self._found[record.seq] = leaf_hash(record.to_dict())

    def write(self, files: _Files) -> Tree:
        """Write `tree.jsonl`, and return what the manifest says of the tree.

        Raises ValueError if a position has no record. The validator cannot see this
        in the records that a filter leaves out.
        """
        base, size = self._base, self._base + len(self._found)
        pieces: list[Piece] = []
        for position in range(base, size):
            if position not in self._found:
                message = f"no record has the seq {position}, and one has a later seq"
                raise ValueError(message)
            pieces.append(Piece(position, 1, self._found[position]))
        before = {node.start: node for node in self._before.nodes}
        with files.open(TREE) as file:
            for start, count in missing_nodes(base, size, sorted(self.held)):
                if start < base:
                    digest = before[start].hash
                else:
                    covered = pieces[start - base : start - base + count]
                    digest = Stack(covered).root()
                line = {"start": start, "count": count, "hash": to_text(digest)}
                file.write(f"{json.dumps(line, separators=(',', ':'))}\n".encode())
        root = Stack([*self._before.nodes, *pieces]).root()
        return Tree(base=base, size=size, root=to_text(root))


class _Records:
    """The records of the export, and what its other files need to know of them."""

    def __init__(
        self,
        draft: Manifest,
        earlier: Sequence[Export],
        leaves: _Leaves,
        limits: Limits,
        *,
        has_content: bool,
    ) -> None:
        self._cell_id = draft.cell_id
        self._earlier = earlier
        self._leaves = leaves
        self._limits = limits
        self._has_content = has_content
        self._counts: Counter[str] = Counter()
        # These three are filled only if the export has content.
        self.pointers: list[_Pointer] = []
        """What the records say of the Versions that they embed."""
        self.versions: dict[str, Version] = {}
        """These Versions by id. `find_targets` adds those that an `embedded` Event
        targets."""
        self.destroyed: set[str] = set()
        """The ids of the Versions that a Tombstone targets."""

    def write(
        self, files: _Files, records: Iterable[Record], filter: RecordFilter | None
    ) -> None:
        held: Iterable[Record] = map(self._covered, records)
        if filter is not None:
            earlier = (one.id for export in self._earlier for one in export.records())
            given = list(held)
            relabels = Relabels()
            for record in given:
                relabels.add(record)
            held = _choose(given, filter, set(earlier), relabels)
        with ExitStack() as stack:
            lines = {
                name: stack.enter_context(files.open(f"data/records/{name}.jsonl"))
                for name in RECORD_TYPES
            }
            for record in held:
                self._add(record)
                line = record.to_json().encode()
                try:
                    check_limits(line, self._limits)
                except LimitReached as error:
                    name = f"{record.type} {record.id}"
                    raise LimitReached(f"{name}: {error}") from None
                lines[record.type].write(line + b"\n")

    def _covered(self, given: Record) -> Record:
        """Check a record that the export covers, and return it."""
        if not isinstance(given, Record):
            raise TypeError(f"a {type(given).__name__} is not a record")
        # A record can come from model_construct, which checks nothing.
        try:
            record = record_from_dict(given.to_dict())
        except ValueError as error:
            name = f"{given.type} {getattr(given, 'id', 'without an id')}"
            raise ValueError(f"{name}: {short_message(error)}") from None
        name = f"{record.type} {record.id}"
        if record.cell_id != self._cell_id:
            raise ValueError(f"{name}: its cell_id is not that of the export")
        self._leaves.add(record)
        return record

    def _add(self, record: Record) -> None:
        self._counts[record.type] += 1
        self._leaves.held.append(record.seq)
        if not self._has_content:
            return
        if isinstance(record, Tombstone):
            self.destroyed.add(record.target_id)
        if pointer := _pointer(record):
            self.pointers.append(pointer)
            if isinstance(record, Version):
                self.versions[record.id] = record

    def find_targets(self, files: _Files) -> None:
        """Find the Versions that the `embedded` Events target.

        They are read from the files. An Event can come before its target in the
        records, and to keep every Version until then would take much memory.
        """
        wanted = {pointer.version_id for pointer in self.pointers}
        wanted -= self.versions.keys()
        if not wanted:
            return
        here = map(record_from_dict, files.read_lines("data/records/version.jsonl"))
        before = (export.records(Version) for export in self._earlier)
        for version in chain(here, *before):
            if isinstance(version, Version) and version.id in wanted:
                self.versions[version.id] = version
        if missing := wanted - self.versions.keys():
            message = "an embedded Event targets it, and no Version has this id"
            raise ValueError(f"{min(missing)}: {message}")

    def counts(self) -> RecordCounts:
        return RecordCounts(**{name: self._counts[name] for name in RECORD_TYPES})


def _choose(
    records: Sequence[Record], filter: RecordFilter, held: set[str], relabels: Relabels
) -> list[Record]:
    """Return the records that a filtered export holds (section 6.3).

    held has the ids of the records in the earlier exports of the series, and gets
    those of this one.
    """
    chosen: list[Record] = []
    later = {record.id for record in records}
    """The ids of the records that the loop has not reached."""
    # A record names only records that come before it (section 3.5). So when the loop
    # reaches a record, it knows which of those the series holds.
    for record in sorted(records, key=lambda one: one.seq):
        name = f"{record.type} {record.id}"
        # The validator cannot see this in the records that are left out.
        if record.id not in later or record.id in held:
            raise ValueError(f"{name}: another record has its id")
        later.remove(record.id)
        is_kept = filter.keeps(record, relabels.labels(record))
        if not isinstance(is_kept, bool):
            answer = type(is_kept).__name__
            raise TypeError(f"{name}: the filter gave a {answer}, not True or False")
        needs = _needs(record, is_kept=is_kept)
        if needs is None:
            continue
        if wrong := later.intersection(needs):
            message = f"it names {min(wrong)}, which does not come before it"
            raise ValueError(f"{name}: {message}")
        if held.issuperset(needs):
            chosen.append(record)
            held.add(record.id)
    return chosen


def _needs(record: Record, *, is_kept: bool) -> Collection[str] | None:
    """Return the ids of the records that the series must hold, so that the export holds
    this one. None means that the export leaves it out in any case.

    is_kept is what the filter answered.
    """
    match record:
        # The filter's answer has no effect on these two: with their target, the reader
        # needs them, and without it, they would tell of a record that is hidden.
        case Event() if record.changes or record.content:
            return (record.target_id,)
        case Tombstone():
            return (record.target_id,)
        case _ if not is_kept:
            return None
        case Version():
            return (record.document_id,)
        case Document():
            return (record.source_id,)
        case Event():
            return record.recipients or ()
        case Edge() | Decision():
            return {target for _, target in references(record.to_dict())}
    return ()


def _blocks_before(document: str, earlier: Sequence[Export]) -> list[_Block]:
    """Return the versions that a Document's object has in the earlier exports.

    They come from the inventory of the last export that has the object. It says how
    each file was named, which another writer can have chosen differently. Raises
    ExportError if it is damaged: if it is gone, if its versions are not as section
    7.2 gives them, if it does not have the digest that its digest file gives, or if
    the last version that the export has does not have a copy of it, as with the
    inventory of another export or another Document. The new versions could otherwise
    get the numbers of other ones.
    """
    root = f"{OCFL}{object_directory(document)}"
    for export in reversed(earlier):
        inventory = export._inventory(document)
        if inventory is not None:
            return _blocks_of(export, document, inventory)
        if root in export._bag.directories:
            raise ExportError(f"{export.path / root / INVENTORY}: it is missing")
    return []


def _blocks_of(export: Export, document: str, inventory: Any) -> list[_Block]:
    """Return the versions that an inventory gives, if it is the one that the export
    was written with."""
    bag, name = export._bag, inventory_name(document)

    def damaged(message: str) -> ExportError:
        return ExportError(f"{export.path / name}: {message}")

    found = []
    try:
        versions = inventory["versions"]
        for number in range(1, len(versions) + 1):
            block = versions[f"v{number}"]
            digest = file = ""
            if block["state"]:
                [(digest, [file])] = block["state"].items()
            found.append(_Block(block["created"], block["message"], digest, file))
        if not found:
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError):
        raise damaged("its versions are not as section 7.2 gives them") from None
    sidecar = f"{name}.sha512"
    given = bag.read(sidecar).lower().split() if sidecar in bag.files else []
    if given[:1] != [bag.digest(name).encode()]:
        raise damaged(f"it does not have the digest that {INVENTORY}.sha512 gives")
    # The last version that the export adds has a copy of the inventory (section 7.2).
    # An empty version before it has an inventory too, the one that was right then. So
    # the export must not have a version after the one with the copy.
    root, last = f"{OCFL}{object_directory(document)}", len(found)
    copy = f"{root}/v{last}/{INVENTORY}"
    if (
        copy not in bag.files
        or bag.digest(copy) != bag.digest(name)
        or f"{root}/v{last + 1}" in bag.directories
    ):
        message = "it is not the inventory of the last version that the export has"
        raise damaged(message)
    return found


def _write_content(
    files: _Files, records: _Records, earlier: Sequence[Export], content: Content
) -> None:
    """Write the OCFL storage root, with the objects that gained a version."""
    files.write(f"{OCFL}0=ocfl_1.1", "ocfl_1.1\n")
    description = f"Mekoria spec v{SPEC_VERSION}, 7.1"
    layout = {"extension": LAYOUT, "description": description}
    files.write_json(f"{OCFL}{LAYOUT_FILE}", layout)
    files.write_json(f"{OCFL}{LAYOUT_CONFIG_FILE}", LAYOUT_CONFIG)
    # The order of seq is that of the OCFL versions.
    objects: dict[str, list[_Pointer]] = {}
    for pointer in sorted(records.pointers):
        document = records.versions[pointer.version_id].document_id
        objects.setdefault(document, []).append(pointer)
    for document, pointers in objects.items():
        inventory = _Inventory(document)
        for block in _blocks_before(document, earlier):
            inventory.add(block)
        root = f"{OCFL}{object_directory(document)}"
        files.write(f"{root}/0=ocfl_object_1.1", "ocfl_object_1.1\n")
        for pointer in pointers:
            version = records.versions[pointer.version_id]
            digest = file = ""
            is_filled = version.id not in records.destroyed
            if is_filled:
                digest = pointer.digest.removeprefix("sha512:")
                file = content_file(version.filename)
            name = inventory.add(_Block(pointer.recorded_at, version.id, digest, file))
            if is_filled:
                place = f"{root}/{content_place(name, file)}"
                _copy(files, place, version, pointer.digest, content)
            # No other version directory has an inventory: each one would list
            # every version before it. An empty version has no other file.
            if pointer is pointers[-1] or not is_filled:
                inventory.write(files, f"{root}/{name}")
        inventory.write(files, root)


class _Inventory:
    """The inventory of one OCFL object (section 7.2)."""

    def __init__(self, document: str) -> None:
        self._value: dict[str, Any] = {
            "id": f"urn:uuid:{document}",
            "type": "https://ocfl.io/1.1/spec/#inventory",
            "digestAlgorithm": "sha512",
            "head": "",
            "manifest": {},
            "versions": {},
        }

    def add(self, block: _Block) -> str:
        """Add the next version, and return its name, such as v1."""
        name = f"v{len(self._value['versions']) + 1}"
        state = {}
        if block.digest:
            state = {block.digest: [block.file]}
            place = content_place(name, block.file)
            self._value["manifest"].setdefault(block.digest, []).append(place)
        self._value["head"] = name
        self._value["versions"][name] = {
            "created": block.created,
            "message": block.message,
            "state": state,
        }
        return name

    def write(self, files: _Files, directory: str) -> None:
        name = f"{directory}/{INVENTORY}"
        files.write_json(name, self._value)
        files.write(f"{name}.sha512", f"{files.digests[name]}  inventory.json\n")


def _copy(
    files: _Files, name: str, version: Version, digest: str, content: Content
) -> None:
    """Write the content of a Version, and check that it has the digest."""
    given = content(version)
    if isinstance(given, bytes):
        given = BytesIO(given)
    elif isinstance(given, os.PathLike):
        given = open(given, "rb")
    elif not hasattr(given, "read"):
        raise TypeError(
            f"content gave a {type(given).__name__} for version {version.id}, "
            "not bytes, a Path or an open file"
        )
    # First what was given, so that it is closed also if the other cannot be opened.
    with given as source, files.open(name) as file:
        while chunk := source.read(_CHUNK):
            file.write(chunk)
    if f"sha512:{files.digests[name]}" != digest:
        raise ValueError(
            f"version {version.id}: the content given does not have its digest"
        )


def _write_tags(files: _Files, manifest: Manifest) -> None:
    """Write the context and the tag files of the bag (sections 6.1 and 6.5)."""
    files.write("data/context.jsonld", context())
    payload = sorted(files.digests)
    scope = manifest.scope
    label = scope.range + (", metadata-only" if scope.content == "omitted" else "")
    label += ", filtered" if scope.filter else ""
    files.write("bagit.txt", "BagIt-Version: 1.0\nTag-File-Character-Encoding: UTF-8\n")
    files.write(
        "bag-info.txt",
        f"Bagging-Date: {manifest.created_at[:10]}\n"
        f"External-Identifier: urn:uuid:{manifest.export_id}\n"
        f"Mekoria-Spec-Version: {SPEC_VERSION}\n"
        f"Mekoria-Cell-Id: {manifest.cell_id}\n"
        f"Mekoria-Created-At: {manifest.created_at}\n"
        f"Mekoria-Export-Scope: {label}\n"
        f"Payload-Oxum: {sum(files.sizes[name] for name in payload)}.{len(payload)}\n",
    )

    def checksums(names: Iterable[str]) -> str:
        return "".join(f"{files.digests[name]}  {name}\n" for name in names)

    # The path rules of section 7.3 leave no name that BagIt would escape.
    files.write("manifest-sha512.txt", checksums(payload))
    tags = ("bag-info.txt", "bagit.txt", "manifest-sha512.txt")
    files.write("tagmanifest-sha512.txt", checksums(tags))


def _problem(report: Report, bag: str) -> str:
    """Return a message with the first problem that the validator found."""
    if report.failed:
        first = report.failed[0]
        text = f"{first.name} fails at {first.where}: {first.message}"
    else:
        first = report.not_made[0]
        text = f"{first.name} was not made: {first.reason}"
    if first.export != bag:
        text = f"in {first.export}, {text}"
    more = len(report.failed or report.not_made) - 1
    others = f" (and {more} more)" if more else ""
    return f"the export is not valid, so it was not written: {text[:1000]}{others}"
