"""Reads and writes the exports that section 6 of the spec defines.

    from mekoria.export import Export
    from mekoria.models import Version

    export = Export("path/to/export")
    for version in export.records(Version):
        print(version.filename, export.content_state(version))

`Series` reads a full export and the incremental exports after it as one.

To know whether an export follows the spec, validate it with `mekoria.validate`.
"""

from mekoria.errors import (
    ContentUnavailable,
    ExportError,
    LimitReached,
    UnsupportedVersion,
)
from mekoria.export.manifest import Chain, Filter, Manifest, RecordCounts, Scope
from mekoria.export.reader import ContentState, Export
from mekoria.export.series import Series
from mekoria.values import Limits

__all__ = [
    "Chain",
    "ContentState",
    "ContentUnavailable",
    "Export",
    "ExportError",
    "Filter",
    "LimitReached",
    "Limits",
    "Manifest",
    "RecordCounts",
    "Scope",
    "Series",
    "UnsupportedVersion",
]
