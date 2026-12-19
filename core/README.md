# core

The store of one Mekoria cell. It keeps the cell's records in PostgreSQL, and
writes them as exports, as version 0.1 of the [spec](../spec/) describes both.

**Status:** the store keeps no content yet. A Version has the digest of its file,
and the exports hold records only. The store cannot filter an export. There is no
way yet to change the tables of an older version of this package: make a new store
then. The triage core, the policy checks and the verification of update signatures
are not implemented.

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
  its `recorded_at`.
- `export` writes what is new into a new directory under the one that you give. The
  first export there is a full one. Each later one has the records since the one
  before, so keep all of them there. If some are gone, give another directory: a new
  series starts there, with all the records. Check the exports with
  `mekoria validate`.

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
  does not come before it, or one of the wrong type.
- **An export has every record up to its time.** Each later record gets a later
  `recorded_at`, also if other programs write while the export is made. The store
  continues only a series whose last export it wrote itself. So after the database
  is restored from a backup, it refuses a directory whose last export is newer than
  the backup.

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
another one.

```sh
cd core
uv sync
uv run ruff check
uv run ruff format --check
uv run ty check
uv run pytest
```
