"""The form of a stored content: encrypted, with a key that no other content has.

A stored file starts with the 16 bytes `mekoria-sealed-1`. Then come the bytes of the
content in chunks of 64 KiB, each encrypted with AES-256-GCM and followed by its tag
of 16 bytes. The last chunk can be shorter. An empty content has one empty chunk.

The nonce of a chunk has 12 bytes: the number of the chunk, from 0, in 11 bytes with
the highest first, and then 1 for the last chunk or 0 for another one. So a chunk that
is changed, moved, left out or added is noticed, and so is a file that ends early. A
key is used for one file only, so no nonce is used twice with the same key.
"""

import hashlib
import io
import os
import secrets
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_START = b"mekoria-sealed-1"
_CHUNK = 64 * 1024
_TAG = 16


class Damaged(RuntimeError):
    """A stored file is not as it was written, or the key is not its own."""


def new_key() -> bytes:
    """Return a new random key, for one content."""
    return secrets.token_bytes(32)


def _nonce(number: int, *, is_last: bool) -> bytes:
    return number.to_bytes(11, "big") + bytes([is_last])


class Sealer:
    """Encrypts what is written to it, and writes that to a file."""

    def __init__(self, file: BinaryIO, key: bytes) -> None:
        self._file = file
        self._cipher = AESGCM(key)
        self._number = 0
        self._waiting = bytearray()
        self._digest = hashlib.sha512()
        self._put(_START)

    def write(self, data: bytes) -> None:
        self._waiting += data
        # A full chunk can be the last one, so it waits until there is more.
        while len(self._waiting) > _CHUNK:
            self._seal(bytes(self._waiting[:_CHUNK]), is_last=False)
            del self._waiting[:_CHUNK]

    def finish(self) -> str:
        """Write the last chunk, and return the SHA-512 digest of all that was
        written to the file, in hexadecimal."""
        self._seal(bytes(self._waiting), is_last=True)
        return self._digest.hexdigest()

    def _seal(self, chunk: bytes, *, is_last: bool) -> None:
        nonce = _nonce(self._number, is_last=is_last)
        self._put(self._cipher.encrypt(nonce, chunk, None))
        self._number += 1

    def _put(self, data: bytes) -> None:
        self._file.write(data)
        self._digest.update(data)


class _Opened(io.RawIOBase):
    """The plain bytes of a stored file, which is decrypted while it is read."""

    def __init__(self, file: BinaryIO, key: bytes) -> None:
        self._file = file
        self._cipher = AESGCM(key)
        self._number = 0
        self._left = memoryview(b"")
        """What is decrypted and not read yet."""
        if file.read(len(_START)) != _START:
            raise Damaged(f"{file.name} is not a stored content")
        self._next = self._read()
        self._is_done = False

    def _read(self) -> bytes:
        return self._file.read(_CHUNK + _TAG)

    def readable(self) -> bool:
        return True

    def close(self) -> None:
        self._file.close()
        super().close()

    def readinto(self, buffer, /) -> int:
        if not self._left and not self._is_done:
            self._left = memoryview(self._unseal())
        size = min(len(buffer), len(self._left))
        buffer[:size] = self._left[:size]
        self._left = self._left[size:]
        return size

    def _unseal(self) -> bytes:
        chunk, self._next = self._next, self._read()
        # The tag of the last chunk covers that it is the last one.
        is_last = not self._next
        nonce = _nonce(self._number, is_last=is_last)
        try:
            plain = self._cipher.decrypt(nonce, chunk, None)
        except InvalidTag:
            # Nobody can read on and take what comes next for the rest.
            self._file.close()
            message = f"{self._file.name} is damaged, or the key is another"
            raise Damaged(message) from None
        self._number += 1
        self._is_done = is_last
        return plain


def open_sealed(path: str | os.PathLike, key: bytes) -> BinaryIO:
    """Open a stored file to read its plain bytes.

    Opening and reading raise `Damaged` if the file is not as it was written. Bytes
    that were read before that are right, but they are not all of the content.
    """
    file = open(path, "rb")
    try:
        return io.BufferedReader(_Opened(file, key), _CHUNK)
    except BaseException:
        file.close()
        raise
