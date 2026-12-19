# core

The store of one Mekoria cell. It keeps the cell's records in PostgreSQL, as
version 0.1 of the [spec](../spec/) describes them.

**Status:** only the records work. The store does not write exports yet, and it
keeps no content: a Version has the digest of its file. The triage core, the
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
```

- `run` takes any connector that is written with the SDK of the
  [`mekoria` package](../python/). It writes only what the cell does not have.
- `append` writes records that do not come from a connector, such as a Decision.
  It takes a `Draft` for each one, and gives the record its `seq`, its `salt` and
  its `recorded_at`.

## What the store guarantees

- **Records stay as they are.** The role of the app can add a record, and has no
  permission to change or remove one. `Store` does not open with a role that could:
  a superuser, the owner of the tables or of the database, a role that can create
  roles or reach the files or programs of the server, one with such a permission,
  or a member of one of these.
- **The order has no gap.** Records get the positions 0, 1, 2 and so on, also when
  several programs write at the same time or when a write fails. The database
  itself refuses a position whose predecessor is not there.
- **A record is written once.** A draft with an id that the cell has is left out,
  so reading a source again adds nothing.
- **A record follows the spec.** The store refuses a record that names one that
  does not come before it, or one of the wrong type.

The store checks a record before it adds it, and the database checks only the
position and the id. So let no other software use the role of the app. A row that
other software adds cannot be removed, and it can stop every later write. Let no
other role connect to the database either: it could hold the lock that a store
takes to write.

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
