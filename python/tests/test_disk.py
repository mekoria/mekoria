"""An export is on the disk before it has its name, so a power loss cannot damage it.

No test here cuts the power. They record which files and directories are flushed, and
when.
"""

import errno
import os
import stat
import sys
from collections.abc import Callable, Iterator
from itertools import count
from pathlib import Path

import pytest
from golden_bag import GOLDEN_BAG
from test_export_writer import write_again

from mekoria.export import Export, series_in
from mekoria.export.disk import flush_tree
from mekoria.validate import validate

posix_only = pytest.mark.skipif(
    sys.platform == "win32", reason="Windows flushes no directory"
)


def state(path: Path) -> dict[int, int]:
    """Return when a file or a directory, and each one inside it, last changed."""
    found = {}
    for one in (path, *path.rglob("*")):
        status = one.lstat()
        found[status.st_ino] = status.st_mtime_ns
    return found


@pytest.fixture
def steps(monkeypatch) -> list[tuple[str, dict[int, int]]]:
    """What is flushed and renamed, in order, with its state at that time."""
    done = []
    fsync, rename = os.fsync, os.rename

    def record_fsync(descriptor):
        fsync(descriptor)
        status = os.fstat(descriptor)
        done.append(("flush", {status.st_ino: status.st_mtime_ns}))

    def record_rename(old, new):
        done.append(("rename", state(Path(old))))
        rename(old, new)

    monkeypatch.setattr(os, "fsync", record_fsync)
    monkeypatch.setattr(os, "rename", record_rename)
    return done


@posix_only
def test_an_export_is_flushed_before_it_gets_its_name(steps, tmp_path):
    write_again(Export(GOLDEN_BAG), tmp_path / "bag")

    [place] = [n for n, (name, _) in enumerate(steps) if name == "rename"]
    before = {}
    for _, flushed in steps[:place]:
        before |= flushed
    _, renamed = steps[place]
    assert len(renamed) > 20
    # As they are when the export gets its name: nothing is written after the flush.
    assert renamed.items() <= before.items()
    # The name is in the directory that has the export.
    after = [inode for _, flushed in steps[place + 1 :] for inode in flushed]
    assert after == [tmp_path.stat().st_ino]


@posix_only
@pytest.mark.parametrize("error", [None, OSError(errno.ENOSYS, "not here")])
def test_linux_starts_to_write_every_file_first(error, steps, tmp_path, monkeypatch):
    """Each flush then finds its file written, or almost."""

    def record(descriptor, offset, length, advice):
        assert (offset, length, advice) == (0, 0, "DONTNEED")
        steps.append(("start", {os.fstat(descriptor).st_ino: 0}))
        if error:
            raise error

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(os, "posix_fadvise", record, raising=False)
    monkeypatch.setattr(os, "POSIX_FADV_DONTNEED", "DONTNEED", raising=False)
    path = write_again(Export(GOLDEN_BAG), tmp_path / "bag").path

    files = {one.stat().st_ino for one in path.rglob("*") if one.is_file()}
    names = [name for name, _ in steps]
    assert names[: len(files) + 1] == ["start"] * len(files) + ["flush"]
    started = {inode for name, one in steps if name == "start" for inode in one}
    assert started == files


@pytest.fixture
def mac_drive(monkeypatch) -> Callable[[Callable[[int], None]], None]:
    """Takes what to do instead of F_FULLFSYNC, with a descriptor. Runs on Linux too."""
    fcntl = pytest.importorskip("fcntl")
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(fcntl, "F_FULLFSYNC", 51, raising=False)

    def use(flush_drive):
        def replaced(descriptor, command):
            assert command == 51
            flush_drive(descriptor)

        monkeypatch.setattr(fcntl, "fcntl", replaced)

    return use


def test_the_drive_of_a_mac_is_flushed(mac_drive, steps, tmp_path):
    """Its fsync leaves the data in the cache of the drive."""
    mac_drive(lambda one: steps.append(("drive", {os.fstat(one).st_ino: 0})))
    path = write_again(Export(GOLDEN_BAG), tmp_path / "bag").path

    names = [name for name, _ in steps]
    assert names == ["flush"] * (len(names) - 4) + ["drive", "rename", "flush", "drive"]
    drives = [inode for name, flushed in steps if name == "drive" for inode in flushed]
    assert drives == [path.stat().st_ino, tmp_path.stat().st_ino]


def raise_error(number: int):
    raise OSError(number, os.strerror(number))


def test_a_file_system_of_a_mac_that_cannot_flush_the_drive(mac_drive, tmp_path):
    mac_drive(lambda _: raise_error(errno.ENOTTY))
    assert write_again(Export(GOLDEN_BAG), tmp_path / "bag").path.is_dir()


def test_nothing_is_left_if_the_drive_of_a_mac_fails(mac_drive, tmp_path):
    mac_drive(lambda _: raise_error(errno.EIO))
    with pytest.raises(OSError) as raised:
        write_again(Export(GOLDEN_BAG), tmp_path / "bag")
    assert raised.value.errno == errno.EIO
    assert list(tmp_path.iterdir()) == []


def test_how_a_file_is_opened_to_flush_it(tmp_path, monkeypatch):
    """Windows needs it open for writing, and in binary mode."""
    if not hasattr(os, "O_BINARY"):
        # Another flag in its place, which changes nothing for a file.
        monkeypatch.setattr(os, "O_BINARY", os.O_NONBLOCK, raising=False)
    flags = {}
    open_, fsync = os.open, os.fsync

    def record_open(path, flag, *arguments, **options):
        descriptor = open_(path, flag, *arguments, **options)
        flags[descriptor] = flag
        return descriptor

    def record_fsync(descriptor):
        if is_file(os.fstat(descriptor)):
            flushed.append(flags[descriptor])
        fsync(descriptor)

    flushed = []
    monkeypatch.setattr(os, "open", record_open)
    monkeypatch.setattr(os, "fsync", record_fsync)
    write_again(Export(GOLDEN_BAG), tmp_path / "bag")
    assert set(flushed) == {os.O_RDWR | os.O_BINARY}


def test_the_flush_changes_no_byte(tmp_path):
    """In text mode, Windows removes a last 0x1A."""
    file = tmp_path / "file"
    file.write_bytes(b"a\r\nb\n\x1a")
    flush_tree(tmp_path)
    assert file.read_bytes() == b"a\r\nb\n\x1a"


def fail(monkeypatch, number: int, chosen) -> None:
    """Make the flush of what is chosen fail."""
    fsync = os.fsync

    def broken(descriptor):
        if chosen(os.fstat(descriptor)):
            raise_error(number)
        fsync(descriptor)

    monkeypatch.setattr(os, "fsync", broken)


def is_file(status: os.stat_result) -> bool:
    return stat.S_ISREG(status.st_mode)


def is_directory(status: os.stat_result) -> bool:
    return stat.S_ISDIR(status.st_mode)


@pytest.mark.parametrize(
    ("number", "kind"),
    [
        (errno.EIO, "file"),
        # What is fine for a directory is an error for a file.
        (errno.EINVAL, "file"),
        pytest.param(errno.EIO, "first directory", marks=posix_only),
        pytest.param(errno.EIO, "parent", marks=posix_only),
    ],
)
def test_nothing_is_left_if_the_disk_fails(number, kind, tmp_path, monkeypatch):
    parent = tmp_path.stat().st_ino
    directories = count()
    chosen = {
        "file": is_file,
        # One inside the bag. The flush of the bag itself works.
        "first directory": lambda status: (
            is_directory(status) and next(directories) == 0
        ),
        "parent": lambda status: status.st_ino == parent,
    }
    fail(monkeypatch, number, chosen[kind])
    with pytest.raises(OSError) as raised:
        write_again(Export(GOLDEN_BAG), tmp_path / "bag")
    assert raised.value.errno == number
    assert list(tmp_path.iterdir()) == []


@posix_only
def test_an_export_that_cannot_be_renamed_back(tmp_path, monkeypatch):
    """It is complete, so it is no part of an export at the path."""
    parent = tmp_path.stat().st_ino
    fail(monkeypatch, errno.EIO, lambda status: status.st_ino == parent)
    rename, renames = os.rename, count()

    def once(old, new):
        if next(renames):
            raise_error(errno.EROFS)
        rename(old, new)

    monkeypatch.setattr(os, "rename", once)
    with pytest.raises(OSError) as raised:
        write_again(Export(GOLDEN_BAG), tmp_path / "bag")
    assert raised.value.errno == errno.EROFS
    assert raised.value.__context__.errno == errno.EIO
    assert validate([tmp_path / "bag"]).result == "valid"


@posix_only
@pytest.mark.parametrize(
    "number",
    [
        errno.EACCES,
        errno.EBADF,
        errno.EINVAL,
        errno.ENOTSUP,
        errno.ENOTTY,
        errno.EOPNOTSUPP,
        errno.EPERM,
    ],
)
def test_a_file_system_that_cannot_flush_a_directory(number, tmp_path, monkeypatch):
    fail(monkeypatch, number, is_directory)
    assert write_again(Export(GOLDEN_BAG), tmp_path / "bag").path.is_dir()


@pytest.fixture
def unreadable(tmp_path) -> Iterator[Path]:
    """A directory that this process can write into, and not read."""
    if sys.platform == "win32" or os.geteuid() == 0:
        pytest.skip("this process can read any directory")
    directory = tmp_path / "in"
    directory.mkdir()
    directory.chmod(0o300)
    yield directory
    directory.chmod(0o700)


def test_an_export_into_a_directory_that_cannot_be_read(unreadable):
    assert write_again(Export(GOLDEN_BAG), unreadable / "bag").path.is_dir()


def test_a_directory_whose_files_cannot_be_found(unreadable):
    with pytest.raises(PermissionError):
        flush_tree(unreadable.parent)


def lowest_free_descriptor() -> int:
    descriptor = os.open(os.devnull, os.O_RDONLY)
    os.close(descriptor)
    return descriptor


def test_no_file_stays_open(tmp_path):
    before = lowest_free_descriptor()
    write_again(Export(GOLDEN_BAG), tmp_path / "bag")
    assert lowest_free_descriptor() == before


def test_no_file_stays_open_if_the_disk_fails(tmp_path, monkeypatch):
    fail(monkeypatch, errno.EIO, is_file)
    before = lowest_free_descriptor()
    with pytest.raises(OSError):
        write_again(Export(GOLDEN_BAG), tmp_path / "bag")
    assert lowest_free_descriptor() == before


@posix_only
def test_the_directories_that_are_made_for_a_series(steps, tmp_path):
    with series_in(tmp_path / "a" / "b"):
        pass
    flushed = {inode for _, flushed in steps for inode in flushed}
    assert flushed == {tmp_path.stat().st_ino, (tmp_path / "a").stat().st_ino}

    steps.clear()
    with series_in(tmp_path / "a" / "b"):
        pass
    assert steps == []


@posix_only
@pytest.mark.parametrize(("works", "left"), [(0, []), (1, ["a"])])
def test_a_directory_whose_name_was_not_flushed(
    works, left, steps, tmp_path, monkeypatch
):
    """The next run makes it again, so that its name is flushed then."""
    with monkeypatch.context() as patch:
        flushes = count()
        fail(patch, errno.EIO, lambda _: next(flushes) == works)
        with pytest.raises(OSError) as raised, series_in(tmp_path / "a" / "b"):
            pytest.fail("the directory has no name on the disk")
    assert raised.value.errno == errno.EIO
    assert [str(path.relative_to(tmp_path)) for path in tmp_path.rglob("*")] == left

    with series_in(tmp_path / "a" / "b"):
        pass
    flushed = {inode for _, flushed in steps for inode in flushed}
    assert flushed == {tmp_path.stat().st_ino, (tmp_path / "a").stat().st_ino}


def test_a_series_where_there_is_a_file(tmp_path):
    (tmp_path / "file").touch()
    with pytest.raises(FileExistsError), series_in(tmp_path / "file"):
        pass
