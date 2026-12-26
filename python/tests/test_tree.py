"""The record tree of the package, against the tree that the tests compute from the
definitions in the spec."""

import builtins
import json
import random
import time
from datetime import date
from functools import cache

import pytest
from bag_writer import json_file, seal, write
from golden_bag import GOLDEN_BAG
from honest_cell import HonestCell
from spec_support import leaf_hash, root_of, tree_lines, tree_nodes, tree_root

from mekoria import tree
from mekoria.export import Export
from mekoria.tree import Piece, Stack, missing_nodes, roots
from mekoria.validate import validate

LEAVES = [leaf_hash({"number": number}) for number in range(140)]
LARGEST = 2**53 - 1
"""The largest integer of the spec."""


def pieces_of(leaves: list[str], start: int = 0) -> list[Piece]:
    hashes = map(tree.from_text, leaves)
    return [Piece(position, 1, hash) for position, hash in enumerate(hashes, start)]


def test_the_hash_of_a_record():
    for record in Export(GOLDEN_BAG).records():
        expected = leaf_hash(record.to_dict())
        assert tree.to_text(tree.leaf_hash(record.to_dict())) == expected
        assert record.leaf_hash() == expected
        assert tree.from_text(expected) == tree.leaf_hash(record.to_dict())
        # Pydantic gives an array as a tuple here.
        assert tree.from_text(expected) == tree.leaf_hash(record.model_dump())


@pytest.mark.parametrize("number", ["nan", "inf", "-inf"])
def test_no_hash_of_a_number_that_json_does_not_have(number):
    value = float(number)
    for record in ({"x": value}, {"x": [{"y": value}]}, {"x": (1, value)}):
        with pytest.raises(ValueError, match=f"JSON has no number {number}"):
            tree.leaf_hash(record)


def test_no_hash_of_a_type_that_json_does_not_have():
    others: list[object] = [b"x", {1}, date(2026, 1, 5), {1: "x"}, {None: "x"}]
    # Python 3.15 has one more type that json.dumps takes.
    if frozen := getattr(builtins, "frozendict", None):
        others.append(frozen({"b": 1, "a": 2}))
    for value in others:
        for record in ({"x": value}, {"é": [value]}):
            with pytest.raises(TypeError, match="JSON"):
                tree.leaf_hash(record)


def test_the_root_of_each_number_of_records():
    pieces = pieces_of(LEAVES)
    found = roots(pieces, range(len(LEAVES) + 1))
    assert list(found) == list(range(len(LEAVES) + 1))
    for size, root in found.items():
        assert tree.to_text(root) == tree_root(LEAVES[:size])
        stack = Stack(pieces[:size])
        assert stack.root() == root
        assert len(stack.nodes) == size.bit_count()
    assert roots(pieces, {3, 1000}).keys() == {3}


def check_lines(base: int, size: int, held: set[int]) -> None:
    """Compare the lines that an export needs, and the roots that it gives."""
    nodes = list(missing_nodes(base, size, sorted(held)))
    assert nodes == tree_nodes(base, size, held), (base, size, held)
    lines = tree_lines(LEAVES[:size], base, held)
    pieces = [
        Piece(line["start"], line["count"], tree.from_text(line["hash"]))
        for line in lines
    ]
    pieces += [piece for piece in pieces_of(LEAVES[:size]) if piece.start in held]
    pieces.sort()
    # They cover each position once.
    ends = [0, *(piece.end for piece in pieces)]
    assert [piece.start for piece in pieces] + [size] == ends
    found = roots(pieces, {base, size})
    assert found.keys() == {base, size}, (base, size, held)
    for count, root in found.items():
        assert tree.to_text(root) == tree_root(LEAVES[:count])
    texts = [(piece.count, tree.to_text(piece.hash)) for piece in pieces]
    assert root_of(texts) == tree_root(LEAVES[:size])


def test_the_lines_of_every_small_export():
    for size in range(9):
        for base in range(size + 1):
            for chosen in range(2 ** (size - base)):
                held = {base + n for n in range(size - base) if chosen >> n & 1}
                check_lines(base, size, held)


def test_the_lines_of_larger_exports():
    rng = random.Random(0)
    for _ in range(400):
        size = rng.randint(1, len(LEAVES))
        base = rng.choice([0, rng.randint(0, size)])
        number = rng.choice([0, 1, 2, size - base, rng.randint(0, size - base)])
        number = min(number, size - base)
        check_lines(base, size, set(rng.sample(range(base, size), number)))


def test_the_next_export_follows_from_the_records_and_lines_of_one():
    """The writer needs no other hash for the positions below the new base."""
    rng = random.Random(1)
    for _ in range(300):
        sizes = sorted(rng.choices(range(len(LEAVES) + 1), k=3))
        known = Stack()
        for base, size in zip([0, *sizes], sizes, strict=False):
            held = {n for n in range(base, size) if rng.random() < 0.3}
            before = {(node.start, node.count): node.hash for node in known.nodes}
            lines = []
            for start, count in missing_nodes(base, size, sorted(held)):
                if start < base:
                    found = before[start, count]
                else:
                    covered = pieces_of(LEAVES[start : start + count], start)
                    found = Stack(covered).root()
                lines.append(Piece(start, count, found))
            pieces = pieces_of(LEAVES[:size])
            known = Stack(sorted(lines + [p for p in pieces if p.start in held]))
            assert tree.to_text(known.root()) == tree_root(LEAVES[:size])


@pytest.mark.parametrize("base", [0, 1, 2**52 + 1, LARGEST])
@pytest.mark.parametrize("number", [0, 1, 1000])
def test_the_largest_tree_has_few_lines(base, number):
    """An export can give any size, so the work cannot depend on it."""
    rng = random.Random(number)
    held = sorted(
        {rng.randrange(base, LARGEST) for _ in range(number)} if base < LARGEST else ()
    )
    nodes = list(missing_nodes(base, LARGEST, held))
    assert len(nodes) <= 2 * 53 * (len(held) + 1)
    assert sum(count for _, count in nodes) == LARGEST - len(held)


@pytest.mark.parametrize("is_filtered", [True, False])
@pytest.mark.parametrize("tree_size", [10**9, LARGEST])
def test_a_manifest_that_gives_a_large_tree(is_filtered, tree_size, tmp_path):
    cell = HonestCell(tmp_path)
    source = cell.source()
    for number in range(20):
        cell.document(source, str(number))
    path = cell.export(keep=(lambda record: True) if is_filtered else None).path
    manifest = json.loads((path / "data/manifest.json").read_bytes())
    manifest["tree"]["size"] = tree_size
    write(path / "data/manifest.json", json_file(manifest))
    seal(path)

    start = time.perf_counter()
    report = validate([path])
    assert time.perf_counter() - start < 5
    assert report.result == "invalid"
    assert all(len(finding.message) < 1000 for finding in report.failed)


def test_the_size_of_a_proof():
    """What section 6.4 says of an export with n of a million records."""

    @cache
    def most(size: int, n: int) -> int:
        """Return the most lines that there can be for n of size positions."""
        if n == 0:
            return size.bit_count()
        if size == 1:
            return 0
        left = 1 << ((size - 1).bit_length() - 1)
        right = size - left
        splits = range(max(0, n - right), min(n, left) + 1)
        return max(most(left, i) + most(right, n - i) for i in splits)

    assert most(1_000_000, 1) == 25
    assert all(most(1_000_000, n) <= 17 * n + 8 for n in range(1, 40))
    rng = random.Random(2)
    found = set()
    for _ in range(3000):
        n = rng.randint(1, 5)
        held = sorted(rng.sample(range(1_000_000), n))
        lines = len(list(missing_nodes(0, 1_000_000, held)))
        assert lines <= most(1_000_000, n)
        found.add((n, lines))
    assert (1, 25) in found
