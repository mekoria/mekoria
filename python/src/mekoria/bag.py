"""The files of an export, for the reader, the writer and the validator.

A Bag finds its files by listing directories and never follows a symbolic link.
Other modules ask it for a file by the name it found. A path in a manifest, an
inventory or a record is only ever compared with these names, so it cannot lead
outside the bag.
"""

import hashlib
import os
import re
import sys
import unicodedata
from typing import Any, NamedTuple

from mekoria.errors import LimitReached
from mekoria.values import Limits

MANIFEST = "data/manifest.json"
TREE = "data/tree.jsonl"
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
INVENTORY = "inventory.json"
OCFL_VERSION = re.compile("v[1-9][0-9]*")
"""The name of an OCFL version. It has no leading zeros (section 7.2)."""
# The names that section 7.3 forbids for a content file.
_BAD_FILE_NAME = re.compile(
    r'[\x00-\x1f\x7f\x85\u2028\u2029"*/:<>?\\|%]'
    r"|[ .\xa0\u1680\u2000-\u200a\u202f\u205f\u3000]\Z"
    r"|\A(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[1-9¹²³]) *(?:\.|\Z)",
    re.IGNORECASE | re.ASCII,
)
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


def is_content_file(name: str) -> bool:
    """Tell whether a content file can have this name (section 7.3)."""
    return (
        0 < len(name.encode("utf-8", "surrogatepass")) <= 255
        and _BAD_FILE_NAME.search(name) is None
    )


def content_file(filename: str | None) -> str:
    """Return the name of the file that the writer gives the content of a Version.

    It is the Version's `filename`, if section 7.3 allows it and it is in the
    normalization form C, and otherwise `content`.
    """
    if (
        filename is not None
        and is_content_file(filename)
        and unicodedata.is_normalized("NFC", filename)
    ):
        return filename
    return "content"


def content_place(version: str, file: str) -> str:
    """Return where an object has the file of one of its OCFL versions."""
    return f"{version}/content/{file}"


class Stored(NamedTuple):
    """Where an inventory says that an object has the content of a Version."""

    version: str
    """The OCFL version, such as v1."""
    file: str | None
    """The name of the file. None if the OCFL version does not have one file."""


def stored_contents(inventory: Any) -> dict[str, Stored]:
    """Return where an OCFL object has the content of each Version, by the id of
    the Version, which is the `message` of the OCFL version (section 7.2).

    inventory is the JSON value of its `inventory.json`. This leaves out a version
    that has no message or no state, or whose name is not one that section 7.2 gives.
    """
    found: dict[str, Stored] = {}
    versions = inventory.get("versions") if isinstance(inventory, dict) else None
    for name, block in versions.items() if isinstance(versions, dict) else ():
        if not OCFL_VERSION.fullmatch(name) or not isinstance(block, dict):
            continue
        message, state = block.get("message"), block.get("state")
        if not isinstance(message, str) or not isinstance(state, dict):
            continue
        files = [
            file
            for names in state.values()
            for file in (names if isinstance(names, list) else [None])
        ]
        one = files[0] if len(files) == 1 and isinstance(files[0], str) else None
        # Two OCFL versions with one message are an error. The first one counts.
        found.setdefault(message, Stored(name, one))
    return found


def stored_name(document: str, stored: Stored | None) -> str | None:
    """Return the name in the bag of a content file of a Document's object, or None
    if the object has no file for the Version."""
    if stored is None or stored.file is None:
        return None
    place = content_place(stored.version, stored.file)
    return f"{OCFL}{object_directory(document)}/{place}"


def inventory_name(document: str) -> str:
    """Return the name in the bag of the inventory of a Document's object."""
    return f"{OCFL}{object_directory(document)}/{INVENTORY}"
