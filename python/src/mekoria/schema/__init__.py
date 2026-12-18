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


_SUFFIX = ".schema.json"


def names() -> tuple[str, ...]:
    """Return the names of the schemas, such as `version`, in alphabetical order."""
    found = (file.name for file in files(__name__).iterdir())
    return tuple(
        sorted(name.removesuffix(_SUFFIX) for name in found if name.endswith(_SUFFIX))
    )


def read(name: str) -> bytes:
    """Return the bytes of a schema by its name, such as `version`.

    Raises ValueError if there is no schema with the name.
    """
    if name not in names():
        raise ValueError(f"there is no schema {name!r}, only {', '.join(names())}")
    return files(__name__).joinpath(name + _SUFFIX).read_bytes()


@cache
def load(file: str) -> dict:
    """Return a schema by its file name, such as `version.schema.json`."""
    return json.loads(files(__name__).joinpath(file).read_text(encoding="utf-8"))


@cache
def context() -> bytes:
    """Return the bytes of `context.jsonld`."""
    return files(__name__).joinpath("context.jsonld").read_bytes()
