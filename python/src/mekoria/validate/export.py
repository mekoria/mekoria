"""Reads one export, and makes the checks that need no other export."""

import os
from collections import defaultdict
from collections.abc import Iterator
from functools import cached_property

from mekoria.bag import CHAIN, MANIFEST, Bag
from mekoria.errors import LimitReached, NotIJson, UnsupportedVersion
from mekoria.rules import broken_rules
from mekoria.schema import RECORD_TYPES, SPEC_VERSION
from mekoria.validate.bag import check_bag
from mekoria.validate.report import ExportSummary, Recorder
from mekoria.validate.schemas import errors
from mekoria.values import (
    Limits,
    body_digest,
    instant,
    next_chain_hash,
    parse,
)

NEEDS_MANIFEST = "it needs manifest-schema"


class Export:
    """What the validator could read of one export."""

    def __init__(self, path: str | os.PathLike, limits: Limits) -> None:
        self.bag = Bag(path, limits)
        self.path = self.bag.path
        self.manifest: dict | None = None
        self.records: list[dict] = []
        """The records that their schema accepts."""
        self.complete = True
        """Whether every record could be read."""
        self.lines: list[dict] | None = None
        """The lines of chain.jsonl, if all of them could be read."""
        self.chain_ok = False
        self.chained: list[dict] = []
        """The export's Events and Tombstones, in chain order."""
        self.chained_hashes: list[str] = []
        """The chain hash of each of them."""
        self.hashes: list[str] = []
        """The chain hash after each line of chain.jsonl."""

    @cached_property
    def destroyed(self) -> set[str]:
        """The targets of its Tombstones. Use this when all records are read."""
        return {r["target_id"] for r in self.records if r["type"] == "tombstone"}

    @property
    def run_manifest(self) -> dict:
        """The manifest of an export in a run, which always has one."""
        assert self.manifest is not None
        return self.manifest

    # These need a manifest.

    @property
    def id(self) -> str:
        return self.run_manifest["export_id"]

    @cached_property
    def created(self) -> int:
        return instant(self.run_manifest["created_at"])

    @property
    def is_full(self) -> bool:
        return self.run_manifest["scope"]["range"] == "full"

    @property
    def is_filtered(self) -> bool:
        return "filter" in self.run_manifest["scope"]

    @property
    def has_content(self) -> bool:
        return self.run_manifest["scope"]["content"] == "included"

    @property
    def previous_id(self) -> str | None:
        return self.run_manifest["scope"].get("previous_export_id")

    def summary(self) -> ExportSummary:
        count = len(self.records)
        if self.manifest is None:
            return ExportSummary(self.path, None, None, None, count)
        return ExportSummary(
            path=self.path,
            export_id=self.manifest["export_id"],
            created_at=self.manifest["created_at"],
            range=self.manifest["scope"]["range"],
            records=count,
        )


def read_export(path: str | os.PathLike, limits: Limits, report: Recorder) -> Export:
    """Read an export and make every check that concerns it alone."""
    export = Export(path, limits)
    _read_manifest(export, report)
    check_bag(export.bag, export.manifest, report)
    _read_records(export, report)
    _check_records(export, report)
    _read_chain(export, report)
    _check_chain(export, report)
    return export


def _read_manifest(export: Export, report: Recorder) -> None:
    if MANIFEST not in export.bag.files:
        report.skip("manifest-schema", export.path, f"{MANIFEST} is missing")
        return
    try:
        manifest = parse(export.bag.read(MANIFEST), export.bag.limits)
    except NotIJson as error:
        report.fail("manifest-schema", export.path, MANIFEST, str(error))
        return
    except LimitReached as error:
        report.skip("manifest-schema", export.path, str(error))
        return
    version = manifest.get("spec_version") if isinstance(manifest, dict) else None
    if isinstance(version, str) and version != SPEC_VERSION:
        raise UnsupportedVersion(
            f"{export.path} follows spec version {version[:60]!r}. "
            f"This validator supports version {SPEC_VERSION} only."
        )
    for error in errors("manifest.schema.json", manifest):
        report.fail("manifest-schema", export.path, MANIFEST, error)
    # The other rules of the schema compare members. A manifest that breaks one
    # of them can still be read, and the checks on those members go on.
    if not errors("manifest.schema.json", manifest, shape_only=True):
        export.manifest = manifest


def _read_lines(
    export: Export, name: str, check: str, report: Recorder
) -> Iterator[tuple[str, dict | None]]:
    """Yield the place and the object of each line of a JSON Lines file.

    The object is None where a line is not one I-JSON object.
    """
    limits = export.bag.limits

    def fail(where: str, message: str) -> None:
        report.fail(check, export.path, where, message)

    with open(export.bag.files[name], "rb") as file:
        number = 0
        while line := file.readline(limits.json_bytes + 2):
            number += 1
            where = f"{name}:{number}"
            if line.endswith(b"\n"):
                line = line[:-1]
            elif len(line) > limits.json_bytes:
                raise LimitReached(f"{where} is over {limits.json_bytes} bytes")
            else:
                fail(where, "the file does not end with a line feed")
            text = line.strip(b" \t\r")
            if not text:
                fail(where, "the line is blank")
                continue
            if text != line:
                fail(where, "the line has white space before or after the object")
            try:
                value = parse(text, limits)
            except NotIJson as error:
                fail(where, str(error))
                yield where, None
                continue
            if isinstance(value, dict):
                yield where, value
            else:
                fail(where, "the line is not a JSON object")
                yield where, None


def _read_records(export: Export, report: Recorder) -> None:
    for record_type in RECORD_TYPES:
        name = f"data/records/{record_type}.jsonl"
        if name not in export.bag.files:
            export.complete = False
            checks = ("record-json", "record-schema", "record-count")
            report.skip(checks, export.path, f"{name} is missing")
            continue
        count = 0
        try:
            for where, record in _read_lines(export, name, "record-json", report):
                count += 1
                if record is None:
                    export.complete = False
                    continue
                found = errors(f"{record_type}.schema.json", record)
                if found:
                    export.complete = False
                    # A bad id does not tell the reader where the record is.
                    if not any(error.startswith("id:") for error in found):
                        where = f"{record['id']} ({where})"
                    for error in found:
                        report.fail("record-schema", export.path, where, error)
                else:
                    export.records.append(record)
        except LimitReached as error:
            export.complete = False
            checks = ("record-json", "record-schema", "record-count")
            report.skip(checks, export.path, str(error))
            continue
        if export.manifest:
            expected = export.manifest["record_counts"][record_type]
            if count != expected:
                message = f"it has {count} records, and {MANIFEST} gives {expected}"
                report.fail("record-count", export.path, name, message)


def _check_records(export: Export, report: Recorder) -> None:
    def fail(check: str, record: dict, message: str) -> None:
        report.fail(check, export.path, record["id"], message)

    manifest = export.manifest
    if manifest is None:
        checks = ("record-count", "record-cell", "record-time")
        report.skip(checks, export.path, NEEDS_MANIFEST)
        report.skip("id-version", export.path, "export_id: " + NEEDS_MANIFEST)
    else:
        for field in ("cell_id", "export_id"):
            if manifest[field][14] != "7":
                message = f"{field} is not a version 7 UUID"
                report.fail("id-version", export.path, MANIFEST, message)
    if not export.complete:
        checks = (
            *("record-cell", "record-time", "id-version", "id-name"),
            *("version-pointer", "edge-ends", "relabel-names"),
        )
        report.skip(checks, export.path, "some records could not be read")

    for record in export.records:
        if manifest:
            if record["cell_id"] != manifest["cell_id"]:
                fail("record-cell", record, "its cell_id is not that of the export")
            if instant(record["recorded_at"]) > export.created:
                message = "its recorded_at is later than the export's created_at"
                fail("record-time", record, message)
        for check, message in broken_rules(record):
            fail(check, record, message)
        # The cell_id of the manifest is reported once, above.
        is_known = manifest and record["cell_id"] == manifest["cell_id"]
        if record["cell_id"][14] != "7" and not is_known:
            fail("id-version", record, "its cell_id is not a version 7 UUID")


def _read_chain(export: Export, report: Recorder) -> None:
    if CHAIN not in export.bag.files:
        report.skip("chain-schema", export.path, f"{CHAIN} is missing")
        return
    lines: list[dict] | None = []
    try:
        for where, line in _read_lines(export, CHAIN, "chain-schema", report):
            found = errors("chain.schema.json", line) if line is not None else []
            for error in found:
                report.fail("chain-schema", export.path, where, error)
            if line is None or found:
                lines = None
            elif lines is not None:
                lines.append(line)
    except LimitReached as error:
        report.skip("chain-schema", export.path, str(error))
        return
    export.lines = lines


def _check_chain(export: Export, report: Recorder) -> None:
    """Do the reader's check of section 6.4 that needs this export only."""
    checks = (
        *("chain-base", "chain-match", "chain-link", "chain-head"),
        *("chain-count", "chain-omitted"),
    )
    if export.manifest is None or export.lines is None:
        needs = NEEDS_MANIFEST if export.manifest is None else "it needs chain-schema"
        report.skip(checks, export.path, needs)
        return
    chain = export.manifest["chain"]
    export.chain_ok = True

    def fail(check: str, where: str, message: str) -> None:
        export.chain_ok = False
        report.fail(check, export.path, where, message)

    if export.is_full and chain["base"] is not None:
        fail("chain-base", MANIFEST, "chain.base is not null in a full export")

    unmatched: dict[str, list[dict]] = defaultdict(list)
    for record in export.records:
        if record["type"] in ("event", "tombstone"):
            digest = next_chain_hash(record["prev_hash"], body_digest(record))
            unmatched[digest].append(record)
    if not export.complete:
        export.chain_ok = False
        report.skip(
            ("chain-match", "chain-link"),
            export.path,
            "some records could not be read",
        )

    previous, omitted = chain["base"], 0
    for number, line in enumerate(export.lines, start=1):
        where = f"{CHAIN}:{number}"
        if "omitted" in line:
            omitted += 1
            if not export.is_filtered:
                fail("chain-omitted", where, "only a filtered export can omit a record")
            previous = next_chain_hash(previous, line["omitted"])
        else:
            matches = unmatched.pop(line["hash"], [])
            if len(matches) == 1:
                [record] = matches
                export.chained.append(record)
                export.chained_hashes.append(line["hash"])
                if record["prev_hash"] != previous:
                    message = "its prev_hash is not the chain hash before its line"
                    fail("chain-link", record["id"], message)
            elif matches or export.complete:
                message = f"{len(matches)} records left to match have this chain hash"
                fail("chain-match", where, message)
            previous = line["hash"]
        export.hashes.append(previous)
    for record in (record for records in unmatched.values() for record in records):
        fail("chain-match", record["id"], f"no line of {CHAIN} has its chain hash")

    if previous != chain["head"]:
        fail("chain-head", MANIFEST, "chain.head is not the last chain hash")
    counts = export.manifest["record_counts"]
    for name, value in (("length", len(export.lines)), ("omitted", omitted)):
        if chain[name] != value:
            message = f"chain.{name} is {chain[name]}, and {CHAIN} gives {value}"
            fail("chain-count", MANIFEST, message)
    if chain["length"] - chain["omitted"] != counts["event"] + counts["tombstone"]:
        message = "record_counts disagree with chain.length and chain.omitted"
        fail("chain-count", MANIFEST, message)
