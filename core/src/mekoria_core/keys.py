"""The master keys of a cell, which encrypt the keys of its content.

The encrypted keys are in the database, and the master key is not. Whoever has a copy
of the database alone can therefore read no content. When the store destroys a key, it
encrypts all the others with a new master key and destroys the old one. Then the key is
gone from every older copy of the database too.
"""

import hashlib
import os
import secrets
from collections.abc import Iterable
from pathlib import Path
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from mekoria.export.disk import flush_directory, make_directory
from mekoria_core.sealing import Damaged

_SIZE = 32
_NONCE = 12


class _Cipher:
    """Encrypts short texts with one key.

    An encrypted text is a random nonce of 12 bytes, and then the text, encrypted with
    AES-256-GCM, with its tag of 16 bytes. The tag also covers an id, so a text that
    belongs to one id is not taken for that of another.
    """

    def __init__(self, key: bytes) -> None:
        self._cipher = AESGCM(key)

    def seal(self, id: str, text: bytes) -> bytes:
        nonce = secrets.token_bytes(_NONCE)
        return nonce + self._cipher.encrypt(nonce, text, UUID(id).bytes)

    def unseal(self, id: str, sealed: bytes) -> bytes | None:
        """Return the text, or None if it was not encrypted with this key for this id,
        or was changed since."""
        nonce, rest = sealed[:_NONCE], sealed[_NONCE:]
        try:
            return self._cipher.decrypt(nonce, rest, UUID(id).bytes)
        # ValueError: there are not even enough bytes for the nonce.
        except InvalidTag, ValueError:
            return None


class MasterKey:
    """A master key that was read, to encrypt keys and to decrypt them.

    The key of a content belongs to the id of its Version, and the key of the log to the
    id of the directory that it is in.
    """

    def __init__(self, key: bytes) -> None:
        self._cipher = _Cipher(key)

    def wrap(self, id: str, key: bytes) -> bytes:
        return self._cipher.seal(id, key)

    def unwrap(self, version_id: str, wrapped: bytes) -> bytes:
        return self._unwrap(version_id, wrapped, f"Version {version_id}")

    def is_right(self, version_id: str, wrapped: bytes) -> bool:
        """Tell whether this master key encrypted the key, and nobody changed it."""
        return self._cipher.unseal(version_id, wrapped) is not None

    def unwrap_records_key(self, directory_id: str, wrapped: bytes) -> bytes:
        return self._unwrap(directory_id, wrapped, "the log of the records")

    def _unwrap(self, id: str, wrapped: bytes, owner: str) -> bytes:
        key = self._cipher.unseal(id, wrapped)
        if key is None:
            message = f"the key of {owner} is damaged, or the master key is another"
            raise Damaged(message)
        return key


class RecordsKey:
    """The key of the log in one directory of content. It never changes, so whoever has
    an older master key and an older copy of the directory can read a newer log."""

    def __init__(self, directory_id: str, key: bytes) -> None:
        self._directory_id = directory_id
        self._cipher = _Cipher(key)

    def seal(self, bodies: Iterable[str]) -> bytes:
        """Encrypt records, which are given as JSON."""
        text = "\n".join(bodies)
        return self._cipher.seal(self._directory_id, text.encode("utf-8"))

    def unseal(self, sealed: bytes) -> list[bytes] | None:
        """Return the records, or None if they are damaged or were encrypted with
        another key."""
        text = self._cipher.unseal(self._directory_id, sealed)
        return None if text is None else text.split(b"\n")


def _id(key: bytes) -> str:
    digest = hashlib.sha256(b"mekoria master key\n" + key).digest()
    return str(UUID(bytes=digest[:16], version=8))


class KeyDirectory:
    """The master keys of a cell, each in a file that only its owner can read.

    The file `<id>.key` has the 32 bytes of the key. The id is a hash of them, so a file
    with another key is noticed. A key is random, so nobody can find it from its id.
    """

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def _file(self, id: str) -> Path:
        return self.directory / f"{UUID(id)}.key"

    def create(self) -> str:
        """Make a new master key, and return its id."""
        make_directory(self.directory)
        key = secrets.token_bytes(_SIZE)
        id = _id(key)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        with open(os.open(self._file(id), flags, 0o600), "wb") as file:
            file.write(key)
            file.flush()
            os.fsync(file.fileno())
        flush_directory(self.directory)
        return id

    def open(self, id: str) -> MasterKey:
        """Raises RuntimeError if the key is not there, or if the file has another."""
        path = self._file(id)
        try:
            key = path.read_bytes()
        except FileNotFoundError:
            raise RuntimeError(f"the master key {path} is not there") from None
        if _id(key) != str(UUID(id)):
            raise RuntimeError(f"{path} does not have the master key with this id")
        return MasterKey(key)

    def destroy(self, id: str) -> None:
        self._destroy(self._file(id))
        flush_directory(self.directory)

    def destroy_others(self, id: str) -> None:
        """Destroy every master key but one.

        This includes a key that no row names, of a destruction that failed or was
        killed: what the database wrote before that can have keys that it encrypts.
        """
        kept = self._file(id)
        for path in list(self.directory.glob("*.key")):
            if path != kept:
                self._destroy(path)
        flush_directory(self.directory)

    def _destroy(self, path: Path) -> None:
        """Overwrite and remove a master key.

        Many disks and file systems write the new bytes to another place, so the old
        ones can stay on the disk for a while. Keep the directory on an encrypted disk.
        """
        with open(path, "r+b") as file:
            file.write(bytes(_SIZE))
            file.flush()
            os.fsync(file.fileno())
        path.unlink()
