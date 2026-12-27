# mekoria

The Mekoria open format as code: models for each record type, validators,
export reading and writing, a connector SDK and a command-line tool.

**Status:** alpha. Everything described here works. The package follows version
0.2 of the [spec](https://github.com/mekoria/mekoria/tree/spec-v0.2/spec). The next
versions can still change the format and the API in ways that are not
compatible.

This version reads and writes exports of spec version 0.2 only. `0.1.0a1` and
`0.1.0a2` wrote exports of version 0.1: to validate or read one, install the version
that wrote it. A connector cannot continue a directory of such exports: run it on a
new directory.

## Install

```sh
pip install mekoria
```

This needs Python 3.11 or later.

## Validate an export

```sh
mekoria validate path/to/export
```

This makes the checks that section 8 of the
[spec](https://github.com/mekoria/mekoria/blob/spec-v0.2/spec/spec.md) names. A
**cell** is one Mekoria installation and the data it holds. If you have several
exports of one cell, give them all in one command, so that each is checked
against the others. With a filter, an export can have one hash for
several records, and it then cannot always be compared with another one: the
note `cell-not-compared` says where.

| Result | Exit status | Meaning |
|---|---|---|
| `valid` | 0 | Every check was made, and none failed. |
| `invalid` | 1 | At least one check failed. |
| none | 2 | There is no result: for example, the path is not a directory, the export follows another version of the spec, or the output cannot be written. |
| `incomplete` | 3 | No check failed, and some were not made, for example because an earlier export is missing. |

- `--json` prints the report as JSON, and `--all` prints every finding.
- A **run** in a message is a series of the exports you gave, in which each one
  builds on the one before. A full export with no later ones is a run too.
- `--checkpoint FILE` gives a checkpoint of the cell, if you have one from
  somewhere else than the exports. Repeat it for each file. A file can have up
  to 1 MiB.

The validator reads only files inside the directories you give it and the
checkpoint files, does not follow symbolic links in an export, and opens no
network connection.

### Check an export against a checkpoint

`valid` means that an export follows the spec and agrees with itself. It does not
mean that the records are those that the cell wrote: whoever changes a record can
also write every checksum and hash of the export again.

A checkpoint shows such a change. It is a JSON object of about 300 bytes (section
3.6 of the spec) with the number of records that the cell had written at one time
and the root hash of the tree over them. If someone changes one of those records,
removes one from the middle or adds one between them, the root of the export is
another one, and `validate` reports the failed check `tree-checkpoint`. If someone
removes the last records, the export covers fewer than the checkpoint does, and the
result is `incomplete`.

```sh
mekoria validate --checkpoint checkpoint.json path/to/export
```

- If you made the export, write its checkpoint to a file and send it to the reader
  in another way than the export:

  ```python
  import json

  from mekoria.export import Export

  checkpoint = Export("path/to/export").manifest.checkpoint()
  print(json.dumps(checkpoint.to_dict()))
  ```

- If you received the export, do not take the checkpoint from the export itself:
  the two always agree.
- A checkpoint can be older than the export. It then shows nothing about the
  records that the cell wrote after it, and the note `checkpoint-reach` says how
  many of the records it covers.
- The checkpoint is compared with each series you give, and a full export with no
  later ones is a series too. If the checkpoint covers more records than the last
  export of one of them, the roots cannot be compared there, and the result is
  `incomplete`, also if another series agrees with it. So give a new checkpoint
  with the newest export and those it builds on, without older full exports.
- The result is also `incomplete` if one hash of a filtered export is for records
  on both sides of the checkpoint's `size`.
- In an export with a filter, a record can be taken out and its hash put in its
  place, and a checkpoint does not show it.

From Python:

```python
from mekoria.validate import validate

report = validate(["path/to/export"])
print(report.result)
for finding in report.failed:
    print(finding.name, finding.where, finding.message)
```

`validate(paths, checkpoints=[...])` takes checkpoints as dicts, such as those
that `json.load` returns. `json.load` does not see that an object has two members
with the same name, which the spec forbids: it keeps the last one. The command
refuses such a file.

## Look at an export

```sh
mekoria inspect path/to/export
```

This prints the main parts of the manifest, the number of documents and versions
of each source, and the number of versions with each kind of content pointer:

```
/path/to/export
  export      01a22ee6-b000-7d86-8910-da1ef7180101
  cell        01a0f4c2-c400-75dc-8d3a-e7fc39d307e2
  created at  2026-12-01T09:00:00+09:00
  range       full
  content     included
  records     3 source, 6 document, 9 version, 3 edge, 8 event, 4 person, 3 decision, 1 tombstone
  tree size   37
  tree root   sha512:6ede55f8…

Sources:
  git "https://git.example.co.jp/sales/quote-tools.git": 1 document, 1 version
  m365_mail "tanaka@example.co.jp": 2 documents, 2 versions
  onedrive "sales@example.co.jp": 3 documents, 6 versions

Content pointers of the versions: 7 embedded, 1 referenced, 1 fingerprint
  Tombstones say that the content of 1 of them was destroyed.
```

- One export is read alone. Several are read as one series, so give the full
  export and every one after it, in any order. Without the earlier exports, an
  incremental one can have documents and versions whose source is not known.
- `inspect` reads no content and does not check that the export is right:
  `validate` does. The line `records` has the numbers that the manifest gives.
  `inspect` reads only the files of the sources, documents, versions, events and
  tombstones.
- A version that was written as a fingerprint or a reference, and whose bytes the
  cell copied later, counts as embedded if one of the exports has the `embedded`
  event.
- A name longer than 100 characters is cut, with `...` after it.
- `--json` prints the whole manifests, the checkpoint that each export gives, the
  whole names and the counts as JSON.
- `tree size` is the number of records that the cell had written at the time of
  the export, and `tree root` is the root hash of the tree over them, both as the
  export gives them. For a filtered export, `left out` has the number of records
  that the filter left out, and its description.
- The exit status is 0, or 2 if the exports cannot be read or the output cannot
  be written.

## Get the schemas

`mekoria schema` prints the names of the JSON Schemas of the spec, and
`mekoria schema version` prints the one with that name. The schemas refer to each
other by file name, so a tool that uses one needs the others beside it:

```sh
mkdir schemas
for name in $(mekoria schema); do
  mekoria schema "$name" > "schemas/$name.schema.json"
done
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
  the models below. The files are read one line at a time. The order in which the
  records come has no meaning: `seq` gives the order in which the cell wrote them.
- The reader checks each record alone and against the manifest, and raises an
  `ExportError` at the first line that breaks a rule. It does not check the
  checksums of the bag or the record tree, or compare one record with another:
  validate an export before you rely on it.
- It raises `LimitReached` at a line or a manifest that is over a limit, and
  `UnsupportedVersion` for an export of another version of the spec. Neither is
  an `ExportError`. `Export(path, Limits(...))` sets other limits.
- `content_state` gives the state that section 6.6 of the spec defines.
  `read_content` returns the bytes only if they are *verified*, and raises
  `ContentUnavailable` otherwise. It reads the whole content into memory. For a
  large one, ask `content_state` and then open `content_path`.
- `version.content` is the pointer that the Version was written with. A cell can
  copy the bytes later, and an `embedded` Event then has another pointer.
  `pointer(version)` gives the effective one of section 4.3 of the spec, and
  `content_state`, `content_path` and `read_content` use it. A pointer does not say
  where the file is: these three read the inventory of the Document's OCFL object,
  and raise an `ExportError` if it is not JSON.
- An `Export` knows its own records only. A later export of the series can have a
  Tombstone or an `embedded` Event for a Version of this one. Asking an export for
  the content of a Version that it does not hold raises a `ValueError`. So does a
  Version with the `id` of one that it holds and any other difference.
- `destroyed()` gives the ids of the Versions that the export's Tombstones target.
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
  keeps its hash. The first call reads the Events, whose `seq` gives the order of
  the changes.
- If `series.labels(record).withdrawn` is `True`, the claim of that Edge, Decision
  or Event is wrong. `records()` gives the record all the same. Do not use it for an
  answer or for another claim, and if you show it, say that it is withdrawn.
- `pointer`, `content_state`, `content_path` and `read_content` take an `embedded`
  Event in a later export into account, and the bytes are then in that export.
- `content_state` and `read_content` take a Tombstone in a later export into
  account. `content_path` does not.
- `series.exports` has the exports in order.
- Two properties say where the next export starts. `cell_id` is the cell, and
  `next_seq` is the `seq` of the first record after the series. `destroyed()` gives
  the ids of the Versions that a Tombstone of the series targets.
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

- Give every record that the cell had written when it began the export, in any
  order. With `previous`, give those that it wrote after the last export of that
  series.
- The `seq` of the records are 0, 1, 2 and so on, in the order in which the cell
  wrote them, with no gap. With `previous`, they start at `previous.next_seq`.
- `created_at` is what the clock of the cell said when the cell began the export.
  Read the clock when you choose the records, and write no record in between.
  Otherwise `validate` can give `time-order` notes on a correct export. The writer
  does not compare `created_at` with the times of the records or of `previous`,
  because a clock can step back: only `seq` gives the order (section 3.5 of the
  spec).
- A full export needs `cell_id`. With `previous`, the cell is that of the series.
- `content` gives the bytes of a Version's content, a `Path` (not a string) of a
  file that has them, or an open binary file, which the writer reads to its end
  and closes. The writer checks the digest. `content=None` writes an export of the
  records only.
- `content` is called for each Version that the records embed. That is a Version
  of the records with an `embedded` pointer, and the target of an `embedded`
  Event of the records, which can be a Version of `previous`. It is not called
  for a Version whose content one of the records, a Tombstone, says was
  destroyed.
- The writer makes the manifest with the root of the record tree, `tree.jsonl`,
  the OCFL objects and the checksums. It does not change a record: its `seq` and
  its `salt` are those it was made with.
- The writer validates the export, together with those of `previous`, before the
  export gets its name. It raises an `ExportError` and writes nothing if the
  export is not valid. This keeps every record of all these exports in memory,
  about 3 kB for a short one.
- `check=False` leaves this out, for example because the earlier exports are
  large: run `validate` later then. The writer still reads every record of the
  last export of `previous`, because their hashes are a part of the tree. If an
  `embedded` Event targets a Version of `previous`, it reads the Versions of every
  earlier export. For each Document with a new embedded Version, it reads the
  inventory in the last export that has one. It raises an `ExportError` if that
  inventory is missing, does not have its digest, or is not the same as the copy
  that the object's last version in that export has, for example because it is the
  inventory of another export. It does not read the content of the earlier exports,
  and it does not notice if one of them has lost the whole object. It then keeps
  about 300 bytes in memory for each record, about 11 kB more for each Version whose
  content it writes, and about 230 bytes for each record of the last export of
  `previous`.
- `limits=Limits(...)` writes, validates and opens the export with other limits. With
  `previous`, the limits are those of the series. A record over a limit raises a
  `LimitReached`, also with `check=False`, and nothing is written.
- It never replaces anything: if there is something at the path, it raises a
  `FileExistsError`. The path cannot be inside an export of `previous`. While it
  works, the files are in a directory beside the path whose name starts with
  `.mekoria-`. If the process is killed, that directory can stay, and you can
  delete it.
- The writer flushes every file to the disk before the export gets its name, so a
  power loss does not leave a part of an export at the path. This takes time for
  each file, and an embedded Version needs about six. On Linux servers, an export
  of 2,000 small documents took 2 to 3 seconds, and less than 2 without the flush.
- If you keep the exports of a series in one directory, write each one inside
  `with series_in(directory) as series:`. This gives the series, or `None` if there
  is no export yet. It also keeps other writers that use it off the directory, and
  deletes what a killed one left.

### Leave records out

A filtered export leaves out records that its reader must not see (section 6.3 of
the spec). Give a `RecordFilter` with a description for the manifest and a function
that says which records the export can hold:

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
    content=content,
    filter=public,
)
```

- The export has the content of the Versions that it holds, and `content` is not
  called for a Version that the filter leaves out. With `content=None`, the export
  has the records only. The writer does not look into the content: if a file names
  something that the reader must not see, leave its Version out.
- The OCFL versions of a Document are numbered without a gap, so they do not show
  that the filter left out a Version. The `seq` of the records and `tree.jsonl` show
  how many records were left out, and where.
- The function gets each record and its effective labels at the time of the export
  (section 3.4 of the spec). Decide on those and not on `record.labels`, which
  are the labels the record was written with: a `relabeled` Event can have
  changed them since. A label that changes later does not take a record, or its
  content, out of an earlier export.
- The function returns `True` or `False`. The writer raises a `TypeError` at
  another value, so that a mistake in the function does not disclose a record.
- A record that the function keeps is held with all its fields, or not at all. An
  Event such as `approved` names its target, also if the target is left out. So leave
  the Event out too if its reader must not learn of the target.
- An Event with `recipients` is left out if one of these Persons is not in the
  series, whatever the function returns. The `id` of a Person is made from the email
  address, so a reader who has the `id` can test a guess at the address. If the
  function leaves out every Person, the export says of no file that it was sent: say
  so in the description. A `relabeled` or an `embedded` Event whose target is in the
  series is not under this rule. The rule does not look at the `actor_id` of an Event,
  and no rule looks at the `person_id` in the `access` of a Version. Leave out these
  records too if they must not name the Person.
- No rule looks at the `source_id` of a Person or an Event. The `id` of a Source is made
  from its account, so a reader can test a guess at the address of a mailbox whose
  Source you leave out. Leave out these Persons and Events too if they must not name it.
- An Edge or a Decision is left out if one of the records that it names is not in the
  series, whatever the function returns. An Edge says how much two files have in
  common, and with the `id` of a Version, a reader can test a guess at the path of its
  file. If the function leaves out every Person, the export has no Edge and no Decision
  that names one.
- A `relabeled` Event or a Tombstone is left out if its target is not in the series,
  whatever the function returns.
- Give the same records as for an export without a filter, those that the filter
  leaves out included. `tree.jsonl` gets the hashes of those, alone or with their
  neighbours, so a reader can still compute the root of the record tree.
- Two rules of the spec come before the function's answer. A Version is left out
  if its Document is not in the series, a Document if its Source is not, and an
  `embedded` Event if its target is not. A `relabeled` or an `embedded` Event or
  a Tombstone is held if its target is in the series, so the reader has the right
  labels and the right pointer of every record it holds and knows which content
  was destroyed. If such an Event or Tombstone has something to hide, the filter
  does not hide it.
- The second rule also applies to content. If the cell embeds a Version of the
  series after an Event made it restricted, the next export has its bytes. If the
  reader must not get them, do not continue the series: write a full export, which
  starts a new one.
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
- Every record needs a `seq`, its place in the order in which the cell wrote its
  records, and a `salt`. Draw a new one for each record with
  `secrets.token_hex(32)`: it keeps the hash of a record that is left out of an
  export from confirming a guess at the record.
- `leaf_hash()` gives the hash of a record in the cell's record tree (section 3.5
  of the spec).
- Records cannot be changed. `model_copy(update={...})` makes a changed copy and
  checks it. Pydantic's `model_construct` makes a record without any check.
- A field that a record does not have is `None`.
- Two records are equal if they have the same canonical JSON.
- `mekoria.ids` makes the identifiers of section 3.1 of the spec:
  `source_id(cell_id, kind, account)`, `document_id(source_id, native_id)`,
  `version_id(document_id, native_id)`, `person_id`, `event_id`, `edge_id` and
  `tombstone_id` for the records that software makes, and `uuid7()` for those
  that a person makes. `edge_id(cell_id, relation, subject_id, object_id, rule)`
  takes the name of the rule that decided the Edge. An `embedded` Event always
  has the id that `embedded_id(cell_id, target_id)` makes.
- `mekoria.values.timestamp(time.time_ns())` writes a timestamp in UTC, and
  `timestamp(nanoseconds, 540)` one with the offset `+09:00`. It keeps every
  nanosecond.

## Write a connector

A connector reads one account of a source system. Subclass `Connector`, and say
in `sync` what the source has:

```python
from mekoria.sdk import Connector, FoundVersion


class Wiki(Connector):
    kind = "wiki"
    name = "example-wiki"
    version = "0.1.0"

    def sync(self, cursor):
        # The wiki numbers its changes, and the cursor is the last number seen.
        changes = fetch_changes(self.account, after=cursor)
        found = [
            FoundVersion(
                document=change.page_id,
                version=str(change.revision),
                location=change.space,
                filename=change.title + ".html",
                occurred_at=change.saved_at,
                content=change.html.encode(),
            )
            for change in changes
        ]
        return found, max((change.number for change in changes), default=cursor)


result = Wiki("docs.example.com").run("path/to/exports")
print(result.export, result.skipped)
```

- `run` reads the source once. It writes what is new as an export in a new
  directory under the one you give. `result.export` is that export, or `None`
  if nothing is new. The first export is a full one, and each later one is
  incremental. The directory holds the exports of one cell: several accounts
  can share it.
- One run at a time works on a directory. A run holds a lock of the operating
  system on the file `.lock` in it, and another run raises a `BlockingIOError`
  meanwhile. If the process is killed, the system releases the lock, but not
  before every process that it made with fork has ended too. The file itself
  stays. The names in the directory that start with a dot are the run's own: do
  not change them. A run deletes the `.spool-` and `.mekoria-` directories that a
  killed run left.
- `run` makes the records: a Source for the account, a Document for each
  document and a Version for each version, with the identifiers of section 3.1
  of the spec, the next `seq` of the cell and a new `salt`. A connector makes no
  identifier, so reading the same thing twice cannot make two records.
- A version that the cell has is left out, whatever `sync` says of it, and only its
  new `events` are written. A change in the source is a new version, with a
  `version` that the document did not have.
- `content` is the bytes of the version, a `Path` of a file that has them, or a
  function that opens such a file or a pipe. It is read once, and only for a
  new version: `run` copies it into a directory beside the exports, which it
  deletes at the end, so a run needs twice the space of the new content.
- A version is left out of the run if reading its file raises an `OSError`, or
  if the size or the modification time of a regular file changes while it is
  read. `result.skipped` lists each such version with the error. The cursor is
  then not saved, so the next run gets the same cursor and tries again. A
  version that can never be read keeps the cursor where it is: leave it out in
  `sync` once you know that.
- `occurred_at` is a timestamp, which `mekoria.values.timestamp` makes.
- Give the versions of a document with the oldest one first. The Document gets the
  `occurred_at` of the first one that the cell gets, and keeps it.
- The content file in the export has the name `filename` if section 7.3 of the spec
  takes it: every system accepts it as a file name, and it is in Unicode
  Normalization Form C. Otherwise the file is called `content`. The Version's
  `filename` has the name in both cases.
- `cursor` is the one that `run` saved last for the account, or `None`. It is a
  JSON value, with lists and not tuples, and it is complete when `sync` returns.
  `run` saves it under `.cursors` in the directory after the export is written.
  A cursor only saves work: `run` leaves out what the cell has, so `sync` can
  return everything each time, and a cursor can go back a little to be safe.
  `run` gives `None` again if the saved cursor is of exports that are not in
  the directory.
- If a field of the source can give text that I-JSON forbids, such as a file
  name with bytes that are not UTF-8, encode every text from that field, before it
  goes into a `FoundVersion`. `mekoria.values.encode_text` takes the bytes of a text
  and does this as section 2 of the spec suggests.
- `run(directory, limits=Limits(...))` checks and reads the exports with other
  limits, the first one too. No record over the limits is written.
- If your connector reads files of the computer that it runs on, define
  `check_directory(directory)` too. It raises a `ValueError` if the directory is
  among those files. `run` calls it with the directory of the exports and with each
  export, and a store of
  [`mekoria-core`](https://github.com/mekoria/mekoria/tree/main/core) with its own
  directories, before they call `sync`. Otherwise each run would read what the runs
  before wrote.
- If the source says who can read a version, give that in `access`. A store of
  `mekoria-core` shows a document only by the list that the connector gave last. So
  give a version again when only its list changes. Or define `lists_of(documents)`,
  which returns the lists of now by the `document` of each version. The store calls it
  at the end of each run with all documents of the account. Return `None` for one that
  is gone, or whose list the source cannot say now. One that you leave out keeps its
  old list.
- A connector gives a person only in an event, so an entry of `access` cannot have a
  `person_id`. It cannot give an Edge or a Decision. `run` embeds each new version and
  writes no `embedded` Event.

If the source knows what people did with a version, give that in `events`:

```python
from mekoria.models import Identifier
from mekoria.sdk import FoundEvent, FoundPerson


def person(user):
    email = Identifier(scheme="email", value=user.email)
    return FoundPerson(name=user.name, identifiers=(email,))


def shared(share):
    return FoundEvent(
        action="shared_link",
        key=share.id,
        actor=person(share.owner),
        occurred_at=share.shared_at,
        recipients=tuple(person(user) for user in share.users),
    )
```

- With `events=tuple(shared(share) for share in change.shares)` in the `FoundVersion`,
  `run` writes an Event for each share. It also writes a Person for the owner and for
  each user, unless the cell already has that Person for this Source.
- `key` tells the events with one action about one version from each other. It is the
  same each time that the connector reads the source. The Event has the `id` that
  `mekoria.ids.event_id(source_id, action, f"{version_id}:{key}")` makes.
- If the source reports an event later, give the version again with it. `run` does not
  read the content again.
- The first identifier makes the `id` of the Person, character for character, so give
  the same one first each time.

`mekoria.sdk.fs` has an example, which reads the files under a folder with the
standard library only, and gives no events:

```python
from mekoria.sdk.fs import FsConnector

connector = FsConnector("path/to/folder", account="sales-share")
result = connector.run("path/to/exports")
print(result.export, result.skipped, connector.unreadable)
```

Each file is a Document, named by its path under the folder. Each state of a
file that a run sees is a Version, named by the file's modification time and
size. The connector does not follow symbolic links, and it writes nothing when a
file is deleted. A folder that it cannot list, and a file whose size and time
it cannot get, are left out and listed in `unreadable`. A file that it cannot
open, or that changes after it was listed, is in `result.skipped`. Its module says
how it encodes names.

The connector does not read who can open a file. If you keep the records in a store
of [`mekoria-core`](https://github.com/mekoria/mekoria/tree/main/core), say it for each
folder. Otherwise a reader of the store sees no file:

```python
from mekoria.models import AccessEntry

sales = (AccessEntry(principal_kind="group", principal="sales"),)
hr = (AccessEntry(principal_kind="group", principal="hr"),)
lists = {"/": sales, "/2026": sales, "/hr": hr}

connector = FsConnector("path/to/folder", account="sales-share", access=lists.get)
```

- `access` is a function that gets the path of a folder under the one that is read,
  such as `/hr`, and returns who can open the files in it. A list does not count for
  the folders below: the function gets the path of each of them too.
- If it returns `None`, as `lists.get` does for a folder that is not in `lists`,
  nobody sees the files. So a new folder is hidden until you add it.
- The path has the names as a person writes them, such as `/50%引き`. The records have
  `/50%25引き` there. It is in Unicode Normalization Form C, so write the paths in
  `lists` in this form too. Two folders whose paths are equal in this form get the
  same list. Nobody sees the files of a folder whose name is not Unicode.
- The store asks for the lists of all files at the end of each run, also for files that
  did not change. So a list that you correct counts from the end of the next run that
  does not fail.
- **A list counts for all Versions of a file:** also for those from before the list
  changed, and for those of an earlier file with the same path. So if you give a folder
  to more people, they also see what its files had before.
- Once a run has ended without an error, nobody sees a file that it did not find under
  its path. If the file was moved, readers see the new Document, by the list of the new
  folder. The records of the old one stay in the store and in the exports.
- If a run cannot list a folder, its files are hidden until a later run can. The same
  happens if the folder is empty because its disk is not mounted, and then
  `unreadable` does not name it.
- Each new Version also keeps the list of its folder in its record, and in the exports.
  No later run changes that.

The exports cannot be in the folder, nor the folder in the directory of the
exports: `run` raises a `ValueError`. It does not notice a copy of the exports in
the folder, a network share of them, or the exports of another cell, and reads those
files as new Documents. So keep them out of the folder too.

### Read sent mail

`mekoria.sdk.mail` reads the sent mail of one mailbox over IMAP, and records which
file went to whom outside the company. It is for Gmail and hosted mail servers. It
refuses Microsoft Exchange, also as a part of Microsoft 365. Exchange 2003 to 2019
leaves the recipients in Bcc out of what it gives over IMAP
([MS-OXCMAIL](https://learn.microsoft.com/en-us/openspecs/exchange_server_protocols/ms-oxcmail/9617e6c1-9267-41f6-98c9-3276d0e547cd),
note 10), and Microsoft does not say whether Microsoft 365 does so too. The connector
knows Exchange by its greeting. An administrator can change that text: then do not use
the connector.

```python
import imaplib
from datetime import date

from mekoria.sdk.mail import MailConnector


def log_in():
    connection = imaplib.IMAP4_SSL("imap.example.co.jp", timeout=60)
    connection.login("tanaka@example.co.jp", password)
    return connection


connector = MailConnector(
    "tanaka@example.co.jp",
    connect=log_in,
    inside=["example.co.jp"],
    since=date(2026, 1, 1),
    owner_name="田中 花子",
)
print(connector.survey())
```

No record is ever deleted. So look at what `survey` returns before the first run. It
reads the mailbox from `since` and writes nothing:

- `outside` has each domain that counts as outside. If one is of the company, add it
  to `inside`. Otherwise each colleague there is recorded as someone outside.
- `senders` has each address in From that is not the owner's. If one is, such as an
  alias, add it to the argument `senders`. Gmail can replace the address that a program
  wrote there with another one of the account.
- `files` has the digest of each file that is in 20 messages or more. Add those that
  say nothing, such as standard terms, to `leave_out`.
- `left_out` has the messages that a run would not record in full, with the reason.
- `images` is the number of images that the text of the messages shows. No run records
  or lists them, and a photo that was sent as a file can be one of them.

Then run it, until nothing is left:

```python
while True:
    result = connector.run("path/to/exports")
    print(result.export, connector.left_out)
    if not connector.has_more:
        break
```

- Each file in a message that the owner sent to someone outside is a Document with one
  Version. The Document is named by the Message-ID and the digest of the file, and the
  Version by the digest. The Version has a `sent_external` Event with the recipients
  outside, also those in Bcc if the copy in the folder names them.
- A copy can have lost its Bcc header, and nothing tells of it. If it names someone
  outside in To or Cc, the Event then lacks the recipients in Bcc. If it names only
  colleagues there, the message is neither recorded nor listed. Reports from 2010 and
  2011 say that Gmail keeps such a copy of what a program like Thunderbird sends
  through it ([1](https://bugzilla.mozilla.org/show_bug.cgi?id=589303),
  [2](https://bugzilla.mozilla.org/show_bug.cgi?id=693495)). In our test in December
  2026, a personal Gmail account kept the header, for one message from its web page and
  for one from Apple Mail. We have not tested Google Workspace, another program or
  another server. So before the first run, send a message with a recipient in To and one
  in Bcc from each program that the owner uses, and look for the `Bcc:` header in the
  copy.
- It records no message without a file, no subject, no text of a mail and no recipient
  inside. It also leaves out images that the text shows, signatures, keys, invitations
  and parts of the type `text/rfc822-headers`, which have the subject of another
  message.
- The owner of the mailbox is the actor of each Event, and the only one in the access
  list of each Version: a `user` with the text of `account`. In a shared mailbox, that
  is the address of the mailbox.
- `left_out` lists each message that can have taken a file outside and is not recorded
  in full, such as an encrypted one, one with a damaged header, or one that says that it
  had recipients in Bcc and does not name them. The next run does not read these
  messages again, so read the list after each run.
- If the folder has two copies of a message, the first one that is read gives the Event.
  A later copy with another recipient, such as one in Bcc, is in `left_out` if the same
  run read both. If an earlier run read the first one, nothing tells of the recipient.
- A run fetches about `max_bytes`, 256 MiB if you give no other number, and one
  message at least. If the connection is lost, or the server refuses to give a message,
  the run fails, and the next one starts where this one did.
- If you change `inside`, `senders`, `leave_out` or `since`, the next run reads the
  mail from `since` again. It records what was missing. It does not change an Event
  that the cell has, so a recipient who was missing there stays missing.
- It reads the folder that the server marks as the one for sent mail. If the server
  marks none or several, the run raises a `ValueError` with the names of the folders:
  give one or more of them in `folders`.
- It changes nothing on the server.
- A copy in the folder does not prove that the message left. A gateway can hold it,
  or it can come back. To take back such an Event, write a `relabeled` Event with the
  label `withdrawn`. If the records are in the store of
  [`mekoria-core`](https://github.com/mekoria/mekoria/tree/main/core), use its `take_back`
  instead. It also withdraws what else is wrong then.
- It does not see a link to a file, a file in an archive, a file that is written into
  the text with uuencode, or a message that the mail program did not copy to the folder.
  A forwarded message with a file is in `left_out`.
- The day of a message is that of its `Date:` line. If the clock of the sender was wrong
  and this day is before `since`, the message is not read and not listed.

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
uv run ty check
uv run pytest
```

Requires Python 3.11 or later.

## License

Apache License 2.0.
