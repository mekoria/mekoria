"""Reads one export, and makes the checks that need no other export."""

import os
from bisect import bisect_right
from collections.abc import Iterator
from functools import cached_property
from itertools import accumulate, zip_longest

from mekoria.bag import MANIFEST, TREE, Bag
from mekoria.errors import LimitReached, NotIJson, UnsupportedVersion
from mekoria.rules import broken_rules
from mekoria.schema import RECORD_TYPES, SPEC_VERSION
from mekoria.tree import Piece, Stack, from_text, leaf_hash, missing_nodes, to_text
from mekoria.validate.bag import check_bag
from mekoria.validate.report import ExportSummary, Recorder
from mekoria.validate.schemas import errors
from mekoria.values import Limits, instant, parse

NEEDS_MANIFEST = "it needs manifest-schema"
UNREADABLE = "some records could not be read"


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
        """The lines of tree.jsonl, if all of them could be read."""
        self.pieces: list[Piece] | None = None
        """The records and the lines, as nodes that cover each position of the tree
        once and in order. None if tree-lines failed or was not made."""

    @cached_property
    def destroyed(self) -> set[str]:
        """The targets of its Tombstones. Use this when all records are read."""
        return {r["target_id"] for r in self.records if r["type"] == "tombstone"}

    # These three are in the order of seq, and are used when all records are read.

    @cached_property
    def in_order(self) -> list[dict]:
        """The records."""
        return sorted(self.records, key=lambda record: record["seq"])

    @cached_property
    def positions(self) -> list[int]:
        """The seq of each record."""
        # JSON has one kind of number, and the schema takes 1.0 for an integer.
        return [int(record["seq"]) for record in self.in_order]

    @cached_property
    def latest(self) -> list[dict]:
        """For each record, the first one with the latest recorded_at up to it."""
        return list(accumulate(self.in_order, lambda *two: max(two, key=_recorded)))

    @cached_property
    def earliest(self) -> list[dict]:
        """For each record, the first one with the earliest recorded_at from it on."""

        def earlier(after: dict, record: dict) -> dict:
            return min(record, after, key=_recorded)

        return list(accumulate(self.in_order[::-1], earlier))[::-1]

    def place_of(self, position: int) -> str:
        """Return where the export has the piece that covers a position."""
        assert self.lines is not None
        index = bisect_right(self.positions, position) - 1
        if index >= 0 and self.positions[index] == position:
            return self.in_order[index]["id"]
        number = bisect_right(self.lines, position, key=lambda line: line["start"])
        return f"{TREE}:{number}"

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

    @cached_property
    def base(self) -> int:
        return int(self.run_manifest["tree"]["base"])

    @cached_property
    def size(self) -> int:
        return int(self.run_manifest["tree"]["size"])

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
    _read_tree(export, report)
    _check_tree(export, report)
    return export


def _recorded(record: dict) -> int:
    return instant(record["recorded_at"])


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
        report.skip(checks, export.path, UNREADABLE)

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


def _read_tree(export: Export, report: Recorder) -> None:
    if TREE not in export.bag.files:
        report.skip("tree-schema", export.path, f"{TREE} is missing")
        return
    lines: list[dict] | None = []
    try:
        for where, line in _read_lines(export, TREE, "tree-schema", report):
            found = errors("tree.schema.json", line) if line is not None else []
            for error in found:
                report.fail("tree-schema", export.path, where, error)
            if line is None or found:
                lines = None
            elif lines is not None:
                lines.append(line)
    except LimitReached as error:
        report.skip("tree-schema", export.path, str(error))
        return
    if not report.has_failed("tree-schema", export.path):
        export.lines = lines


def _check_tree(export: Export, report: Recorder) -> None:
    """Do the reader's check of section 6.4 that needs this export only."""

    def fail(check: str, where: str, message: str) -> None:
        report.fail(check, export.path, where, message)

    if export.manifest is None:
        checks = ("tree-seq", "tree-omitted", "tree-lines", "tree-root", "tree-base")
        report.skip(checks, export.path, NEEDS_MANIFEST)
        return
    base, size = export.base, export.size
    if export.is_full and base:
        fail("tree-base", MANIFEST, "tree.base is not 0 in a full export")
    if base > size:
        fail("tree-base", MANIFEST, "tree.base is higher than tree.size")

    held: list[int] = []
    for record, position in zip(export.in_order, export.positions, strict=True):
        if not base <= position < size:
            message = f"its seq is {position}, and the export covers {base} to"
            fail("tree-seq", record["id"], f"{message} {size - 1}")
        elif held and held[-1] == position:
            fail("tree-seq", record["id"], f"another record has the seq {position}")
        else:
            held.append(position)
    if not export.complete:
        checks = ("tree-seq", "tree-omitted", "tree-lines", "tree-root")
        report.skip(checks, export.path, UNREADABLE)
        return
    if not export.is_filtered:
        # By the gaps: size is what the export says, and can be very large.
        for position, following in zip([base - 1, *held], [*held, size], strict=True):
            if following - position > 1:
                gap = f"from {position + 1} to {following - 1}"
                fail("tree-omitted", MANIFEST, f"no record has a seq {gap}")

    if export.lines is None:
        report.skip(("tree-lines", "tree-root"), export.path, "it needs tree-schema")
        return
    for check in ("tree-seq", "tree-omitted"):
        if report.has_failed(check, export.path):
            report.skip(("tree-lines", "tree-root"), export.path, f"it needs {check}")
            return
    if not _has_right_lines(export, held, fail):
        report.skip("tree-root", export.path, "it needs tree-lines")
        return
    lines = (
        Piece(int(line["start"]), int(line["count"]), from_text(line["hash"]))
        for line in export.lines
    )
    leaves = (
        Piece(position, 1, leaf_hash(record))
        for record, position in zip(export.in_order, held, strict=True)
    )
    export.pieces = sorted([*lines, *leaves])
    if to_text(Stack(export.pieces).root()) != export.manifest["tree"]["root"]:
        fail("tree-root", MANIFEST, "tree.root is not the root of the records")


def _has_right_lines(export: Export, held: list[int], fail) -> bool:
    """Make the check tree-lines. It stops at the first line that is wrong."""
    assert export.lines is not None
    nodes = missing_nodes(export.base, export.size, held)
    for number, (line, node) in enumerate(zip_longest(export.lines, nodes), start=1):
        if line and node and (line["start"], line["count"]) == node:
            continue
        message = "no line belongs here"
        if node:
            message = f"a line with start {node[0]} and count {node[1]} belongs here"
        fail("tree-lines", f"{TREE}:{number}" if line else TREE, message)
        return False
    return True
