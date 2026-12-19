"""What a validator reports: spec section 8.1."""

from collections import Counter
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field

# Every check of spec sections 8.3 and 8.5, in the order of their tables.
CHECKS = (
    "bag-valid",
    "bag-checksum",
    "bag-files",
    "bag-context",
    "bag-info",
    "manifest-schema",
    "record-json",
    "record-schema",
    "record-count",
    "record-cell",
    "record-time",
    "record-id-unique",
    "id-version",
    "id-name",
    "version-pointer",
    "version-numbers",
    "edge-ends",
    "reference-found",
    "reference-type",
    "reference-order",
    "filter-parent",
    "tree-schema",
    "tree-seq",
    "tree-omitted",
    "tree-lines",
    "tree-root",
    "tree-base",
    "tree-time",
    "tree-checkpoint",
    "relabel-names",
    "relabel-target",
    "embed-target",
    "tombstone-time",
    "tombstone-target",
    "tombstone-hold",
    "tombstone-policy",
    "tombstone-early",
    "series-links",
    "series-cell",
    "series-scope",
    "series-time",
    "ocfl-valid",
    "ocfl-layout",
    "ocfl-inventory",
    "ocfl-versions",
    "ocfl-state",
    "content-missing",
    "content-corrupt",
    "cell-record",
    "cell-tree",
    "cell-checkpoint",
    "cell-filter-kept",
    "cell-destroyed",
)
# The notes of spec section 8.6.
NOTES = (
    "content-destroyed",
    "content-fingerprint",
    "content-external",
    "content-omitted",
    "reference-omitted",
    "checkpoint-reach",
    "cell-not-compared",
    "ocfl-warning",
)


@dataclass(frozen=True)
class Finding:
    """A check that failed, or a note."""

    name: str
    """The name that spec section 8 gives the check or the note."""
    export: str
    """The directory of the export, as the caller gave it."""
    where: str
    """A record's id, or a file and, in a JSON Lines file, the line."""
    message: str


@dataclass(frozen=True)
class NotMade:
    """A check that was not made, or not on everything it applies to."""

    name: str
    export: str
    reason: str


@dataclass(frozen=True)
class ExportSummary:
    path: str
    export_id: str | None
    created_at: str | None
    range: str | None
    records: int


@dataclass
class Report:
    """The result of validating one or more exports."""

    exports: list[ExportSummary] = field(default_factory=list)
    failed: list[Finding] = field(default_factory=list)
    not_made: list[NotMade] = field(default_factory=list)
    notes: list[Finding] = field(default_factory=list)

    @property
    def result(self) -> str:
        """`invalid`, `incomplete` or `valid`."""
        if self.failed:
            return "invalid"
        return "incomplete" if self.not_made else "valid"

    def as_dict(self) -> dict:
        """Return the report as JSON values."""
        return {"result": self.result, **asdict(self)}


MOST = 10_000
"""How many failures of one check in one export a report lists. An export could
otherwise make the validator hold millions of them."""


class Recorder:
    """Collects findings. It keeps one of each, because runs can share exports."""

    def __init__(self) -> None:
        self._count: Counter[tuple[str, str]] = Counter()
        """The number of failures of each check in each export."""
        # A dict keeps the order in which the findings came.
        self._failed: dict[Finding, None] = {}
        self._not_made: dict[NotMade, None] = {}
        self._notes: dict[Finding, None] = {}

    def fail(self, name: str, export: str, where: str, message: str) -> None:
        assert name in CHECKS, name
        finding = Finding(name, export, where, message)
        if finding in self._failed:
            return
        if self._count[name, export] == MOST:
            self.skip(name, export, f"it stopped after {MOST} failures")
            return
        self._count[name, export] += 1
        self._failed[finding] = None

    def has_failed(self, name: str, export: str) -> bool:
        """Tell whether a check failed in an export so far."""
        assert name in CHECKS, name
        return (name, export) in self._count

    def skip(self, names: str | Iterable[str], export: str, reason: str) -> None:
        for name in [names] if isinstance(names, str) else names:
            assert name in CHECKS, name
            self._not_made[NotMade(name, export, reason)] = None

    def note(self, name: str, export: str, where: str, message: str) -> None:
        assert name in NOTES, name
        self._notes[Finding(name, export, where, message)] = None

    def report(self, exports: list[ExportSummary]) -> Report:
        def in_order(found: Iterable) -> list:
            return sorted(found, key=lambda f: CHECKS.index(f.name))

        notes = sorted(self._notes, key=lambda note: NOTES.index(note.name))
        return Report(exports, in_order(self._failed), in_order(self._not_made), notes)
