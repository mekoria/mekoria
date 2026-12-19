"""A directory that holds the exports of one series, for one writer at a time."""

import errno
import os
import shutil
import sys
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

from mekoria.export.disk import make_directory
from mekoria.export.series import Series
from mekoria.values import Limits

_LOCK = ".lock"
SPOOL = ".spool-"
_LEFT = (SPOOL, ".mekoria-")
"""How the names start of what a killed writer leaves: the copies of the content
that a connector makes, and the directory that `write_export` works in."""


@contextmanager
def series_in(
    directory: str | os.PathLike, limits: Limits | None = None
) -> Generator[Series | None]:
    """Give the series whose exports are in a directory, to write the next one.

        with series_in("path/to/exports") as series:
            write_export("path/to/exports/next", records, previous=series, ...)

    It is None if there is no export yet. The directory holds the exports of one
    series, each in a directory of its own, and is made if it does not exist.
    limits are those that the exports are read with.

    One writer at a time works on a directory. This holds a lock of the operating
    system on the file `.lock` in it until the `with` statement ends. If the process
    is killed, the system releases the lock, but not before every process that it
    made with fork has ended too. The file itself stays.

    A name that starts with a dot is not that of an export. This deletes the
    directories whose names start with `.spool-` and `.mekoria-`, which a killed
    writer leaves. So do not call `write_export` on the directory in another way
    at the same time.

    Raises BlockingIOError if another writer works on the directory, OSError if the
    file system cannot lock a file, and what `Series` raises.
    """
    directory = Path(directory).absolute()
    make_directory(directory)
    with _locked(directory):
        yield _read(directory, limits)


def _read(directory: Path, limits: Limits | None) -> Series | None:
    paths = [
        entry
        for entry in sorted(directory.iterdir())
        if entry.is_dir() and not entry.name.startswith(".")
    ]
    return Series(paths, limits) if paths else None


def _lock(file: BinaryIO) -> None:
    """Lock an open file for this process, or raise OSError if it is locked."""
    if sys.platform == "win32":
        import msvcrt

        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(file: BinaryIO) -> None:
    # Not left to the closing of the file: a process that the writer started can
    # have a copy of the descriptor, and the lock would last as long as it.
    if sys.platform == "win32":
        import msvcrt

        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(file.fileno(), fcntl.LOCK_UN)


_HELD = {errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES}
"""What a lock that another process holds gives. Windows gives the last one."""


@contextmanager
def _locked(directory: Path) -> Generator[None]:
    """Keep other writers off a directory, and delete what a killed one left."""
    with open(directory / _LOCK, "ab") as file:
        try:
            _lock(file)
        except OSError as error:
            if error.errno not in _HELD:
                # Such as a file system that has no locks.
                raise
            message = f"another run works on {directory}"
            raise BlockingIOError(message) from None
        owner = os.getpid()
        try:
            for prefix in _LEFT:
                for left in directory.glob(f"{prefix}*"):
                    # No writer makes a file or a link with such a name.
                    if left.is_dir() and not left.is_symlink():
                        shutil.rmtree(left)
            yield
        finally:
            # A process that the writer made with fork, and that leaves through
            # here, shares the open file: its unlock would free the lock.
            if os.getpid() == owner:
                _unlock(file)
