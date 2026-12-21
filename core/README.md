# core

The store of one Mekoria cell. It keeps the cell's records in PostgreSQL and the
content of files in an encrypted directory. It writes both as exports, as version
0.2 of the [spec](../spec/) describes them.

**Status:** the store works on one computer with Linux or macOS, with the content on
a local disk. It cannot filter an export. There is no way yet to change the tables
of an older version of this package: make a new store then. The triage core, the
policy checks and the verification of update signatures are not implemented.

## Use

Two roles of PostgreSQL take part. The owner owns the database and the tables, and
is used only to make them. The app adds and reads records. Make both roles and the
database first, such as with these statements:

```sql
CREATE ROLE owner LOGIN;
CREATE ROLE app LOGIN;
CREATE DATABASE mekoria OWNER owner TEMPLATE template0 ENCODING 'UTF8' LOCALE 'C';
REVOKE CONNECT ON DATABASE mekoria FROM PUBLIC;
GRANT CONNECT ON DATABASE mekoria TO app;
```

`create_store` then makes the tables, once:

```python
from mekoria.sdk.fs import FsConnector
from mekoria_core import Store, create_store

create_store("dbname=mekoria user=owner", app_role="app")

with Store("dbname=mekoria user=app") as store:
    result = store.run(FsConnector("path/to/folder", account="sales-share"))
    print(result.written, result.skipped)
    for record in store.records():
        print(record.seq, record.type, record.id)
    export = store.export("path/to/exports")
    print(export.path if export else "nothing is new")
```

- `run` takes any connector that is written with the SDK of the
  [`mekoria` package](../python/). It writes only what the cell does not have.
- `append` writes records that do not come from a connector, such as a Decision.
  It takes a `Draft` for each one, and gives the record its `seq`, its `salt` and
  its `recorded_at`. To take back a wrong claim, such as an Edge that a rule wrote by
  mistake, append a `relabeled` Event that sets the label `withdrawn` on it.
- `export` writes what is new into a new directory under the one that you give. The
  first export there is a full one. Each later one has the records since the one
  before, so keep all of them there. If some are gone, give another directory: a new
  series starts there, with all the records. Check the exports with
  `mekoria validate`.
- If one of these calls ends with `KeyboardInterrupt`, as after Ctrl-C in a notebook,
  it has closed the store, so open a new one. The call can have done its work before
  that. Make `run` and `export` again as before. If `export` then says that another run
  works on the directory, and none does, call it once more: Python can keep the lock
  of the first call as long as it keeps its error. Give `append` the same drafts
  again, and it leaves out those that the cell has. Do not make them again with new
  ids, as `uuid7()` gives: each would be another record.
- To stop a call after a timeout, close the store: from another thread, or in a
  handler of a signal such as `SIGALRM`. The call ends with
  `psycopg.OperationalError` when it next needs the database, or it has done its
  work. Make it again as after Ctrl-C. Closing the store does not end two other waits:
  for the source of a connector or of a content, which needs a timeout of its own, and
  in a store with content, for another store to finish its work. Do not raise an error
  like `TimeoutError` in the handler, because the store can then keep a lock.

### Content

The store in the example above keeps the digest of each file, and not the file. To
keep the content of some files too, give the store two directories, and tell `run`
which versions to copy:

```python
with Store(
    "dbname=mekoria user=app", content="path/to/content", keys="path/to/keys"
) as store:
    connector = FsConnector("path/to/folder", account="sales-share")
    store.run(connector, keeps=lambda found: found.filename.endswith(".pdf"))
    store.export("path/to/exports-with-content")
```

- `content` is the directory of the encrypted files, and `keys` is that of the
  master key. The store makes both the first time. From then on, every store that
  writes to the cell needs them.
- `embed` copies the content of a Version later, if the source still has the same
  bytes.
- `read_content` returns the bytes of a content.
- `destroy` destroys the content of Versions, and writes their Tombstones. It takes
  the Person who asked for it, and a `Policy`: a deletion request, or the retention
  policy that a label of the Version names. It refuses a Version with a hold, and one
  whose Document has a hold. With a retention policy, it also refuses a Version whose
  retention is not over. A deletion request does not wait for that. The `occurred_at`
  of each Tombstone is the time when `destroy` checked the holds and the retention,
  and its `recorded_at` is the time when the Tombstone was written. `destroy`
  destroys all the contents that you name, or none. If it says that one of them was
  destroyed before, the others can still be there: call it again without that
  Version. Do this too when you make a call again that Ctrl-C stopped.
- An export of a store with content has the files as they were, not encrypted. All
  the exports in one directory have the content, or none has.

### The directories and their backup

Nobody can read the content without the master key, also not we. It is a file of 32
bytes in the directory `keys`. `destroy` makes a new master key and destroys the
old one, because older backups of the database still have the key of the destroyed
content. [Decision 0005](../docs/decisions/0005-content-keys.md) has the reasons.

- **Leave `keys` out of every backup that keeps old files.** Whoever has an old
  master key and an old backup of the database can read what was destroyed since.
  On a Mac, `tmutil addexclusion path/to/keys` leaves it out of the backups of Time
  Machine.
- **Leave `keys` out of every snapshot of a disk too.** A snapshot has all the files
  of a volume, also those that a backup leaves out. Time Machine makes one about
  every hour and [keeps it for 24 hours](https://support.apple.com/102154), and the
  one of the last backup for longer. ZFS, btrfs and virtual machines have snapshots
  too. So put `keys` on a volume of its own that has none. On a Mac, exclude that
  whole volume from Time Machine with `sudo tmutil addexclusion -v /Volumes/name`, in
  a terminal that has Full Disk Access. Otherwise an old master key can be read until
  the last snapshot with it is gone.
- **Keep one copy of the master key in another place,** such as a password
  manager, and replace it after each `destroy`. The directory of the cell in `keys`
  then has one file. If it has more, a program was killed during a `destroy`.
  `SELECT master_key_id FROM mekoria.content_store` gives the name of the current
  one. The next write removes the others if that program had destroyed a content, and
  the next `destroy` does if it had not.
- **Keep both directories on an encrypted disk,** such as with FileVault or LUKS. A
  disk can still have the bytes of a file that was removed.
- **Back up the database and `content` together,** while no program writes to the
  cell. If the two do not fit, the store refuses to add a content to a Document
  whose object does not have the number of versions that the database has for it. If
  a program was killed while it added content, and the database has fewer records
  than the cell had before the last transaction of that program, the store refuses
  every write, because it cannot tell which files are right. If it has the same
  number, it looks as if that transaction had written nothing, and the next write
  removes the files that it added. `run` writes many records in several transactions.
- **Make a new backup after each `destroy`.** An older one has the keys of all the
  contents only under the old master key. `content/wrapped-keys` has a copy of them
  under the new one, but there is no command yet that puts it back.
- **Keep the exports with content.** They need no key, so they are a backup of
  everything. Protect them like the files themselves.
- **After a `destroy`, remove the exports that were written before.** They still have
  the file, and the store does not change them. Write a new series into another
  directory first: it has all the records, and only the content that is left. Then
  remove the whole old directory. An export that was killed leaves files in a hidden
  directory there, with a name such as `.mekoria-bbxuxoqp`.
- **Do not open a copy of the cell with the same `keys`.** A `destroy` in the copy
  would destroy the master key of the cell.

`content/ocfl` is an OCFL storage root whose digests are those of the encrypted
files. Any OCFL tool that knows its layout can check it for damage without the key.
Every file there is named `content`, so the names that the sources gave are not in
the clear. The `message` of each OCFL version is the id of its Version. The
directory of each object is named by the id of its Document. That id is made from
the id of the cell, which `cell.json` has, the account, and the id of the file in
its source, such as its path. So someone who can read `content` and guesses the
account and the path can see whether the cell keeps that file.

## What the store guarantees

- **Records stay as they are.** The role of the app can add a record, and has no
  permission to change or remove one. The same goes for the list of exports.
  `Store` does not open with a role that could: a superuser, the owner of the
  tables or of the database, a role that can create roles or reach the files or
  programs of the server, one with such a permission, or a member of one of these.
- **The order has no gap.** Records get the positions 0, 1, 2 and so on, also when
  several programs write at the same time or when a write fails. The database
  itself refuses a position whose predecessor is not there.
- **A record is written once.** A draft with an id that the cell has is left out,
  so reading a source again adds nothing.
- **A record follows the spec.** The store refuses a record that names one that
  does not come before it, or one of the wrong type. It also refuses a `relabeled`
  Event that gives a record a label which that record cannot have, such as a hold on
  a Person or `withdrawn` on a Version.
- **An export has every record that the cell had when it began.** A record that
  another program writes while the files are written is in the next export. The
  store continues only a series whose last export it wrote itself. So after the
  database is restored from a backup, it refuses a directory whose last export is
  newer than the backup.
- **Times are those of the clock.** A record and an export get the time of the
  computer's clock, also if it went back. `mekoria validate` then gives the note
  `time-order`, and the export is still valid. Several computers that write to one
  cell need clocks that agree, or the note appears for this reason too.
- **A content is there before its record.** The encrypted file is on the disk before
  the database commits the record. If a program is killed in between, the next one
  that writes removes the file.
- **Nobody can read a destroyed content from the store again,** also not with an
  older backup of the database, if no copy of the old master key is left. An export
  that was written before still has the content. If a program is killed while
  it destroys a content, either nothing was destroyed, or the next program that
  writes finishes the work and writes the Tombstone.
- **A destruction is refused if another key is damaged.** `destroy` encrypts the keys
  of all the other contents again, and cannot do that with a damaged one. Put this
  key back from a backup of the database, or destroy its content too.

The store checks a record before it adds it, and the database checks only the
position and the id. So let no other software use the role of the app. A row that
other software adds cannot be removed, and it can stop every later write. Let no
other role connect to the database either: it could hold the lock that a store
takes to write.

The owner of the tables can change a record. `export` refuses a new record that
does not have the hash that was saved with it. It does not notice a change if the
hash was changed too, or if the record is in an earlier export of the series.

One database holds one cell.

## Develop

The tests need the programs of PostgreSQL, such as `initdb`. They start a server
of their own in a temporary directory, with no network port, and do not touch
another one. One test checks the stored files with
[rocfl](https://github.com/pwinckles/rocfl), and is skipped if it is not installed.

```sh
cd core
uv sync
uv run ruff check
uv run ruff format --check
uv run ty check
uv run pytest
```
