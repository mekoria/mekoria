"""The master keys of a cell, which encrypt the keys of its content.

The encrypted keys are in the database, and the master key is not. Whoever has a copy
of the database alone can therefore read no content. When the store destroys a key, it
encrypts all the others with a new master key and destroys the old one. Then the key is
gone from every older copy of the database too.
"""

import hashlib
import os
import secrets
from pathlib import Path
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from mekoria.export.disk import flush_directory, make_directory
from mekoria_core.sealing import Damaged

_SIZE = 32
_NONCE = 12


class MasterKey:
    """A master key that was read, to encrypt keys and to decrypt them.

    An encrypted key is a random nonce of 12 bytes, and then the key, encrypted with
    AES-256-GCM, with its tag of 16 bytes. The tag also covers the id of the Version,
    so the key of one Version is not taken for that of another.
    """

    def __init__(self, key: bytes) -> None:
        self._cipher = AESGCM(key)

    def wrap(self, version_id: str, key: bytes) -> bytes:
        nonce = secrets.token_bytes(_NONCE)
        return nonce + self._cipher.encrypt(nonce, key, UUID(version_id).bytes)

    def unwrap(self, version_id: str, wrapped: bytes) -> bytes:
        nonce, sealed = wrapped[:_NONCE], wrapped[_NONCE:]
        try:
            return self._cipher.decrypt(nonce, sealed, UUID(version_id).bytes)
        # ValueError: there are not even enough bytes for the nonce.
        except InvalidTag, ValueError:
            message = f"the key of Version {version_id} is damaged"
            raise Damaged(f"{message}, or the master key is another") from None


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
