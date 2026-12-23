"""What a connector is written with.

    from mekoria.sdk import Connector, FoundVersion

A connector reads one account of a source system. Its `sync` says what it found,
and `Connector.run` makes the records and writes them as the next export of a
cell. `mekoria.sdk.fs` has an example that reads a folder.

`mekoria.ids` makes the identifiers of the records, and
`mekoria.values.timestamp` their timestamps.

Software that keeps the records of a cell in another way than `Connector.run`,
such as in a database, calls `sync` itself, after `check_directory` with each
directory that it writes to. `make_drafts` then makes the records of what it found,
and `read_content` reads a content and gives the digest for its pointer.
"""

from mekoria.sdk.connector import Connector, RunResult, cursor_text
from mekoria.sdk.found import (
    Content,
    Draft,
    FoundVersion,
    Skipped,
    make_drafts,
    read_content,
)

__all__ = [
    "Connector",
    "Content",
    "Draft",
    "FoundVersion",
    "RunResult",
    "Skipped",
    "cursor_text",
    "make_drafts",
    "read_content",
]
