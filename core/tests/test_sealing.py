"""The form of a stored content, and the keys of the content."""

import hashlib
import io
import random

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from mekoria import ids
from mekoria_core.keys import KeyDirectory, MasterKey
from mekoria_core.sealing import Damaged, Sealer, new_key, open_sealed

CHUNK = 64 * 1024
SIZES = [0, 1, CHUNK - 1, CHUNK, CHUNK + 1, 3 * CHUNK, 3 * CHUNK + 5]
KEY = bytes(range(32))


def content(size: int) -> bytes:
    return random.Random(size).randbytes(size)


def seal(data: bytes, parts: int = 1) -> tuple[bytes, str]:
    file = io.BytesIO()
    sealer = Sealer(file, KEY)
    for number in range(parts):
        sealer.write(
            data[len(data) * number // parts : len(data) * (number + 1) // parts]
        )
    digest = sealer.finish()
    return file.getvalue(), digest


def unsealed(path, data: bytes, key: bytes = KEY) -> bytes:
    path.write_bytes(data)
    with open_sealed(path, key) as file:
        return file.read()


@pytest.mark.parametrize("size", SIZES)
def test_a_content_comes_back(size, tmp_path):
    data = content(size)
    stored, digest = seal(data)

    assert digest == hashlib.sha512(stored).hexdigest()
    assert seal(data, parts=7) == (stored, digest)
    assert unsealed(tmp_path / "a", stored) == data
    with open_sealed(tmp_path / "a", KEY) as file:
        assert b"".join(iter(lambda: file.read(1000), b"")) == data


@pytest.mark.parametrize("size", SIZES)
def test_the_form_is_the_one_that_is_described(size):
    """Read with the cipher alone, as the text of the module says."""
    stored, _ = seal(content(size))
    start, rest = stored[:16], stored[16:]
    chunks = [rest[at : at + CHUNK + 16] for at in range(0, len(rest), CHUNK + 16)]
    plain = b""
    for number, chunk in enumerate(chunks):
        is_last = number == len(chunks) - 1
        nonce = number.to_bytes(11, "big") + (b"\x01" if is_last else b"\x00")
        plain += AESGCM(KEY).decrypt(nonce, chunk, None)

    assert start == b"mekoria-sealed-1"
    assert plain == content(size)
    assert len(chunks) == max(1, (size + CHUNK - 1) // CHUNK)


def test_every_change_is_noticed(tmp_path):
    size = CHUNK + 16
    stored, _ = seal(content(3 * CHUNK))
    start, one, two, three = (
        stored[:16],
        *(stored[16 + size * number :][:size] for number in range(3)),
    )
    flipped = bytearray(stored)
    flipped[16 + size + 100] ^= 1
    whole = [start, one, two, three]

    assert b"".join(whole) == stored
    for changed in (
        bytes(flipped),
        b"",
        start[:-1],
        start,
        b"mekoria-sealed-2" + stored[16:],
        start + one,
        start + one + two,
        start + one + three,
        start + two + one + three,
        stored + three,
        stored[:-1],
        stored + b"\x00",
    ):
        with pytest.raises(Damaged):
            unsealed(tmp_path / "a", changed)
    with pytest.raises(Damaged, match="or the key is another"):
        unsealed(tmp_path / "a", stored, new_key())


def test_an_empty_content_that_is_cut(tmp_path):
    stored, _ = seal(b"")
    assert len(stored) == 32
    with pytest.raises(Damaged):
        unsealed(tmp_path / "a", stored[:16])


def test_a_wrapped_key_belongs_to_its_version():
    one, two = ids.uuid7(), ids.uuid7()
    master, key = MasterKey(new_key()), new_key()
    wrapped = master.wrap(one, key)

    assert master.unwrap(one, wrapped) == key
    assert len(wrapped) == 60
    assert wrapped != master.wrap(one, key)
    for other, version in ((master, two), (MasterKey(new_key()), one)):
        with pytest.raises(Damaged, match=f"the key of Version {version} is damaged"):
            other.unwrap(version, wrapped)


def test_the_files_of_the_master_keys(tmp_path):
    keys = KeyDirectory(tmp_path / "new" / "keys")
    one, two = keys.create(), keys.create()
    version, key = ids.uuid7(), new_key()
    wrapped = keys.open(one).wrap(version, key)
    files = {path.name: path for path in keys.directory.iterdir()}

    assert set(files) == {f"{one}.key", f"{two}.key"}
    assert {path.stat().st_mode & 0o777 for path in files.values()} == {0o600}
    assert files[f"{one}.key"].read_bytes() != files[f"{two}.key"].read_bytes()
    assert keys.open(one).unwrap(version, wrapped) == key

    keys.create()
    keys.destroy_others(two)
    keys.destroy_others(two)
    assert [path.name for path in keys.directory.iterdir()] == [f"{two}.key"]
    with pytest.raises(RuntimeError, match="is not there"):
        keys.open(one)
    files[f"{two}.key"].write_bytes(b"short")
    with pytest.raises(RuntimeError, match="does not have 32 bytes"):
        keys.open(two)


def test_a_destroyed_master_key_is_overwritten(tmp_path):
    """Another name of the file shows what was written before it was removed."""
    keys = KeyDirectory(tmp_path / "keys")
    id = keys.create()
    (tmp_path / "other").hardlink_to(keys.directory / f"{id}.key")

    keys.destroy_others(ids.uuid7())

    assert (tmp_path / "other").read_bytes() == bytes(32)
    assert list(keys.directory.iterdir()) == []
