"""The files of an export, for the reader and the validator.

A Bag finds its files by listing directories and never follows a symbolic link.
Other modules ask it for a file by the name it found. A path in a manifest, an
inventory or a record is only ever compared with these names, so it cannot lead
outside the bag.
"""

import hashlib
import os
import sys

from mekoria.errors import LimitReached
from mekoria.values import Limits

MANIFEST = "data/manifest.json"
CHAIN = "data/chain.jsonl"
OCFL = "data/ocfl/"
LAYOUT = "0007-n-tuple-omit-prefix-storage-layout"
"""The OCFL extension that gives each object its directory (section 7.1)."""
LAYOUT_FILE = "ocfl_layout.json"
LAYOUT_CONFIG_FILE = f"extensions/{LAYOUT}/config.json"
LAYOUT_CONFIG = {
    "extensionName": LAYOUT,
    "delimiter": ":",
    "tupleSize": 4,
    "numberOfTuples": 2,
    "zeroPadding": "left",
    "reverseObjectRoot": False,
}
_CHUNK = 1024 * 1024
_MOUNT_POINT = 0xA0000003
"""stat.IO_REPARSE_TAG_MOUNT_POINT, which only Windows has."""


def _is_junction(entry: os.DirEntry) -> bool:
    """Tell whether an entry is a junction, which is a directory link of Windows.

    is_dir() is true for one. Python 3.11 has no DirEntry.is_junction, and only
    Windows has st_reparse_tag.
    """
    if sys.version_info >= (3, 12):
        return entry.is_junction()
    tag = getattr(entry.stat(follow_symlinks=False), "st_reparse_tag", 0)
    return tag == _MOUNT_POINT


class Bag:
    """The files of one directory, by their path in it with `/` between names."""

    def __init__(self, path: str | os.PathLike, limits: Limits) -> None:
        self.path = os.fspath(path)
        self.limits = limits
        self.files: dict[str, str] = {}
        self.directories: set[str] = set()
        self.others: list[str] = []
        """What is neither a regular file nor a directory."""
        self._digests: dict[tuple[str, str], str] = {}
        waiting = [("", self.path)]
        while waiting:
            prefix, directory = waiting.pop()
            with os.scandir(directory) as entries:
                for entry in entries:
                    name = prefix + entry.name
                    if _is_junction(entry):
                        self.others.append(name)
                    elif entry.is_dir(follow_symlinks=False):
                        self.directories.add(name)
                        waiting.append((f"{name}/", entry.path))
                    elif entry.is_file(follow_symlinks=False):
                        self.files[name] = entry.path
                    else:
                        self.others.append(name)

    def read(self, name: str) -> bytes:
        """Return the bytes of a file, or raise LimitReached."""
        limit = self.limits.json_bytes
        with open(self.files[name], "rb") as file:
            data = file.read(limit + 1)
        if len(data) > limit:
            raise LimitReached(f"{name} is over {limit} bytes")
        return data

    def digest(self, name: str, algorithm: str = "sha512") -> str:
        """Return the checksum of a file, in lowercase hexadecimal."""
        key = (name, algorithm)
        if key not in self._digests:
            # An inventory can give MD5 and SHA-1 checksums beside the digests.
            found = hashlib.new(algorithm, usedforsecurity=False)
            with open(self.files[name], "rb") as file:
                while chunk := file.read(_CHUNK):
                    found.update(chunk)
            self._digests[key] = found.hexdigest()
        return self._digests[key]

    def size(self, name: str) -> int:
        return os.stat(self.files[name]).st_size


def object_directory(document: str) -> str:
    """Return where the layout of section 7.1 puts a Document's object."""
    return f"{document[:4]}/{document[4:8]}/{document}"


def content_place(version: str, path: str) -> str:
    """Return where an object has a file of one of its OCFL versions."""
    return f"{version}/content/{path}"


def content_name(document: str, version: str, path: str) -> str:
    """Return the name in the bag of the content of a Document's OCFL version."""
    return f"{OCFL}{object_directory(document)}/{content_place(version, path)}"
