"""The record tree of a cell: spec sections 3.5 and 6.4.

The tree is the Merkle tree of RFC 9162, section 2.1.1, with SHA-512. A reader
computes its root from pieces: the records it has, and the lines of `tree.jsonl`
for the positions it has no record for.
"""

import hashlib
from bisect import bisect_left
from collections.abc import Container, Iterable, Iterator, Sequence
from typing import Any, NamedTuple

from mekoria.values import canonical

EMPTY_ROOT = hashlib.sha512().digest()
"""The root of a tree with no record."""


class Piece(NamedTuple):
    """A node of the tree whose hash is known, such as that of one record."""

    start: int
    """The first position that the node covers."""
    count: int
    """The number of positions that it covers."""
    hash: bytes

    @property
    def end(self) -> int:
        """The first position after those that the node covers."""
        return self.start + self.count


def leaf_hash(record: dict[str, Any]) -> bytes:
    """Return the hash of a record's leaf.

    Raises what `values.canonical` raises, and a ValueError for any lone surrogate.
    """
    return hashlib.sha512(b"\x00" + canonical(record).encode("utf-8")).digest()


def _parent(left: Piece, right: Piece) -> Piece:
    digest = hashlib.sha512(b"\x01" + left.hash + right.hash).digest()
    return Piece(left.start, left.count + right.count, digest)


class Stack:
    """The nodes that cover the pieces added so far, as few as there can be.

    This is the procedure of section 6.4, step 3. Pieces are added in the order of
    their positions, with no gap and no overlap. Each one covers a power of two of
    positions, as a line of `tree.jsonl` does, so the nodes do too.
    """

    def __init__(self, pieces: Iterable[Piece] = ()) -> None:
        self.nodes: list[Piece] = []
        for piece in pieces:
            self.add(piece)

    def add(self, piece: Piece) -> list[Piece]:
        """Add a piece, and return the nodes that it completes, smallest first."""
        made = []
        while self.nodes and self.nodes[-1].count == piece.count:
            piece = _parent(self.nodes.pop(), piece)
            made.append(piece)
        self.nodes.append(piece)
        return made

    def root(self) -> bytes:
        """Return the root of the tree over the positions of the pieces."""
        found = None
        for node in reversed(self.nodes):
            found = node if found is None else _parent(node, found)
        return EMPTY_ROOT if found is None else found.hash


def roots(pieces: Iterable[Piece], sizes: Container[int]) -> dict[int, bytes]:
    """Return the root of the first n records, for each n in sizes for which the
    pieces give it: none of them covers positions on both sides of n."""
    stack = Stack()
    found = {0: EMPTY_ROOT} if 0 in sizes else {}
    for piece in pieces:
        stack.add(piece)
        if piece.end in sizes:
            found[piece.end] = stack.root()
    return found


def missing_nodes(
    base: int, size: int, held: Sequence[int]
) -> Iterator[tuple[int, int]]:
    """Yield the start and the count of each node that `tree.jsonl` has a line for.

    held has the positions of the export's records, in order. Each is at least
    base and lower than size.
    """
    waiting = [(0, size)] if size else []
    while waiting:
        start, count = waiting.pop()
        first = bisect_left(held, start)
        records = bisect_left(held, start + count, first) - first
        if records == count:
            continue
        is_whole = count & (count - 1) == 0  # A power of two.
        if is_whole and not records and (start + count <= base or start >= base):
            yield start, count
            continue
        # The largest power of two that is smaller than count.
        left = 1 << ((count - 1).bit_length() - 1)
        waiting += [(start + left, count - left), (start, left)]


def to_text(hash: bytes) -> str:
    """Return a hash of the tree in the form of a digest (section 3.3)."""
    return f"sha512:{hash.hex()}"


def from_text(digest: str) -> bytes:
    """Return the bytes of a hash that has the form of a digest."""
    return bytes.fromhex(digest.removeprefix("sha512:"))
