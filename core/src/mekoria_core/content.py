"""The content of a cell, as files on a disk of this computer.

The directory of the content has:

    cell.json           the id of the cell, and that of this directory. Those who read
                        contents share a lock of this file, and a destruction has it
                        alone
    ocfl/               an OCFL storage root, with one object for each Document
    wrapped-keys.jsonl  a copy of the encrypted keys
    records.jsonl       the log: every record of the cell, encrypted
    changing            the Documents whose objects a writer is changing
    work/               files that are not finished
    .lock               what one writer at a time locks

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

The keys and the log are here for `restore_store`, which makes the database again from
the exports and a copy of this directory. Both are on the disk before the transaction of
the database ends, first the files, then the keys, then the log.

The file of the keys can have a line for a content that the cell did not keep in the
end. The last line of a Version counts.

The log has a line for each transaction that added records, with these records. After
the transaction has ended, a second line says so. If the writer is killed in between,
the database knows whether it has these records. If it has, the next writer adds the
second line. If it has not, the transaction was undone, and the next writer removes the
line, or adds one that begins at the same position: the last one counts. So the log and
the database always have the same records. If the log has more, the database is from an
older backup.
"""

import fcntl
import hashlib
import json
import os
import shutil
from base64 import b64decode, b64encode
from collections.abc import Generator, Iterable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field, replace
from itertools import chain
from pathlib import Path
from typing import Any, BinaryIO
from uuid import UUID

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


@dataclass(frozen=True)
class Logged:
    """The records that one transaction added, as the log has them."""

    start: int
    """The number of records before it, which is the position of the first one."""
    stop: int
    """The number of records after it."""
    leaf: str
    """The leaf hash of the last record, in hexadecimal."""
    sealed: bytes | None = field(default=None, repr=False)
    """The records, encrypted. None in the line that says that the transaction ended."""


class ContentStore:
    """The files of one cell, for one `Store`.

    The methods that say so need the lock of `locked`.
    """

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self._cell = directory / "cell.json"
        self._root = directory / "ocfl"
        self._key_copies = directory / "wrapped-keys.jsonl"
        self._log = directory / "records.jsonl"
        self._changing = directory / "changing"
        self._work = directory / "work"
        self._logged: Logged | None = None
        """What `log` wrote for the transaction that is open now."""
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
                # The transaction before this one can have failed after `log`.
                self._logged = None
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
                directory_id = self.directory_id(cell_id)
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
        if self.directory_id(cell_id) != directory_id:
            message = f"{self.directory} is not the directory that cell {cell_id} uses"
            raise ValueError(f"{message}: that one has the id {directory_id}")

    def has_objects(self) -> bool:
        return any(
            path.is_dir() and path.name != "extensions" for path in self._root.iterdir()
        )

    def directory_id(self, cell_id: str) -> str:
        """Return the id of this directory. Raises ValueError if it does not have the
        content of the cell, and RuntimeError if the file that says so is damaged."""
        try:
            value = json.loads(self._cell.read_bytes())
            found, directory_id = value["cell_id"], str(UUID(value["directory_id"]))
        except FileNotFoundError:
            message = f"{self.directory} does not have the content of a cell"
            raise ValueError(message) from None
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise RuntimeError(f"{self._cell} is damaged") from error
        if found != cell_id:
            message = f"{self.directory} has the content of cell {found}"
            raise ValueError(f"{message}, not of {cell_id}")
        return directory_id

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

    def add(self, placed: Iterable[Placed]) -> None:
        """Put contents into the objects of their Documents, and all of it on the disk.

        The numbers of each Document follow on the versions that its object has. Call
        `settle` after the transaction that keeps these contents.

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
        self._write(self._changing, [_json({"documents": list(objects)})])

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
        """Say in the log that the transaction ended, and forget which objects were
        changed. Their versions all have records now."""
        if self._logged is not None:
            try:
                # This is not flushed. If it is lost, the next writer does it again.
                self._append(self._log, [_log_line(self._logged)], is_flushed=False)
            except OSError:
                # The records are written, so a full disk is no error. The next writer
                # does the rest.
                return
        self._changing.unlink(missing_ok=True)
        if self._own is not None:
            shutil.rmtree(self._own / "build", ignore_errors=True)

    def unfinished(self) -> list[str]:
        """Return the ids of the Documents whose objects a killed writer changed. Raises
        RuntimeError if the file that says so is damaged."""
        try:
            documents = json.loads(self._changing.read_bytes())["documents"]
            return [str(UUID(document)) for document in documents]
        except FileNotFoundError:
            return []
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise RuntimeError(f"{self._changing} is damaged") from error

    def cut(self, document: str, number: int) -> None:
        """Remove the versions of an object after the one with a number.

        With the number 0, the object is removed. This can be done again if it was
        interrupted. If the object does not have the version with the number, files of
        it were lost, and there is nothing to remove.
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
            if not (target / _INVENTORY).exists():
                return
            # The inventory and its digest can be of two states, if the writer was
            # killed between them.
            inventory = self._inventory(document, check=False)
            if f"v{number}" not in inventory["versions"]:
                return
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

    # The copy of the keys, which needs the lock

    def save_keys(
        self,
        master_key_id: str,
        records_key: bytes,
        wrapped: Iterable[tuple[str, bytes]],
    ) -> None:
        """Save a copy of all the encrypted keys in place of the one before.

        records_key is that of the log, encrypted like the others.
        """
        first = {"master_key_id": master_key_id, "records_key": records_key.hex()}
        self._write(self._key_copies, chain([_line(first)], map(_key_line, wrapped)))

    def add_keys(self, wrapped: Iterable[tuple[str, bytes]]) -> None:
        """Add encrypted keys to the copy, and put them on the disk."""
        self._append(self._key_copies, map(_key_line, wrapped))

    def _append(
        self, path: Path, lines: Iterable[bytes], *, is_flushed: bool = True
    ) -> None:
        is_new = not path.exists()
        with open(path, "a+b") as file:
            # A writer that was killed can have left a part of a line.
            file.truncate(_end_of_lines(file))
            file.writelines(lines)
            file.flush()
            if is_flushed:
                os.fsync(file.fileno())
        if is_new and is_flushed:
            flush_directory(self.directory)

    # The log, which needs the lock

    def save_log(self, lines: Iterable[Logged]) -> None:
        """Save a log in place of the one before. The database has its records."""
        self._write(self._log, _ended(lines))

    def add_to_log(self, lines: Iterable[Logged]) -> None:
        """Add records that the database had before this transaction."""
        self._append(self._log, _ended(lines))
        # These lines come after that of `cut_log`, so its transaction ended.
        self._logged = None

    def log(self, one: Logged) -> None:
        """Add the records of the transaction that is open now, and put them on the
        disk. `settle` says later that it ended. If this is called again before that,
        the last call counts."""
        end = replace(one, sealed=None)
        if self._logged == end:
            return  # A destruction was finished, and the caller added nothing more.
        self._append(self._log, [_log_line(one)])
        # This empties the cache of the drive too, which can have the keys.
        flush_directory(self.directory)
        self._logged = end

    def cut_log(self, end: int, last: Logged | None) -> None:
        """Remove what the log has after a place, where the last line ends whose records
        the database has. If no line says yet that its transaction ended, `settle` does,
        or the next line shows it."""
        if self._log.exists() and end < self._log.stat().st_size:
            with open(self._log, "r+b") as file:
                file.truncate(end)
                os.fsync(file.fileno())
        if last is not None and last.sealed is not None:
            self._logged = replace(last, sealed=None)

    # Reading, which needs no lock

    def log_from_the_end(self) -> Iterator[tuple[int, Logged]]:
        """Yield where each line of the log ends in the file, and what it says, from the
        last line back. A line that is damaged or not complete is left out."""
        try:
            file = open(self._log, "rb")
        except FileNotFoundError:
            return
        with file:
            end = _end_of_lines(file)
            while end:
                start = _end_of_lines(file, end - 1)
                file.seek(start)
                one = _logged(file.read(end - start))
                if one is not None:
                    yield end, one
                end = start

    def saved_keys(self) -> tuple[str, bytes] | None:
        """Return the id of the master key that encrypts the copy of the keys, and the
        encrypted key of the log, or None if there is no such copy or if the line that
        has the two is damaged."""
        try:
            with open(self._key_copies, "rb") as file:
                first = json.loads(file.readline())
            master_key_id = str(UUID(first["master_key_id"]))
            return master_key_id, bytes.fromhex(first["records_key"])
        except FileNotFoundError, KeyError, ValueError, TypeError, AttributeError:
            return None

    def saved_key_lines(self) -> Iterator[tuple[str, bytes]]:
        """Yield the id of a Version and its encrypted key, from each line of the copy.

        A line that cannot be read is left out. A writer that was killed, or a power
        loss, can have left one, and the cell did not keep what it was for: a
        transaction ends only after its lines are on the disk.
        """
        with open(self._key_copies, "rb") as file:
            for line in file:
                with suppress(ValueError, KeyError, TypeError):
                    one = json.loads(line)
                    yield str(UUID(one["version_id"])), bytes.fromhex(one["wrapped"])

    def logged(self, start: int) -> Iterator[tuple[Logged, bool]]:
        """Yield the transactions that added a record at position start or later, in
        their order, and whether the log knows that each one ended. Before them comes
        the last one that added no such record and ended, if there is one.

        Only the last transaction can be one that the log does not know to have ended.
        It was undone, or the writer was killed right after it.

        Raises RuntimeError if there is no log, or if it does not have every record from
        start on.
        """
        found: list[tuple[int, Logged]] = []
        """The numbers of lines in the file, and what they say without the records."""
        ended: set[int] = set()
        """The numbers of those whose transactions ended."""
        stop = start
        is_damaged = False
        """Whether the last line is."""
        try:
            for number, one in self._log_lines():
                is_damaged = one is None
                if one is None:
                    continue
                stop = one.stop
                is_end = one.sealed is None
                while not is_end and found and found[-1][1].start >= one.start:
                    found.pop()
                if found and found[-1][1].stop == (one.stop if is_end else one.start):
                    # A transaction begins only after the one before it has ended.
                    ended.add(found[-1][0])
                    if found[-1][1].stop <= start:
                        del found[:-1]
                if not is_end:
                    found.append((number, replace(one, sealed=None)))
        except FileNotFoundError:
            raise RuntimeError(f"{self._log} is not there") from None
        end = start
        for _, one in found:
            if one.start > end:
                break
            end = max(end, one.stop)
        if is_damaged or end < stop:
            message = f"{self._log} does not have the records from position {end} on"
            raise RuntimeError(f"{message}: a line is damaged or missing")
        numbers = {number for number, _ in found}
        for number, one in self._log_lines():
            if one is not None and number in numbers:
                yield one, number in ended

    def _log_lines(self) -> Iterator[tuple[int, Logged | None]]:
        """Yield the number of each complete line, and what it says, or None if it is
        damaged."""
        with open(self._log, "rb") as file:
            for number, line in enumerate(file):
                if line.endswith(b"\n"):
                    yield number, _logged(line)

    def objects(self) -> Iterator[tuple[str, list[str]]]:
        """Yield the id of each Document that has an object, and the ids of the Versions
        in it, in the order of their numbers.

        Raises RuntimeError if an inventory is damaged or missing. If a killed writer
        was changing the object, it can have versions with no record: see `unfinished`.
        If its inventory is missing then, it has no versions here, as the writer can
        have been removing it.
        """
        documents = self.unfinished()
        for path in sorted(self._root.glob("*/*/*/")):
            document = path.name
            if document in documents and not (path / _INVENTORY).exists():
                yield document, []
                continue
            # The writer replaces the inventory and then its digest.
            inventory = self._inventory(document, check=document not in documents)
            versions = inventory["versions"]
            yield (
                document,
                [
                    versions[f"v{number + 1}"]["message"]
                    for number in range(len(versions))
                ],
            )

    def open(self, document: str, number: int, key: bytes) -> BinaryIO:
        """Open a content to read its plain bytes, as `open_sealed` does."""
        place = content_place(f"v{number}", _FILE)
        return open_sealed(self._object(document) / place, key)

    def _object(self, document: str) -> Path:
        return self._root / object_directory(document)

    def _inventory(self, document: str, *, check: bool = True) -> dict[str, Any]:
        """Return the inventory of an object, or a new one if there is no object.

        Raises RuntimeError if it is damaged or missing. Without check, its digest can
        be that of another state.
        """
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
        try:
            data = (target / _INVENTORY).read_bytes()
            if check and _sidecar(data) != (target / _SIDECAR).read_bytes():
                raise RuntimeError(f"{target / _INVENTORY} does not have its digest")
            return json.loads(data)
        except FileNotFoundError as error:
            raise RuntimeError(f"{error.filename} is missing") from error
        except ValueError as error:
            raise RuntimeError(f"{target / _INVENTORY} is damaged") from error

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


def _line(value: Any) -> bytes:
    return json.dumps(value).encode() + b"\n"


def _key_line(one: tuple[str, bytes]) -> bytes:
    return _line({"version_id": one[0], "wrapped": one[1].hex()})


def _log_line(one: Logged) -> bytes:
    value: dict[str, Any] = {"start": one.start, "stop": one.stop, "leaf": one.leaf}
    if one.sealed is not None:
        value["sealed"] = b64encode(one.sealed).decode()
    return _line(value | {"check": _checksum(value)})


def _checksum(value: dict[str, Any]) -> str:
    """Return what tells a damaged line of the log from a right one."""
    return hashlib.sha256(_line(value)).hexdigest()[:16]


def _ended(lines: Iterable[Logged]) -> Iterator[bytes]:
    """Yield lines whose records the database has, and one that says so of the last."""
    one = None
    for one in lines:
        yield _log_line(one)
    if one is not None:
        yield _log_line(replace(one, sealed=None))


def _logged(line: bytes) -> Logged | None:
    """Return what a line of the log says, or None if it is damaged."""
    try:
        one = json.loads(line)
        if one.pop("check") != _checksum(one):
            return None
        start, stop, leaf = one["start"], one["stop"], one["leaf"]
        sealed = b64decode(one["sealed"], validate=True) if "sealed" in one else None
    except ValueError, KeyError, TypeError, AttributeError:
        return None
    return Logged(start, stop, leaf, sealed)


def _end_of_lines(file: BinaryIO, end: int | None = None) -> int:
    """Return where the last whole line ends of a file, or of the part before end."""
    if end is None:
        end = file.seek(0, os.SEEK_END)
    while end:
        start = max(0, end - 64 * 1024)
        file.seek(start)
        found = file.read(end - start).rfind(b"\n")
        if found >= 0:
            return start + found + 1
        end = start
    return 0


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
