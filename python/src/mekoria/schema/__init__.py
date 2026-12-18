"""The JSON Schemas and the JSON-LD context of spec v0.1, as files in the package.

The files are copies of spec/schema/ and spec/context.jsonld.
"""

import json
from functools import cache
from importlib.resources import files

SPEC_VERSION = "0.1"
RECORD_TYPES = (
    "source",
    "document",
    "version",
    "edge",
    "event",
    "person",
    "decision",
    "tombstone",
)


@cache
def load(file: str) -> dict:
    """Return a schema by its file name, such as `version.schema.json`."""
    return json.loads(files(__name__).joinpath(file).read_text(encoding="utf-8"))


@cache
def context() -> bytes:
    """Return the bytes of `context.jsonld`."""
    return files(__name__).joinpath("context.jsonld").read_bytes()
