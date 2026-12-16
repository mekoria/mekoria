"""Shared by the test_spec_* modules: the spec's files, and the spec's hash chain."""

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


def example(record_type: str) -> dict:
    path = SPEC / "examples" / f"{record_type}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _digest_bytes(digest: str | None) -> bytes:
    """Return the 64 bytes of a digest, or no bytes for null."""
    return b"" if digest is None else bytes.fromhex(digest.removeprefix("sha512:"))


def body_digest(record: dict) -> str:
    """Spec section 3.5: SHA-512 of the record without prev_hash, in canonical JSON."""
    body = {name: value for name, value in record.items() if name != "prev_hash"}
    return "sha512:" + hashlib.sha512(rfc8785.dumps(body)).hexdigest()


def next_chain_hash(previous: str | None, body: str) -> str:
    """Spec section 3.5: SHA-512 of the previous chain hash and a body digest.

    The first record of a chain has no previous chain hash, and its chain hash
    is the SHA-512 of its body digest alone.
    """
    joined = _digest_bytes(previous) + _digest_bytes(body)
    return "sha512:" + hashlib.sha512(joined).hexdigest()


def chain_hash(record: dict) -> str:
    return next_chain_hash(record["prev_hash"], body_digest(record))


def chain_problems(
    manifest: dict,
    lines: list[dict],
    records: list[dict],
    previous_manifest: dict | None = None,
) -> list[str]:
    """Do the reader's check of spec section 6.4 and return what it finds wrong.

    records are the Events and Tombstones in the export. previous_manifest is
    the manifest of the export before it, when the reader holds that export.
    """
    chain, problems = manifest["chain"], []
    if previous_manifest and chain["base"] != previous_manifest["chain"]["head"]:
        problems.append("chain.base is not the chain.head of the export before")
    by_hash: dict[str, list[dict]] = {}
    for record in records:
        by_hash.setdefault(chain_hash(record), []).append(record)

    previous, omitted = chain["base"], 0
    for number, line in enumerate(lines, start=1):
        if "hash" in line:
            matches = by_hash.pop(line["hash"], [])
            if len(matches) != 1:
                problems.append(f"line {number}: {len(matches)} records have this hash")
            elif matches[0]["prev_hash"] != previous:
                problems.append(f"line {number}: prev_hash is not the hash before it")
            previous = line["hash"]
        else:
            previous = next_chain_hash(previous, line["omitted"])
            omitted += 1

    if by_hash:
        problems.append(f"{len(by_hash)} chained records are on no line")
    if previous != chain["head"]:
        problems.append("the last chain hash is not chain.head")
    if len(lines) != chain["length"]:
        problems.append("the number of lines is not chain.length")
    if omitted != chain["omitted"]:
        problems.append("the number of omitted lines is not chain.omitted")
    if omitted and "filter" not in manifest["scope"]:
        problems.append("an export with no filter has omitted lines")
    if manifest["scope"]["range"] == "full" and chain["base"] is not None:
        problems.append("a full export has a chain.base")
    counts = manifest["record_counts"]
    if chain["length"] - chain["omitted"] != counts["event"] + counts["tombstone"]:
        problems.append("the record counts disagree with the chain summary")
    return problems
