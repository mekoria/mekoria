# mekoria

The Mekoria open format as code: models for each record type, validators,
export reading and writing, a connector SDK and a command-line tool.

**Status:** pre-release. `mekoria validate` and the models work. Export reading
and writing, the connector SDK, `mekoria inspect` and `mekoria schema` are not
implemented yet.

## Validate an export

```sh
mekoria validate path/to/export
```

This makes the checks that section 8 of the
[spec](https://github.com/mekoria/mekoria/blob/main/spec/spec.md) names. If you
have several exports of one cell, give them all in one command, so that each is
checked against the others.

| Result | Exit status | Meaning |
|---|---|---|
| `valid` | 0 | Every check was made, and none failed. |
| `invalid` | 1 | At least one check failed. |
| none | 2 | There is no result: for example, the path is not a directory, or the export follows another version of the spec. |
| `incomplete` | 3 | No check failed, and some were not made, for example because an earlier export is missing. |

- `--json` prints the report as JSON, and `--all` prints every finding.
- `--head EXPORT_ID=HASH` gives the cell's chain hash at the time of an export,
  if you have it from somewhere else. The validator compares it with the export.

The validator reads only files inside the directories you give it, does not
follow symbolic links, and opens no network connection.

From Python:

```python
from mekoria.validate import validate

report = validate(["path/to/export"])
print(report.result)
for finding in report.failed:
    print(finding.name, finding.where, finding.message)
```

## Read and make records

`mekoria.models` has a [Pydantic](https://docs.pydantic.dev) model for each of
the eight record types. `read_record` takes one line of a records file:

```python
from pathlib import Path

from mekoria.models import read_record

records = Path("path/to/export/data/records")
with open(records / "version.jsonl", "rb") as lines:
    for line in lines:
        version = read_record(line)
        print(version.filename, version.content.kind, version.labels.custom)
```

- A model raises a `ValueError` for a record that its schema rejects, or that
  breaks a rule of the spec for one record, such as how its `id` is made. The
  rules that compare records need `mekoria validate`.
- Read JSON with `read_record` or a model's `model_validate_json`. A Pydantic
  `TypeAdapter`, or your own model with a record as a field, does not see that an
  object has two members with the same name, which the spec forbids.
- `Record` can be the type hint of a field in your own Pydantic model. The field
  takes records, not dicts: make them with `record_from_dict`.
- Timestamps, identifiers and digests are strings. A record that is read and
  written again with `to_json()` has the same hash.
- `chain_hash()` of an Event or a Tombstone gives the `prev_hash` of the next
  one.
- Records cannot be changed. `model_copy(update={...})` makes a changed copy and
  checks it. Pydantic's `model_construct` makes a record without any check.
- A field that a record does not have is `None`.
- Two records are equal if they have the same canonical JSON.
- `mekoria.ids` makes the identifiers of section 3.1 of the spec:
  `source_id(cell_id, kind, account)`, `document_id(source_id, native_id)`,
  `version_id(document_id, native_id)`, `person_id`, `event_id`, `edge_id` and
  `tombstone_id` for the records that software makes, and `uuid7()` for those
  that a person makes.
- `mekoria.values.timestamp(time.time_ns())` writes a timestamp in UTC, and
  `timestamp(nanoseconds, 540)` one with the offset `+09:00`. It keeps every
  nanosecond.

## Development

```sh
uv sync
uv run ruff check
uv run ruff format --check
uv run ty check
uv run pytest
```

Requires Python 3.11 or later.

## License

Apache License 2.0.
