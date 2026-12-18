# mekoria

The Mekoria open format as code: models for each record type, validators,
export reading and writing, a connector SDK and a command-line tool.

**Status:** pre-release. `mekoria validate`, the models, the export reader and
the export writer work. The connector SDK, `mekoria inspect` and `mekoria schema`
are not implemented yet.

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

## Read an export

```python
from mekoria.export import ContentState, Export
from mekoria.models import Document, Version

export = Export("path/to/export")
print(export.manifest.created_at, export.manifest.scope.range)

documents = {document.id: document for document in export.records(Document)}
for version in export.records(Version):
    document = documents.get(version.document_id)
    state = export.content_state(version)
    print(document and document.native_id, version.filename, state)
    if state is ContentState.VERIFIED:
        data = export.read_content(version)
        print(len(data), "bytes at", export.content_path(version))
```

- `records()` gives every record, and `records(Version)` those of one type, as
  the models below. The files are read one line at a time.
- The reader checks each record alone and against the manifest, and raises an
  `ExportError` at the first line that breaks a rule. Only `chained()` checks the
  hash chain. Nothing in the reader checks the checksums of the bag, or compares
  one record with another in any other way: validate an export before you rely
  on it.
- It raises `LimitReached` at a line or a manifest that is over a limit, and
  `UnsupportedVersion` for an export of another version of the spec. Neither is
  an `ExportError`. `Export(path, Limits(...))` sets other limits.
- `content_state` gives the state that section 6.6 of the spec defines.
  `read_content` returns the bytes only if they are *verified*, and raises
  `ContentUnavailable` otherwise. It reads the whole content into memory. For a
  large one, ask `content_state` and then open `content_path`.
- An `Export` knows its own records only. A later export of the series can have a
  Tombstone for a Version of this one. Asking an export for the content of a
  Version that it does not hold raises a `ValueError`. So does a Version with the
  `id` of one that it holds and any other difference.
- `chained()` gives the Events and the Tombstones in the order of the hash chain,
  after it has checked `chain.jsonl`. If the chain breaks a rule, it raises an
  `ExportError` and gives no record. It keeps them all in memory: about 3 kB for
  a small record, and more for a larger one. `chained(only)` keeps and gives
  those for which the function `only` returns `True`, and each other record
  takes about 0.7 kB. `only` must return `True` or `False`. `destroyed()` gives
  the ids of the Versions that the export's Tombstones target.
- The labels of a record are those it was written with. A later `relabeled`
  Event can change them, and only a `Series` applies it.

### Read a series

A cell can send a full export, and later incremental ones with what it added. A
`Series` reads them as one:

```python
from mekoria.export import Series
from mekoria.models import Version

series = Series(["path/to/full", "path/to/incremental"])
for version in series.records(Version):
    labels = series.labels(version)
    print(version.filename, labels.confidentiality, series.content_state(version))
```

- Give the full export and every export after it, in any order. A gap in the
  series, or two exports that build on the same one, raise a `ValueError`. A
  `Series` cannot know that a later export exists, so it does not report one that
  you left out at the end.
- `labels` gives the effective labels of section 3.4 of the spec, as they are at
  the end of the last export you gave. The record itself does not change, so it
  keeps its hash. The first call checks the hash chain, which gives the order of
  the changes.
- `content_state` and `read_content` take a Tombstone in a later export into
  account. `content_path` does not.
- `series.exports` has the exports in order. Unlike an `Export` that you open
  yourself, each of them also raises an `ExportError` at a record that is not
  later than the export before.
- Three properties say where the next export starts. `cell_id` is the cell.
  `cut` is the `created_at` of the last export: the next one covers the records
  with a later `recorded_at`. `chain_head` is the `prev_hash` of the first Event
  or Tombstone after the series. `destroyed()` gives the ids of the Versions that
  a Tombstone of the series targets.
- As with one export, validate the series before you rely on it: `validate` takes
  all of the exports in one call.

## Write an export

`write_export` writes the records that you give it, and the content of their
embedded Versions, to a new directory:

```python
from pathlib import Path

from mekoria.export import Series, write_export

store = Path("path/to/content")


def content(version):
    return store / version.id


full = write_export(
    "path/to/full",
    records,
    cell_id=cell_id,
    created_at="2026-12-01T09:00:00+09:00",
    content=content,
)
write_export(
    "path/to/incremental",
    new_records,
    created_at="2026-12-08T09:00:00+09:00",
    content=content,
    previous=Series([full.path]),
)
```

- Give every record that the cell wrote up to `created_at`, in any order. With
  `previous`, give those that it wrote after the last export of that series. The
  next record that the cell writes needs a `recorded_at` later than `created_at`
  (section 3.5 of the spec).
- A full export needs `cell_id`. With `previous`, the cell is that of the series.
- `content` gives the bytes of a Version's content, or a `Path` (not a string)
  of a file that has them. It is not called for a Version whose content one of the records, a
  Tombstone, says was destroyed. The writer checks the digest. `content=None`
  writes an export of the records only.
- The writer makes `chain.jsonl`, the manifest, the OCFL objects and the
  checksums. It does not change a record: the `prev_hash` and the `salt` of an
  Event or a Tombstone are those it was made with.
- The writer validates the export, together with those of `previous`, before the
  export gets its name. It raises an `ExportError` and writes nothing if the
  export is not valid. `check=False` leaves this out, for example because the
  earlier exports are large: run `validate` later then. The writer still reads
  the Versions and Tombstones of the earlier exports if a Document gets a new
  embedded Version, but not their content.
- It never replaces anything: if there is something at the path, it raises a
  `FileExistsError`. The path cannot be inside an export of `previous`. While it
  works, the files are in a directory beside the path whose name starts with
  `.mekoria-`. If the process is killed, that directory can stay, and you can
  delete it.

### Leave records out

A filtered export leaves out records that its reader must not see, and it holds
no content (section 6.3 of the spec). Give a `RecordFilter` with a description
for the manifest and a function that says which records the export can hold:

```python
from mekoria.export import RecordFilter, write_export

public = RecordFilter(
    "records with a confidentiality of restricted",
    lambda record, labels: labels.confidentiality != "restricted",
)
write_export(
    "path/to/filtered",
    records,
    cell_id=cell_id,
    created_at="2026-12-01T09:00:00+09:00",
    content=None,
    filter=public,
)
```

- The function gets each record and its effective labels at `created_at`
  (section 3.4 of the spec). Decide on those and not on `record.labels`, which
  are the labels the record was written with: a `relabeled` Event can have
  changed them since.
- The function returns `True` or `False`. The writer raises a `TypeError` at
  another value, so that a mistake in the function does not disclose a record.
- An Event that the function keeps is held with all its fields. A `relabeled`
  Event that made a record restricted names that record and the new labels, so
  leave the Event out too if its reader must not learn of the record.
- Give the same records as for an export without a filter, those that the filter
  leaves out included. `chain.jsonl` gets an `omitted` line with the body digest
  of each Event and Tombstone that is left out, so a reader can still check the
  hash chain.
- Two rules of the spec come before the function's answer. A Version is left out
  if its Document is not in the series, and a Document if its Source is not. A
  `relabeled` Event or a Tombstone is held if its target is in the series, so the
  reader has the right labels of every record it holds and knows which content
  was destroyed. If such an Event or Tombstone has something to hide, the filter
  does not hide it.
- A record that an export left out stays out of its series. With `previous`, give
  only what the cell wrote after the last export, as without a filter.
- Every export of a series has a filter, or none has. The filter of each export
  is the one you give for it: the writer does not compare it with the earlier
  ones.
- The writer keeps all the records in memory, and it reads every record of the
  earlier exports for their ids, also with `check=False`.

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

## Errors

```python
from mekoria.errors import MekoriaError
from mekoria.export import Export

try:
    records = list(Export("path/to/export").records())
except MekoriaError as error:
    print(error)
```

- `mekoria.errors` has every error that the package defines: `ExportError`,
  `LimitReached`, `UnsupportedVersion`, `ContentUnavailable` and `NotIJson`. Each
  is a `MekoriaError`. `ExportError` and `NotIJson` are also a `ValueError`.
- The package also raises errors that are not a `MekoriaError`: a `TypeError` or
  a `ValueError` for an argument that a function cannot use, an `OSError` for a
  file that it cannot read or write, and Pydantic's `ValidationError`, which is
  a `ValueError`, for a record that a model rejects.

## Development

```sh
uv sync
uv run ruff check
uv run ruff format --check
uv run pytest
```

Requires Python 3.11 or later.

## License

Apache License 2.0.
