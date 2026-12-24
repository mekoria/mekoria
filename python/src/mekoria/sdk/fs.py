"""An example connector: the files under one folder.

    from mekoria.sdk.fs import FsConnector

    connector = FsConnector("path/to/folder", account="sales-share")
    result = connector.run("path/to/exports")

Each regular file is a Document, whose `native_id` is the path of the file under
the folder, with `/` between the names and none at the start. Each state of a
file that a run sees is a Version, whose `native_id` is the modification time in
nanoseconds, a colon and the size in bytes. Its `location` is `/` and the path
of the file's folder. So a file that changes without a new time or size gets no
new Version, and one whose time alone changes gets one.

Every name is encoded with `mekoria.values.encode_text`, as section 2 of the spec
asks: `%` is written as `%25`, and each byte that is not UTF-8 and each character
that I-JSON forbids as `%` and two uppercase hexadecimal digits for each of its
bytes. Decode a name by replacing each `%XX` with its byte.

The connector does not follow symbolic links or the junctions of Windows, and
it leaves out what is not a regular file. A folder that it cannot list, and a
file whose size and time it cannot get, are left out of the run and listed in
the connector's `unreadable`. A file that it cannot open, or that changes after
it was listed, is left out and listed in the `skipped` of the run's result. The
next run tries all of them again.

It writes nothing when a file is deleted or renamed: a renamed file is a new
Document. A file system keeps no history, so a state that no run saw is not
recorded.

The connector does not read who can open a file. Say it with a function that gives
the access list of each folder, or the store of `mekoria-core` shows the files to
nobody:

    sales = (AccessEntry(principal_kind="group", principal="sales"),)
    hr = (AccessEntry(principal_kind="group", principal="hr"),)
    lists = {"/": sales, "/hr": hr}
    connector = FsConnector(
        "path/to/folder", account="sales-share", access=lists.get
    )

The function gets the path of a folder under the one that is read, as a person writes
it: it begins with `/`, its names are not encoded, and it is in Unicode Normalization
Form C. Two folders whose paths are equal in this form get the same list. The function
returns the list for the files in that folder, and not for those in a folder below,
which it gets with their own path. If it returns None, as `lists.get` does for a
folder that is not in `lists`, nobody sees the files. The connector does not ask it
about a folder with a name that is not Unicode, and nobody sees those files either.

A list counts for all Versions of a file: also for those from before the list changed,
and for those of an earlier file with the same path. So if you give a folder to more
people, they also see what its files had before.

Once a run has ended without an error, nobody sees a file that it did not find under
its path. If the file was moved, it is a new Document there, with the list of that
folder. If its folder could not be listed, or was empty because its disk was not
mounted, a later run that finds the file shows it again.
"""

import os
import sys
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from contextlib import suppress
from functools import cache, partial
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import unquote_to_bytes

from mekoria import __version__
from mekoria.models import AccessEntry
from mekoria.sdk.connector import Connector, FoundVersion
from mekoria.values import encode_text, timestamp

_MOUNT_POINT = 0xA0000003
"""stat.IO_REPARSE_TAG_MOUNT_POINT, which only Windows has."""


def _is_link(entry: os.DirEntry) -> bool:
    """Tell whether an entry is a symbolic link or a junction of Windows."""
    if entry.is_symlink():
        return True
    if os.name != "nt":
        return False
    if sys.version_info >= (3, 12):
        return entry.is_junction()
    tag = getattr(entry.stat(follow_symlinks=False), "st_reparse_tag", 0)
    return tag == _MOUNT_POINT


def _is_inside(path: Path, directory: Path) -> bool:
    """Tell whether a path is a directory or is in it. The path need not
    exist. If the directory does not, the answer is no."""
    try:
        wanted = os.stat(directory)
    except OSError:
        return False
    resolved = path.resolve()
    for above in (resolved, *resolved.parents):
        try:
            # Not by the names: a file system can take two spellings of one.
            if os.path.samestat(os.stat(above), wanted):
                return True
        except OSError:
            pass
    return False


def _identity(directory: Path) -> tuple[int, int]:
    """Return what a directory has by each of its paths, also by another mount."""
    status = os.stat(directory)
    return status.st_dev, status.st_ino


def encode_name(name: str) -> str:
    """Return a name of the file system as the records have it."""
    return encode_text(os.fsencode(name))


def _version(status: os.stat_result) -> str:
    return f"{status.st_mtime_ns}:{status.st_size}"


def _open(path: Path, version: str) -> BinaryIO:
    """Open a file, if it is still as it was when it was listed."""
    file = open(path, "rb")
    if _version(os.fstat(file.fileno())) != version:
        file.close()
        raise OSError("the file changed after it was listed")
    return file


class FsConnector(Connector):
    """Reads the files under a folder. The module says what it records.

    A subclass that gives lists in its own `sync` must define `lists_of` too. The one
    of this class goes by the argument access only, and what it returns counts."""

    kind = "fs"
    name = "mekoria-fs"
    version = __version__

    def __init__(
        self,
        root: str | os.PathLike,
        account: str,
        *,
        access: Callable[[str], tuple[AccessEntry, ...] | None] | None = None,
    ) -> None:
        """root is the folder. account names it in the records, and the
        identifiers are made from it: keep it when the folder moves. access returns
        the access list for the files in a folder, as the module says. Each run asks
        it again, so a list that changes counts from the end of the next run that does
        not fail. Without it, no file has a list.

        Each new Version also keeps the list of its folder in its record, which is
        never changed."""
        super().__init__(account)
        self.root = Path(root)
        self._access = access
        self._lists: dict[str, tuple[AccessEntry, ...] | None] = {}
        """The access list of each file that the last `sync` found, by the `native_id`
        of its Document."""
        self.unreadable: list[tuple[Path, str]] = []
        """The folders that the last `sync` could not list and the files whose
        size and time it could not get, each with the reason."""
        self._written: set[Path] = set()
        """The directories that this program writes to, which `sync` must not meet."""

    def check_directory(self, directory: Path) -> None:
        """Raise ValueError if the directory is in the folder, or the folder in it,
        and FileNotFoundError if the folder does not exist.

        Each run would read the files of a directory in the folder as new ones. And a
        directory that a program writes to has only what that program wrote.

        If the folder has the directory by another mount, its path does not show this.
        So `sync` raises ValueError if it comes to a directory that was given here. By
        then `run` has made the directory of the exports in the folder, with `.lock` in
        it. Remove it before you run again with another one, or the run takes `.lock`
        for a file of the source.
        """
        # A folder that does not exist would be made with the directory, if the
        # directory is in it.
        os.stat(self.root)
        if _is_inside(directory, self.root):
            raise ValueError(f"{directory} is in the folder {self.root} that is read")
        if _is_inside(self.root, directory):
            raise ValueError(f"the folder {self.root} is in the directory {directory}")
        self._written.add(directory)

    def sync(self, cursor: Any) -> tuple[list[FoundVersion], dict[str, str]]:
        """Return the files that changed since the cursor, and a new cursor.

        The cursor has the Version `native_id` of each file, by the Document
        `native_id`. Raises ValueError if a directory that `check_directory` was given
        is in the folder.
        """
        seen = cursor if isinstance(cursor, dict) else {}
        self.unreadable = []
        list_of = cache(self._list_of)
        found, state, lists = [], {}, {}
        for names, path in sorted(self._files()):
            try:
                status = path.stat(follow_symlinks=False)
            except OSError as error:
                self.unreadable.append((path, str(error)))
                continue
            document = "/".join(names)
            version = _version(status)
            state[document] = version
            location = "/" + "/".join(names[:-1])
            lists[document] = list_of(location)
            if seen.get(document) != version:
                found.append(
                    FoundVersion(
                        document=document,
                        version=version,
                        location=location,
                        filename=names[-1],
                        occurred_at=timestamp(status.st_mtime_ns),
                        content=partial(_open, path, version),
                        access=lists[document],
                    )
                )
        self._lists = lists
        return found, state

    def lists_of(
        self, documents: Iterable[str]
    ) -> dict[str, tuple[AccessEntry, ...] | None]:
        """Return the access list of the folder of each file that the last `sync` found
        there, and None for each other Document.

        A file that was moved or deleted could not be opened under its old path. So a
        list that its old folder gets later must not show it. The lists are those that
        `sync` got, because it also saw which files there were.
        """
        return {document: self._lists.get(document) for document in documents}

    def _list_of(self, location: str) -> tuple[AccessEntry, ...] | None:
        """Return the access list for the files in a folder, by its `location`."""
        if self._access is None:
            return None
        try:
            path = unquote_to_bytes(location).decode("utf-8")
        except UnicodeDecodeError:
            return None
        path = unicodedata.normalize("NFC", path)
        access = self._access(path)
        if access is None:
            return None
        place = f"access for the folder {path!r}"
        if not isinstance(access, tuple | list) or not all(
            isinstance(one, AccessEntry) for one in access
        ):
            raise TypeError(f"{place} is not None or a tuple of AccessEntry objects")
        if any(one.person_id is not None for one in access):
            message = "has a person_id, which a connector cannot give"
            raise ValueError(f"{place} {message}")
        return tuple(access)

    def _files(self) -> Iterator[tuple[tuple[str, ...], Path]]:
        """Yield the encoded names under the root and the path of each file."""
        waiting: list[tuple[tuple[str, ...], Path]] = [((), self.root)]
        written = {}
        for path in self._written:
            with suppress(OSError):
                written[_identity(path)] = path
        while waiting:
            names, directory = waiting.pop()
            try:
                if written and (path := written.get(_identity(directory))):
                    message = f"{path}, which this program writes to"
                    raise ValueError(f"{directory} is the directory {message}")
                with os.scandir(directory) as listing:
                    entries = list(listing)
            except OSError as error:
                # Not the root: a folder that is gone is not an empty one.
                if directory == self.root:
                    raise
                self.unreadable.append((directory, str(error)))
                continue
            for entry in entries:
                below = (*names, encode_name(entry.name))
                try:
                    if _is_link(entry):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        waiting.append((below, Path(entry.path)))
                    elif entry.is_file(follow_symlinks=False):
                        yield below, Path(entry.path)
                except OSError as error:
                    self.unreadable.append((Path(entry.path), str(error)))
