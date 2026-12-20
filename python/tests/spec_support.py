"""Shared by the test_spec_* modules: the spec's files, and the spec's record tree."""

import hashlib
import json
from pathlib import Path

import rfc8785
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

SPEC = Path(__file__).resolve().parents[2] / "spec"
RECORD_TYPES = [
    "source",
    "document",
    "version",
    "edge",
    "event",
    "person",
    "decision",
    "tombstone",
]
DIGEST = "sha512:" + "0" * 128
UUID_V5 = "de4561ad-09bb-582a-a847-3bac2f292303"
# For identifiers that the spec makes version 7, such as an export's.
UUID_V7 = "01a278f0-1c00-7b3e-9d51-2f6c0a4e8b17"

SCHEMAS = {
    path.name: json.loads(path.read_text(encoding="utf-8"))
    for path in sorted((SPEC / "schema").glob("*.schema.json"))
}
REGISTRY = Registry().with_resources(
    (schema["$id"], Resource.from_contents(schema)) for schema in SCHEMAS.values()
)


def validator(name: str) -> Draft202012Validator:
    return Draft202012Validator(
        SCHEMAS[f"{name}.schema.json"],
        registry=REGISTRY,
        format_checker=FormatChecker(),
    )


def is_content_file(name: str) -> bool:
    """Spec section 7.3: tell whether an export can have a content file of this name."""
    common = SCHEMAS["common.schema.json"]["$id"]
    form = Draft202012Validator(
        {"$ref": f"{common}#/$defs/content_file"}, registry=REGISTRY
    )
    # The schema counts characters.
    return form.is_valid(name) and len(name.encode("utf-8")) <= 255


def example(record_type: str) -> dict:
    path = SPEC / "examples" / f"{record_type}.json"
    return json.loads(path.read_text(encoding="utf-8"))


# The record tree, written from the spec and from RFC 9162 with nothing from the
# package, so that the tests compare the two.


def _hash(*parts: bytes) -> str:
    return "sha512:" + hashlib.sha512(b"".join(parts)).hexdigest()


def _bytes(digest: str) -> bytes:
    return bytes.fromhex(digest.removeprefix("sha512:"))


def leaf_hash(record: dict) -> str:
    """Spec section 3.5: the hash of the byte 0x00 and the canonical JSON."""
    return _hash(b"\x00", rfc8785.dumps(record))


def parent_hash(left: str, right: str) -> str:
    """Spec section 3.5: the hash of the byte 0x01 and the two children."""
    return _hash(b"\x01", _bytes(left), _bytes(right))


def _split(count: int) -> int:
    """Return the largest power of two that is smaller than count."""
    left = 1
    while left * 2 < count:
        left *= 2
    return left


def tree_root(leaves: list[str]) -> str:
    """RFC 9162, section 2.1.1: the root of the tree over these leaf hashes."""
    if not leaves:
        return _hash()
    if len(leaves) == 1:
        return leaves[0]
    left = _split(len(leaves))
    return parent_hash(tree_root(leaves[:left]), tree_root(leaves[left:]))


def tree_nodes(base: int, size: int, held: set[int]) -> list[tuple[int, int]]:
    """Spec section 6.4: the start and the count of each line of tree.jsonl."""

    def has_line(start: int, count: int) -> bool:
        covered = range(start, start + count)
        return (
            count in {2**power for power in range(54)}
            and not held.intersection(covered)
            and len({position < base for position in covered}) == 1
        )

    def visit(start: int, count: int) -> list[tuple[int, int]]:
        if has_line(start, count):
            return [(start, count)]
        if count == 1:
            return []
        left = _split(count)
        return visit(start, left) + visit(start + left, count - left)

    return visit(0, size) if size else []


def tree_lines(leaves: list[str], base: int, held: set[int]) -> list[dict]:
    """Spec section 6.4: the lines of tree.jsonl, from every leaf hash of the cell."""
    return [
        {"start": start, "count": n, "hash": tree_root(leaves[start : start + n])}
        for start, n in tree_nodes(base, len(leaves), held)
    ]


def root_of(pieces: list[tuple[int, str]]) -> str:
    """Spec section 6.4, step 3: the root from the count and the hash of each piece."""
    stack: list[tuple[int, str]] = []

    def join() -> None:
        (right_count, right), (left_count, left) = stack.pop(), stack.pop()
        stack.append((left_count + right_count, parent_hash(left, right)))

    for piece in pieces:
        stack.append(piece)
        while len(stack) > 1 and stack[-1][0] == stack[-2][0]:
            join()
    while len(stack) > 1:
        join()
    return stack[0][1] if stack else _hash()


def tree_problems(
    manifest: dict,
    lines: list[dict],
    records: list[dict],
    previous_manifest: dict | None = None,
) -> list[str]:
    """Do the reader's check of spec section 6.4 and return what it finds wrong.

    records are all those of the export. previous_manifest is the manifest of the
    export before it, when the reader holds that export.
    """
    tree, problems = manifest["tree"], []
    base, size = tree["base"], tree["size"]
    positions = [record["seq"] for record in records]
    held = set(positions)
    if len(held) < len(positions):
        problems.append("two records have the same seq")
    if not held <= set(range(base, size)):
        problems.append("a seq is not one that the export covers")
    if "filter" not in manifest["scope"] and held < set(range(base, size)):
        problems.append("an export with no filter lacks a record")
    nodes = [(line["start"], line["count"]) for line in lines]
    if nodes != tree_nodes(base, size, held):
        problems.append("the lines are not those of section 6.4")
    if manifest["scope"]["range"] == "full" and base != 0:
        problems.append("a full export has a tree.base")
    if previous_manifest and base != previous_manifest["tree"]["size"]:
        problems.append("tree.base is not the tree.size of the export before")
    if problems:
        return problems

    pieces = sorted(
        [(line["start"], line["count"], line["hash"]) for line in lines]
        + [(record["seq"], 1, leaf_hash(record)) for record in records]
    )
    if root_of([piece[1:] for piece in pieces]) != tree["root"]:
        problems.append("the root is not tree.root")
    before = root_of([piece[1:] for piece in pieces if piece[0] < base])
    if previous_manifest and before != previous_manifest["tree"]["root"]:
        problems.append("the root before tree.base is not that of the export before")
    return problems
