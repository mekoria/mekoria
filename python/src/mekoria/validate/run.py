"""The checks on one run of exports: spec sections 8.3 and 8.4."""

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import cached_property
from itertools import pairwise
from typing import NamedTuple

from mekoria.bag import MANIFEST
from mekoria.schema import RECORD_TYPES
from mekoria.tree import roots, to_text
from mekoria.validate.checkpoint import Checkpoint, disagreements
from mekoria.validate.export import UNREADABLE, Export
from mekoria.validate.report import CHECKS, Recorder
from mekoria.values import instant

# The reference table of section 8.3: the types that a field can name.
REFERENCES: dict[str, dict[str, tuple[str, ...]]] = {
    "document": {"source_id": ("source",)},
    "version": {"document_id": ("document",), "access[].person_id": ("person",)},
    "edge": {
        "subject_id": ("version",),
        "object_id": ("version",),
        "decided_by.person_id": ("person",),
        "evidence[].record_id": RECORD_TYPES,
    },
    "event": {
        "source_id": ("source",),
        "actor_id": ("person",),
        "recipients[]": ("person",),
        # Other ones for a relabeled or an embedded Event: see _types.
        "target_id": ("version", "document"),
    },
    "person": {"source_id": ("source",)},
    "decision": {
        "subject_id": ("version", "document", "event"),
        "reason.stated_by": ("person",),
        "reason.evidence[].record_id": RECORD_TYPES,
    },
    "tombstone": {"target_id": ("version",), "actor_id": ("person",)},
    "manifest": {"actor_id": ("person",)},
}
PARENTS = {"version": "document_id", "document": "source_id"}
_TREE_CHECKS = tuple(name for name in CHECKS if name.startswith("tree-"))
_TOMBSTONE_CHECKS = (
    "tombstone-target",
    "tombstone-hold",
    "tombstone-policy",
    "tombstone-early",
)
_ORDER_CHECKS = ("relabel-target", "embed-target", *_TOMBSTONE_CHECKS)


class Pointer(NamedTuple):
    """The effective content pointer of a Version (section 4.3)."""

    version_id: str
    document_id: str
    content: dict
    record: dict
    """The pointer record: the Version, or the `embedded` Event that targets it."""


@dataclass
class Run:
    """Exports that build on each other, with the checks' shared state."""

    exports: list[Export]
    has_right_tree: bool = False
    """Whether no check of the record tree failed, and those of each export alone
    were made."""
    held: dict[str, dict] = field(default_factory=dict)
    """Every record of the run by its id."""
    place: dict[str, int] = field(default_factory=dict)
    """The position in the run of the export that has each record."""

    @property
    def is_whole(self) -> bool:
        return self.exports[0].is_full

    # These two are asked for each record, and a run can have many exports.
    @cached_property
    def is_filtered(self) -> bool:
        return any(export.is_filtered for export in self.exports)

    @cached_property
    def is_complete(self) -> bool:
        return all(export.complete for export in self.exports)

    @cached_property
    def in_order(self) -> list[tuple[Export, dict]]:
        """Each record and its export, in the order of seq. Of two with the same
        seq, which is an error, the one with the earlier recorded_at is first."""
        found = [
            (export, record) for export in self.exports for record in export.records
        ]
        found.sort(key=lambda one: (one[1]["seq"], instant(one[1]["recorded_at"])))
        return found

    @cached_property
    def _embedded(self) -> dict[str, dict]:
        """The first `embedded` Event that targets each record, by the target's id.

        A Version has one such Event. A second one, which is an error, gives it no
        other pointer.
        """
        found: dict[str, dict] = {}
        events = [one for one in self.held.values() if one.get("action") == "embedded"]
        for event in sorted(events, key=lambda event: event["seq"]):
            found.setdefault(event["target_id"], event)
        return found

    def pointers(self) -> Iterator[Pointer]:
        """Yield the effective pointer of each Version of the run.

        An `embedded` Event also gives that of a target that the run does not hold.
        """
        for version in self.held.values():
            if version["type"] == "version":
                record = version
                if version["content"]["kind"] != "embedded":
                    record = self._embedded.get(version["id"], version)
                content, document = record["content"], version["document_id"]
                yield Pointer(version["id"], document, content, record)
        for target, event in self._embedded.items():
            if target not in self.held:
                content = event["content"]
                document = content["ocfl_object"].removeprefix("urn:uuid:")
                yield Pointer(target, document, content, event)

    def holder(self, pointer: Pointer) -> Export:
        """Return the export that holds the pointer record."""
        return self.exports[self.place[pointer.record["id"]]]

    @property
    def not_whole(self) -> str:
        first = self.exports[0]
        return f"the run is not whole: it does not have export {first.previous_id}"

    def why_unknown(self) -> str | None:
        """Say why a record that the run does not hold can still exist."""
        if not self.is_complete:
            return UNREADABLE
        return None if self.is_whole else self.not_whole


def _values(node: dict, path: list[str]) -> Iterator[str]:
    """Yield the values that a path such as `access[].person_id` leads to."""
    name, rest = path[0].removesuffix("[]"), path[1:]
    if name not in node:
        return
    for item in node[name] if path[0].endswith("[]") else [node[name]]:
        if rest:
            yield from _values(item, rest)
        else:
            yield item


def _types(record: dict, path: str) -> tuple[str, ...]:
    """Return the types of record that a field of this record can name."""
    if path == "target_id" and record.get("action") == "relabeled":
        return RECORD_TYPES
    if path == "target_id" and record.get("action") == "embedded":
        return ("version",)
    return REFERENCES[record["type"]][path]


def _parent(record: dict) -> str | None:
    """Return the field with the record that a filter must keep with this one."""
    if record.get("action") == "embedded":
        return "target_id"
    return PARENTS.get(record["type"])


def check_run(
    exports: list[Export], checkpoints: list[Checkpoint], report: Recorder
) -> Run:
    """Make the checks of section 8.3 that compare records or exports.

    checkpoints are those that the person gave, of any cell.
    """
    run = Run(exports)
    _index(run, report)
    _check_series(run, report)
    for position, export in enumerate(exports):
        _check_references(run, position, export, report)
    _check_pointers(run, report)
    _check_version_numbers(run, report)
    _check_order(run, report)
    _check_checkpoints(run, checkpoints, report)
    run.has_right_tree = all(
        export.pieces is not None
        and not any(report.has_failed(check, export.path) for check in _TREE_CHECKS)
        for export in exports
    )
    _check_tombstone_times(run, report)
    _check_changes(run, report)
    return run


def _index(run: Run, report: Recorder) -> None:
    for position, export in enumerate(run.exports):
        for record in export.records:
            if record["id"] in run.held:
                message = "another record of the run has the same id"
                report.fail("record-id-unique", export.path, record["id"], message)
            else:
                run.held[record["id"]] = record
                run.place[record["id"]] = position
    why = run.why_unknown()
    if why:
        report.skip("record-id-unique", run.exports[0].path, why)


def _check_series(run: Run, report: Recorder) -> None:
    first = run.exports[0]
    if not run.is_whole:
        checks = ("tree-base", "series-cell", "series-scope", "series-time")
        report.skip(checks, first.path, run.not_whole)
    for before, export in zip(run.exports, run.exports[1:], strict=False):

        def fail(check: str, message: str, where: str = MANIFEST, export=export):
            report.fail(check, export.path, where, message)

        new, old = export.run_manifest, before.run_manifest
        if export.base != before.size:
            fail("tree-base", "tree.base is not the tree.size of the export before")
        elif export.pieces is None:
            report.skip("tree-base", export.path, "it needs tree-lines")
        # A base that is higher than the size has no root, and failed already.
        elif root := roots(export.pieces, {export.base}).get(export.base):
            if to_text(root) != old["tree"]["root"]:
                message = "the records before tree.base do not have the tree.root of"
                fail("tree-base", f"{message} the export before")
        if new["cell_id"] != old["cell_id"]:
            fail("series-cell", "its cell_id is not that of the export before")
        if export.is_filtered != before.is_filtered:
            fail("series-scope", "one of it and the export before has a filter")
        if export.has_content != before.has_content:
            fail("series-scope", "its content differs from that of the export before")
        if export.created < before.created:
            fail("series-time", "its created_at is earlier than the export before")
        elif export.created == before.created and export.size != before.size:
            message = "its created_at is that of the export before, and its tree.size"
            fail("series-time", f"{message} is not")
        for record in export.records:
            if instant(record["recorded_at"]) <= before.created:
                message = "its recorded_at is not later than the export before"
                fail("series-time", message, record["id"])
        if not export.complete:
            report.skip("series-time", export.path, UNREADABLE)


def _check_references(
    run: Run, position: int, export: Export, report: Recorder
) -> None:
    unknown = run.why_unknown()
    for record in (export.run_manifest | {"type": "manifest"}, *export.records):
        where = record.get("id", MANIFEST)
        for path in REFERENCES.get(record["type"], {}):
            for target in _values(record, path.split(".")):
                found = run.held.get(target)
                if found is None and export.is_filtered:
                    if run.is_complete:
                        message = f"{path} names {target}, which is not in this export"
                        report.note("reference-omitted", export.path, where, message)
                    if unknown:
                        report.skip("reference-type", export.path, unknown)
                elif found is None and unknown:
                    checks = ("reference-found", "reference-type")
                    report.skip(checks, export.path, unknown)
                elif found is None:
                    message = f"{path} names {target}, and no record has this id"
                    report.fail("reference-found", export.path, where, message)
                else:
                    if run.place[target] > position and not export.is_filtered:
                        message = f"{path} names {target}, which a later export has"
                        report.fail("reference-found", export.path, where, message)
                    if found["type"] not in _types(record, path):
                        message = f"{path} names a record of type {found['type']}"
                        report.fail("reference-type", export.path, where, message)
        parent = _parent(record)
        if export.is_filtered and parent:
            if run.place.get(record[parent], position + 1) > position:
                if record[parent] not in run.held and unknown:
                    report.skip("filter-parent", export.path, unknown)
                else:
                    message = f"{parent} names a record left out"
                    report.fail("filter-parent", export.path, where, message)
    if not export.complete:
        checks = ("reference-found", "reference-type", "filter-parent")
        report.skip(checks, export.path, UNREADABLE)


def _check_pointers(run: Run, report: Recorder) -> None:
    """Compare the pointer of each `embedded` Event with the target."""
    for export in run.exports:

        def fail(event: dict, message: str, export=export) -> None:
            report.fail("version-pointer", export.path, event["id"], message)

        for event in export.records:
            if event.get("action") != "embedded":
                continue
            target, content = run.held.get(event["target_id"]), event["content"]
            if target is None:
                _skip_absent(run, export, "version-pointer", report)
            elif target["type"] != "version":
                reason = "it needs reference-type"
                report.skip("version-pointer", export.path, reason)
            else:
                if content["ocfl_object"] != f"urn:uuid:{target['document_id']}":
                    message = "its ocfl_object does not name the Document of its target"
                    fail(event, message)
                if content["digest"] != target["content"]["digest"]:
                    fail(event, "its digest is not that of its target's content")


def embedded_versions(run: Run) -> dict[str, list[Pointer]]:
    """Return the pointers of the embedded Versions of each Document id, by OCFL
    version number."""
    found = defaultdict(list)
    for pointer in run.pointers():
        if pointer.content["kind"] == "embedded":
            found[pointer.document_id].append(pointer)
    for pointers in found.values():
        pointers.sort(key=lambda pointer: number_of(pointer.content["version"]))
    return found


def number_of(name: str) -> tuple[int, str]:
    """Return a key that sorts OCFL version names by number, of any length."""
    return len(name), name


def _check_version_numbers(run: Run, report: Recorder) -> None:
    for document, pointers in embedded_versions(run).items():
        names = [pointer.content["version"] for pointer in pointers]

        def fail(pointer: Pointer, message: str) -> None:
            export, where = run.holder(pointer), pointer.record["id"]
            report.fail("version-numbers", export.path, where, message)

        for before, pointer in pairwise(pointers):
            if before.content["version"] == pointer.content["version"]:
                fail(pointer, "another Version of its Document has its OCFL version")
            elif pointer.record["seq"] < before.record["seq"]:
                fail(pointer, "its seq is lower than that of the OCFL version before")
        if run.is_filtered:
            continue
        unknown = run.why_unknown()
        if unknown and (document not in run.held or not run.is_complete):
            first = run.holder(pointers[0])
            report.skip("version-numbers", first.path, unknown)
            continue
        for number, pointer in enumerate(pointers, start=1):
            if names[number - 1] != f"v{number}":
                if len(set(names)) == len(names):
                    fail(pointer, f"its Document has no Version for v{number}")
                break


def _has_wrong_order(run: Run, report: Recorder) -> bool:
    return any(report.has_failed("tree-seq", export.path) for export in run.exports)


def _check_order(run: Run, report: Recorder) -> None:
    """Compare the records of the run in the order of seq."""
    for (before, one), (export, record) in pairwise(run.in_order):
        # Each export alone was checked already.
        if before is not export and one["seq"] == record["seq"]:
            message = f"{one['id']} of another export has its seq"
            report.fail("tree-seq", export.path, record["id"], message)
    if _has_wrong_order(run, report):
        for export in run.exports:
            report.skip("tree-time", export.path, "it needs tree-seq")
        return
    last: dict | None = None  # The latest one so far.
    for export, record in run.in_order:
        if last and instant(record["recorded_at"]) < instant(last["recorded_at"]):
            message = f"its recorded_at is earlier than that of {last['id']}"
            report.fail("tree-time", export.path, record["id"], message)
        else:
            last = record
    for export in run.exports:
        if not export.complete:
            report.skip("tree-time", export.path, UNREADABLE)
    if not run.is_whole:
        report.skip("tree-time", run.exports[0].path, run.not_whole)


def _check_checkpoints(
    run: Run, checkpoints: list[Checkpoint], report: Recorder
) -> None:
    sizes: set[int] = set()
    compared: set[int] = set()
    for export in run.exports:
        cell = export.run_manifest["cell_id"]
        chosen = [one for one in checkpoints if one.cell_id == cell]
        if not chosen:
            continue
        asked = {checkpoint.size for checkpoint in chosen}
        known = {} if export.pieces is None else roots(export.pieces, asked)
        for checkpoint in chosen:
            for where, message in disagreements(export, checkpoint, known):
                message = f"{message} (its created_at is {checkpoint.created_at})"
                report.fail("tree-checkpoint", export.path, where, message)
        if not export.complete:
            report.skip("tree-checkpoint", export.path, UNREADABLE)
        sizes |= asked
        compared |= known.keys()
    last = run.exports[-1]
    for size in sorted(sizes - compared):
        reason = f"the run does not give the root of the first {size} records"
        report.skip("tree-checkpoint", last.path, reason)
    if compared and max(compared) < last.size:
        message = "the largest checkpoint that was compared covers"
        message = f"{message} {max(compared)} of the {last.size} records"
        report.note("checkpoint-reach", last.path, MANIFEST, message)


def _skip_absent(run: Run, export: Export, checks, report: Recorder) -> None:
    """Report checks that need a record the run does not hold."""
    unknown = run.why_unknown()
    if unknown:
        report.skip(checks, export.path, unknown)
    elif not export.is_filtered:
        report.skip(checks, export.path, "it needs reference-found")
    # In a whole filtered run the check counts as made (section 8.1).


def _check_tombstone_times(run: Run, report: Recorder) -> None:
    for export in run.exports:
        if not export.complete:
            report.skip("tombstone-time", export.path, UNREADABLE)
        for record in export.records:
            if record["type"] != "tombstone":
                continue
            if instant(record["occurred_at"]) > instant(record["recorded_at"]):
                message = "its occurred_at is later than its recorded_at"
                report.fail("tombstone-time", export.path, record["id"], message)


def _check_changes(run: Run, report: Recorder) -> None:
    """Follow the labels, the pointers and the Tombstones in the order of seq, and
    check what depends on them."""
    reason = None if run.is_complete else UNREADABLE
    if _has_wrong_order(run, report):
        reason = "it needs tree-seq"
    if reason:
        for export in run.exports:
            report.skip(_ORDER_CHECKS, export.path, reason)
        return
    changed: dict[str, dict] = {}
    embedded: set[str] = set()
    """The targets of the `embedded` Events so far."""
    destroyed: set[str] = set()
    """The targets of the Tombstones so far."""

    def labels(record: dict) -> dict:
        return changed.get(record["id"], record["labels"])

    for export, record in run.in_order:
        if record["type"] == "tombstone":
            target = run.held.get(record["target_id"])
            _check_tombstone(run, export, record, target, labels, report)
            destroyed.add(record["target_id"])
        elif record.get("action") == "embedded":
            _check_embedded(run, export, record, embedded, destroyed, report)
            embedded.add(record["target_id"])
        elif record.get("action") == "relabeled":
            target = run.held.get(record["target_id"])
            _check_relabel(run, export, record, target, report)
            if target:
                # One copy for each target: it can have many labels and Events.
                if target["id"] not in changed:
                    changed[target["id"]] = dict(target["labels"])
                now = changed[target["id"]]
                for name in record["changes"].get("unset", []):
                    now.pop(name, None)
                now.update(record["changes"].get("set", {}))


def _check_relabel(
    run: Run, export: Export, event: dict, target: dict | None, report: Recorder
) -> None:
    def fail(message: str) -> None:
        report.fail("relabel-target", export.path, event["id"], message)

    if target is None:
        _skip_absent(run, export, "relabel-target", report)
        return
    if target["id"] == event["id"]:
        fail("it targets itself")
    elif target["seq"] > event["seq"]:
        fail("its target comes after it")
    holds = "hold" in event["changes"].get("set", {})
    if holds and target["type"] not in ("version", "document"):
        fail(f"it gives a hold to a record of type {target['type']}")


def _check_embedded(
    run: Run,
    export: Export,
    event: dict,
    embedded: set[str],
    destroyed: set[str],
    report: Recorder,
) -> None:
    """Make the check embed-target. The two sets have the targets of the `embedded`
    Events and of the Tombstones before this Event."""

    def fail(message: str) -> None:
        report.fail("embed-target", export.path, event["id"], message)

    target = run.held.get(event["target_id"])
    if event["target_id"] in destroyed:
        fail("a Tombstone that targets its target comes before it")
    if event["target_id"] in embedded:
        fail("another embedded Event for its target comes before it")
    if target is None:
        _skip_absent(run, export, "embed-target", report)
        return
    if target["seq"] >= event["seq"]:
        fail("it does not come after its target")
    if target["type"] != "version":
        report.skip("embed-target", export.path, "it needs reference-type")
    elif target["content"]["kind"] == "embedded":
        fail("its target was written with an embedded pointer")


def _check_tombstone(
    run: Run,
    export: Export,
    tombstone: dict,
    target: dict | None,
    labels,
    report: Recorder,
) -> None:
    def fail(check: str, message: str) -> None:
        report.fail(check, export.path, tombstone["id"], message)

    if target is None:
        _skip_absent(run, export, _TOMBSTONE_CHECKS, report)
        return
    if target["seq"] >= tombstone["seq"]:
        fail("tombstone-target", "it does not come after its target")
    if target["type"] != "version":
        report.skip(_TOMBSTONE_CHECKS[1:], export.path, "it needs reference-type")
        return
    document = run.held.get(target["document_id"])
    if document is None:
        _skip_absent(run, export, "tombstone-hold", report)
    for record in (target, document):
        if record and "hold" in labels(record):
            fail("tombstone-hold", f"the {record['type']} {record['id']} has a hold")

    if tombstone["policy"]["kind"] != "retention":
        return
    retention = labels(target).get("retention")
    if retention is None:
        fail("tombstone-policy", "its target has no retention label")
        return
    if retention["policy"] != tombstone["policy"]["reference"]:
        message = "its reference is not the policy of the target's retention label"
        fail("tombstone-policy", message)
    until = retention.get("delete_after")
    if until and instant(tombstone["recorded_at"]) < instant(until):
        fail("tombstone-early", f"the target's delete_after is {until}")
