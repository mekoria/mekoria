"""Puts files on the disk, so that a power loss cannot damage them.

The operating system keeps what a program writes in memory for a while. The name of a
directory can then be on the disk before the files in it are.
"""

import errno
import os
import sys
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path

_NOT_FOR_DIRECTORIES = {
    errno.EACCES,
    errno.EBADF,
    errno.EINVAL,
    errno.ENOTSUP,
    errno.ENOTTY,
    errno.EOPNOTSUPP,
    errno.EPERM,
}
"""What the flush of a directory gives if the file system cannot do it, or if this
process can write into the directory and not read it."""


def flush_tree(root: Path) -> None:
    """Put a directory on the disk, with every file and directory in it."""
    for _, files in _walk(root):
        for file in files:
            _start_writing(file)
    for directory, files in _walk(root):
        for file in files:
            _flush_file(file)
        if directory != str(root):
            flush_directory(directory, drive=False)
    # Once for all of them.
    flush_directory(root)


def _walk(root: Path) -> Iterator[tuple[str, list[str]]]:
    """Yield each directory and the paths of its files, and root last."""

    def stop(error: OSError) -> None:
        raise error

    for directory, _, names in os.walk(root, topdown=False, onerror=stop):
        yield directory, [os.path.join(directory, name) for name in names]


def _start_writing(path: str) -> None:
    """Ask Linux to write a file to the disk now, and do not wait for it.

    Linux can then write many files at the same time, and each flush waits for less.
    With 12,000 small files on ext4 and XFS, all the flushes took 0.5 to 1.5 seconds,
    and 2.4 to 8 without this.
    """
    if sys.platform != "linux":
        return
    descriptor = os.open(path, os.O_RDONLY)
    try:
        # If this is not possible, the flush only takes longer.
        with suppress(OSError):
            os.posix_fadvise(descriptor, 0, 0, os.POSIX_FADV_DONTNEED)
    finally:
        os.close(descriptor)


def _flush_file(path: str) -> None:
    # Windows flushes only a file that is open for writing, and in text mode it would
    # remove a last byte 0x1A. Linux does not tell an SMB server to flush a file that
    # is open for reading only.
    _flush(path, os.O_RDWR | getattr(os, "O_BINARY", 0))


def flush_directory(path: str | os.PathLike, *, drive: bool = True) -> None:
    """Put the names in a directory on the disk, as far as the file system can.

    The fsync of macOS leaves them in the cache of the drive, with all that was flushed
    before. drive empties that cache too.
    """
    if sys.platform == "win32":
        return  # It has no such call.
    try:
        _flush(path, os.O_RDONLY, drive=drive)
    except OSError as error:
        if error.errno not in _NOT_FOR_DIRECTORIES:
            raise


def _flush(path: str | os.PathLike, flags: int, *, drive: bool = False) -> None:
    descriptor = os.open(path, flags)
    try:
        os.fsync(descriptor)
        if drive and sys.platform == "darwin":
            import fcntl

            fcntl.fcntl(descriptor, fcntl.F_FULLFSYNC)
    finally:
        os.close(descriptor)


def make_directory(path: Path) -> None:
    """Make a directory and those above it, and put their names on the disk.

    This flushes the names of those that did not exist. If another process made one
    just before, that process flushes its name.
    """
    missing = []
    for directory in (path, *path.parents):
        if directory.exists():
            break
        missing.append(directory)
    for directory in reversed(missing):
        directory.mkdir(exist_ok=True)
        try:
            flush_directory(directory.parent)
        except BaseException:
            # The next call then makes it again, and flushes its name.
            with suppress(OSError):
                directory.rmdir()
            raise
    # This raises an error if there is a file at path.
    path.mkdir(exist_ok=True)
