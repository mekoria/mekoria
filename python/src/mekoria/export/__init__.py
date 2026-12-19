"""Reads and writes the exports that section 6 of the spec defines.

    from mekoria.export import Export
    from mekoria.models import Version

    export = Export("path/to/export")
    for version in export.records(Version):
        print(version.filename, export.content_state(version))

`Series` reads a full export and the incremental exports after it as one.
`write_export` writes a full export, or the next one of a `Series`. With a
`RecordFilter`, it leaves records out. `series_in` gives the series in a directory,
and keeps other writers off it meanwhile.

To know whether an export follows the spec, validate it with `mekoria.validate`.
"""

from mekoria.errors import (
    ContentUnavailable,
    ExportError,
    LimitReached,
    UnsupportedVersion,
)
from mekoria.export.directory import series_in
from mekoria.export.manifest import (
    Checkpoint,
    Filter,
    Manifest,
    RecordCounts,
    Scope,
    Tree,
)
from mekoria.export.reader import ContentState, Export
from mekoria.export.series import Series
from mekoria.export.writer import RecordFilter, write_export
from mekoria.values import Limits

__all__ = [
    "Checkpoint",
    "ContentState",
    "ContentUnavailable",
    "Export",
    "ExportError",
    "Filter",
    "LimitReached",
    "Limits",
    "Manifest",
    "RecordCounts",
    "RecordFilter",
    "Scope",
    "Series",
    "Tree",
    "UnsupportedVersion",
    "series_in",
    "write_export",
]
