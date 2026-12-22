"""The content of a cell, as files on a disk of this computer.

The directory of the content has:

    cell.json      the id of the cell, and that of this directory. Those who read
                   contents share a lock of this file, and a destruction has it alone
    ocfl/          an OCFL storage root, with one object for each Document
    wrapped-keys/  a copy of the encrypted keys, which the last destruction made
    changing       the Documents whose objects a writer is changing, and the number of
                   records that the cell had before
    work/          files that are not finished
    .lock          what one writer at a time locks

The storage root has the layout of section 7.1 of the spec, and the objects have the
identifiers of section 7.2. The versions of an object are numbered in the order in which
the cell kept them, and the database has their numbers. Each file is named `content`:
the names that the sources gave would be in the clear here. Section 7.5 leaves both to
the cell. The files are encrypted, and the digests are those of the encrypted bytes, so
any OCFL tool can check the storage root without a key.

A file is encrypted in `work/` first. A writer that has the lock then moves it into the
object of its Document, and only after that the database gets the record. If the writer
is killed in between, `changing` says which objects can have a version with no record.
The database knows how many versions are right, and the next writer removes the others.
"""

import fcntl
import hashlib
import json
import os
import shutil
from collections.abc import Generator, Iterable
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

from mekoria import ids
from mekoria.bag import (
    LAYOUT,
    LAYOUT_CONFIG,
    LAYOUT_CONFIG_FILE,
    LAYOUT_FILE,
    content_place,
    object_directory,
)
from mekoria.export.disk import flush_directory, flush_tree, make_directory
from mekoria.schema import SPEC_VERSION
from mekoria.sdk import Content, read_content
from mekoria_core.sealing import Sealer, new_key, open_sealed

_INVENTORY = "inventory.json"
_SIDECAR = "inventory.json.sha512"
_FILE = "content"
"""The name of every file in an OCFL version."""


@dataclass(frozen=True)
class Staged:
    """A content that was read and encrypted, and is in no object yet."""

    file: Path
    key: bytes = field(repr=False)
    digest: str
    """That of the plain bytes, with `sha512:` before it."""
    stored_digest: str
    """That of the encrypted bytes, in hexadecimal only."""


@dataclass(frozen=True)
class Placed:
    """Where a staged content goes."""

    document: str
    number: int
    """That of the OCFL version."""
    version_id: str
    created: str
    """The `recorded_at` of the pointer record."""
    staged: Staged


class ContentStore:
    """The files of one cell, for one `Store`.

    The methods that say so need the lock of `locked`.
    """

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self._cell = directory / "cell.json"
        self._root = directory / "ocfl"
        self._copies = directory / "wrapped-keys"
        self._changing = directory / "changing"
        self._work = directory / "work"
        self._own: Path | None = None
        """The directory in `work/` that this object made."""
        self._own_lock: BinaryIO | None = None
        self._held: set[BinaryIO] = set()
        """The files whose locks `locked` and `in_use` have now."""
        self._process = os.getpid()

    @contextmanager
    def locked(self) -> Generator[None]:
        """Wait until no other process has the lock, and take it.

        The system releases it if the process is killed. The database has a lock for
        writers too. But it releases that one when a connection breaks, and the
        process that had it can still be moving files.
        """
        with open(self.directory / ".lock", "ab") as file:
            try:
                self._lock(file, fcntl.LOCK_EX)
                self._work.mkdir(exist_ok=True)
                yield
            finally:
                self._unlock(file)

    @contextmanager
    def in_use(self, *, alone: bool = False) -> Generator[None]:
        """Wait until no other process is here alone, or with alone, until none is here.

        The system releases this too if the process is killed. The lock is that of
        `cell.json`, as each such directory has this file and no program replaces it.
        It is only read, so a process that reads contents needs no permission to write.
        """
        with open(self._cell, "rb") as file:
            try:
                self._lock(file, fcntl.LOCK_EX if alone else fcntl.LOCK_SH)
                yield
            finally:
                self._unlock(file)

    def _lock(self, file: BinaryIO, operation: int) -> None:
        self._held.add(file)
        fcntl.flock(file.fileno(), operation)

    def _unlock(self, file: BinaryIO) -> None:
        # To close it is not enough: a child process can have the open file too. If the
        # child gets here, it leaves the lock, which is that of its parent.
        if not file.closed and os.getpid() == self._process:
            fcntl.flock(file.fileno(), fcntl.LOCK_UN)
        self._held.discard(file)

    def create(self, cell_id: str) -> str:
        """Make the directory for a cell, or finish one that was begun for it, and
        return its id.

        Raises ValueError if it has something else.
        """
        make_directory(self.directory)
        with self.locked():
            names = {path.name for path in self.directory.iterdir()}
            if self._cell.name in names:
                directory_id = self._directory_id(cell_id)
            elif others := names - {".lock", "work", ".DS_Store"}:
                message = f"{self.directory} is for the content of a cell, and has"
                raise ValueError(f"{message} another file: {min(others)}")
            else:
                directory_id = ids.uuid7()
                value = {"cell_id": cell_id, "directory_id": directory_id}
                self._write(self._cell, [_json(value)])
            if not self._root.exists():
                new = self._work / f"{ids.uuid7()}.partial"
                (new / LAYOUT_CONFIG_FILE).parent.mkdir(parents=True)
                layout = {
                    "extension": LAYOUT,
                    "description": f"Mekoria spec v{SPEC_VERSION}, 7.1",
                }
                (new / "0=ocfl_1.1").write_bytes(b"ocfl_1.1\n")
                (new / LAYOUT_FILE).write_bytes(_json(layout))
                (new / LAYOUT_CONFIG_FILE).write_bytes(_json(LAYOUT_CONFIG))
                flush_tree(new)
                os.rename(new, self._root)
                flush_directory(self.directory)
        return directory_id

    def check(self, cell_id: str, directory_id: str) -> None:
        """Raise ValueError if this is not the directory that the cell uses."""
        if self._directory_id(cell_id) != directory_id:
            message = f"{self.directory} is not the directory that cell {cell_id} uses"
            raise ValueError(f"{message}: that one has the id {directory_id}")

    def has_objects(self) -> bool:
        return any(
            path.is_dir() and path.name != "extensions" for path in self._root.iterdir()
        )

    def _directory_id(self, cell_id: str) -> str:
        try:
            value = json.loads(self._cell.read_bytes())
        except FileNotFoundError:
            message = f"{self.directory} does not have the content of a cell"
            raise ValueError(message) from None
        if value["cell_id"] != cell_id:
            message = f"{self.directory} has the content of cell {value['cell_id']}"
            raise ValueError(f"{message}, not of {cell_id}")
        return value["directory_id"]

    def close(self) -> None:
        """Release the locks, and remove what was staged and is in no object.

        No method of the store may run meanwhile: it can be moving files, or destroying
        master keys.
        """
        # An interrupt can come while a `with` statement begins or ends, and then
        # `locked` or `in_use` does not release its lock.
        for file in list(self._held):
            self._unlock(file)
        # Two threads can be here at once: one that closes the store, and one whose
        # method has just ended.
        own, lock = self._own, self._own_lock
        if own is not None and lock is not None:
            shutil.rmtree(own, ignore_errors=True)
            lock.close()
            self._own = self._own_lock = None

    # Staging, which needs no lock

    def stage(self, content: Content) -> Staged | OSError:
        """Read a content once, and encrypt it with a new key.

        Returns the error if the source cannot give the content.
        """
        path = self._workspace() / ids.uuid7()
        key = new_key()
        staged = None
        try:
            with open(path, "xb") as file:
                sealer = Sealer(file, key)
                digest = read_content(content, sealer)
                if isinstance(digest, OSError):
                    return digest
                staged = Staged(path, key, digest, sealer.finish())
            return staged
        finally:
            if staged is None:
                path.unlink(missing_ok=True)

    def discard(self, staged: Staged) -> None:
        """Remove a staged file, if it is not in an object now.

        A child process made with fork leaves it, as its parent can still store it.
        """
        if os.getpid() == self._process:
            staged.file.unlink(missing_ok=True)

    def _workspace(self) -> Path:
        if self._own is None:
            with self.locked():
                self._remove_what_was_left()
                own = self._work / ids.uuid7()
                own.mkdir(mode=0o700)
                self._own_lock = _try_lock(own)
                self._own = own
        return self._own

    def _remove_what_was_left(self) -> None:
        """Remove the directories in `work/` whose process has ended, and the files
        that only a writer with the lock makes."""
        for left in self._work.iterdir():
            if left.suffix == ".partial":
                shutil.rmtree(left) if left.is_dir() else left.unlink()
            elif left.is_dir():
                try:
                    lock = _try_lock(left)
                except OSError:
                    # A store that closes is removing it. The error is ENOENT, and on
                    # macOS also EINVAL. After another error, the next store that
                    # begins to write tries again.
                    continue
                if lock is not None:
                    # Here too, a store that closes can be removing the same files.
                    shutil.rmtree(left, ignore_errors=True)
                    lock.close()

    # Changing the objects, which needs the lock

    def add(self, placed: Iterable[Placed], size: int) -> None:
        """Put contents into the objects of their Documents, and all of it on the disk.

        The numbers of each Document follow on the versions that its object has. size
        is the number of records that the cell has without those of the transaction
        that keeps these contents. Call `settle` after the transaction.

        Raises RuntimeError if an object does not have the versions before.
        """
        objects: dict[str, list[Placed]] = {}
        for one in placed:
            objects.setdefault(one.document, []).append(one)
        inventories = {document: self._inventory(document) for document in objects}
        for document, versions in objects.items():
            held = len(inventories[document]["versions"])
            if held != versions[0].number - 1:
                message = f"{self._object(document)} has {held} versions, and the"
                raise RuntimeError(
                    f"{message} database has {versions[0].number - 1} for it: one of "
                    "the two comes from an older backup, or was changed"
                )
        note = {"documents": list(objects), "size": size}
        self._write(self._changing, [_json(note)])

        # Everything is complete and on the disk before it gets its name.
        build = self._workspace() / "build"
        shutil.rmtree(build, ignore_errors=True)
        for document, versions in objects.items():
            part, inventory = build / document, inventories[document]
            for one in versions:
                place = content_place(f"v{one.number}", _FILE)
                (part / place).parent.mkdir(parents=True)
                os.rename(one.staged.file, part / place)
                _add_version(inventory, one, place)
            if versions[0].number == 1:
                (part / "0=ocfl_object_1.1").write_bytes(b"ocfl_object_1.1\n")
            for name, data in _inventory_files(inventory).items():
                (part / name).write_bytes(data)
        flush_tree(build)

        changed = set()
        for document, versions in objects.items():
            part, target = build / document, self._object(document)
            if versions[0].number == 1:
                target.parent.mkdir(parents=True, exist_ok=True)
                os.rename(part, target)
            else:
                for one in versions:
                    os.rename(part / f"v{one.number}", target / f"v{one.number}")
                for name in (_INVENTORY, _SIDECAR):
                    os.replace(part / name, target / name)
                changed.add(target)
            changed.update((target.parent, target.parent.parent))
        self._flush(changed)

    def settle(self) -> None:
        """Forget which objects were changed. Their versions all have records now."""
        self._changing.unlink(missing_ok=True)
        if self._own is not None:
            shutil.rmtree(self._own / "build", ignore_errors=True)

    def unfinished(self) -> tuple[list[str], int] | None:
        """Return the ids of the Documents whose objects a killed writer changed, and
        the number of records that the cell had before, or None if none was killed."""
        try:
            note = json.loads(self._changing.read_bytes())
        except FileNotFoundError:
            return None
        return note["documents"], note["size"]

    def cut(self, document: str, number: int) -> None:
        """Remove the versions of an object after the one with a number.

        With the number 0, the object is removed. This can be done again if it was
        interrupted.

        Raises RuntimeError if the object does not have the version with the number.
        """
        target = self._object(document)
        if number == 0:
            if target.exists():
                shutil.rmtree(target)
            # OCFL allows no empty directory here, and a writer can have made these
            # two without the object.
            for directory in (target.parent, target.parent.parent):
                with suppress(OSError):
                    directory.rmdir()
            changed = {target.parent, target.parent.parent}
        else:
            # The inventory and its digest can be of two states, if the writer was
            # killed between them.
            inventory = self._inventory(document, check=False)
            if f"v{number}" not in inventory["versions"]:
                message = f"{target} does not have version v{number}"
                raise RuntimeError(f"{message}, which the database has for it")
            for name in list(inventory["versions"]):
                if int(name[1:]) > number:
                    del inventory["versions"][name]
            inventory["head"] = f"v{number}"
            places: dict[str, list[str]] = {}
            for digest, found in inventory["manifest"].items():
                for place in found:
                    if int(place.partition("/")[0][1:]) <= number:
                        places.setdefault(digest, []).append(place)
            inventory["manifest"] = places
            for name, data in _inventory_files(inventory).items():
                self._write(target / name, [data])
            for version in target.glob("v*"):
                if int(version.name[1:]) > number:
                    shutil.rmtree(version)
            changed = {target}
        self._flush(path for path in changed if path.exists())

    def save_keys(
        self, master_key_id: str, wrapped: Iterable[tuple[str, bytes]]
    ) -> None:
        """Save a copy of the encrypted keys, and remove the older copies.

        Without it, an older backup of the database would have the keys only as the
        old master key encrypted them, and that one is destroyed after this.
        """
        make_directory(self._copies)
        new = self._copies / f"{master_key_id}.jsonl"
        lines = (
            json.dumps({"version_id": id, "wrapped": key.hex()}).encode() + b"\n"
            for id, key in wrapped
        )
        self._write(new, lines)
        for path in self._copies.iterdir():
            if path != new:
                path.unlink()
        self._flush([self._copies])

    # Reading, which needs no lock

    def open(self, document: str, number: int, key: bytes) -> BinaryIO:
        """Open a content to read its plain bytes, as `open_sealed` does."""
        place = content_place(f"v{number}", _FILE)
        return open_sealed(self._object(document) / place, key)

    def _object(self, document: str) -> Path:
        return self._root / object_directory(document)

    def _inventory(self, document: str, *, check: bool = True) -> dict[str, Any]:
        """Return the inventory of an object, or a new one if there is no object."""
        target = self._object(document)
        if not target.exists():
            return {
                "id": f"urn:uuid:{document}",
                "type": "https://ocfl.io/1.1/spec/#inventory",
                "digestAlgorithm": "sha512",
                "head": "",
                "manifest": {},
                "versions": {},
            }
        data = (target / _INVENTORY).read_bytes()
        if check and _sidecar(data) != (target / _SIDECAR).read_bytes():
            raise RuntimeError(f"{target / _INVENTORY} does not have its digest")
        return json.loads(data)

    def _write(self, path: Path, data: Iterable[bytes]) -> None:
        """Write a file that is complete and on the disk when it gets its name."""
        partial = self._work / f"{ids.uuid7()}.partial"
        with open(partial, "xb") as file:
            file.writelines(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(partial, path)
        flush_directory(path.parent)

    def _flush(self, directories: Iterable[Path]) -> None:
        for directory in directories:
            flush_directory(directory, drive=False)
        # Once for all of them.
        flush_directory(self._root)


def _try_lock(directory: Path) -> BinaryIO | None:
    """Lock a directory in `work/` for this process, or return None if another one
    has it. Raises OSError if the directory is not there any more."""
    file = open(directory / ".lock", "ab")
    try:
        fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        file.close()
        return None
    return file


def _json(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()


def _sidecar(inventory: bytes) -> bytes:
    return f"{hashlib.sha512(inventory).hexdigest()}  {_INVENTORY}\n".encode()


def _inventory_files(inventory: dict[str, Any]) -> dict[str, bytes]:
    """Return the inventory and its digest file, by their names."""
    data = _json(inventory)
    return {_INVENTORY: data, _SIDECAR: _sidecar(data)}


def _add_version(inventory: dict[str, Any], one: Placed, place: str) -> None:
    digest = one.staged.stored_digest
    inventory["manifest"].setdefault(digest, []).append(place)
    inventory["head"] = f"v{one.number}"
    inventory["versions"][f"v{one.number}"] = {
        "created": one.created,
        "message": one.version_id,
        "state": {digest: [_FILE]},
    }
