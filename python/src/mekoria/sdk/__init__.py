"""What a connector is written with.

    from mekoria.sdk import Connector, FoundVersion

A connector reads one account of a source system. Its `sync` says what it found,
and `Connector.run` makes the records and writes them as the next export of a
cell. `mekoria.sdk.fs` has an example that reads a folder.

`mekoria.ids` makes the identifiers of the records, and
`mekoria.values.timestamp` their timestamps.
"""

from mekoria.sdk.connector import (
    Connector,
    Content,
    FoundVersion,
    RunResult,
    Skipped,
)

__all__ = ["Connector", "Content", "FoundVersion", "RunResult", "Skipped"]
