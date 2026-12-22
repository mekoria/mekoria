---
status: accepted
date: 2026-12-22
---

# A cell goes on from its exports and the log in its content

A cell must survive the loss of its database, and a customer who leaves must be able
to go on without us. So the store can be made again from what the cell wrote itself.

`restore_store` makes the tables in an empty database, and fills them from a series of
exports. The records are the same, at the same positions, with the same hashes. So the
new store has the same record tree, and its next export fits the series.

An export does not have the encrypted files and their keys. For a cell that keeps
content, the restore also needs the directory of the content, or a copy of it, and the
master key. That directory is often newer than the last export. It can have a file that
no export knows, or lack the key of a content that the cell destroyed since. So it also
has, encrypted:

- a copy of every key, and
- a log of every record: one line for each transaction, with all the records that it
  added.

The store writes the files first, then the keys, then the line of the log, and then the
database commits. So whatever the log says is there. After the commit, a second line
says that the transaction ended. The restore takes the records that no export has from
the log, and puts them at their old positions. Each line has a checksum, so a damaged
one is noticed.

Each write first compares the end of the log with the database:

- If the last transaction has no second line, and the database has it, the store adds
  the line. If the new transaction has records, their line says the same: a transaction
  begins only after the one before it has ended.
- If the last transaction has no second line, and the database does not have it, the
  program was killed before the commit. The store removes what it left. While a
  destruction is not finished, that line can have the only Tombstone of a content whose
  key is gone. So the store first writes a new line with the same Tombstone, and of two
  lines that begin at the same position, the last one counts.
- If the database lacks any other transaction of the log, it is from an older backup.
  The store changes nothing, and refuses to write.

The first line of the copy of the keys has the id of the master key and the encrypted
key of the log. Each write compares it with the database too. If someone removed the
copy, or put back one from before a destruction, the store saves all the keys again.

## Considered options

**Only the records that belong to a content.** The first version of this decision had
them instead of the log: the record that embeds each content, its Tombstone, and the
records that these name. The restore wrote them again at new positions. A review showed
that this is not enough. If a hold was lifted after the last export, and the content was
destroyed then, the Tombstone came back and the Event that lifted the hold did not. No
export of that cell could be valid again. A label can also say that a record is
restricted or that a claim was withdrawn, and a cell without it shows too much. To tell
which records are needed, the store would have to know every rule of the spec that
compares two records. The log needs no such list.

**The log alone, with no exports.** The log has every record. But a cell with no
directory for content has no log, so the restore from exports would be needed too. And
the next export has to fit the series, whose exports the log does not know.

**A line of the log for each export.** The restored cell would then know the exports of
every series, and `exports_with` could name them all. The cell without content would
still not. And whoever got an export knows best whether it still exists.

**Go on from an older backup of the database.** A backup from before the last export
has free positions that the series has already used. The store would write other records
there, and the two would not fit. To add the missing records would need code that merges
the two. It would gain the cursors, the access lists with their maximum age, and the
list of the exports of every series. The next runs make the first two again. A backup
that has everything can go on without a restore. `export` tells the two apart if the
cell keeps no content, and the log does if it does.

**The archive of PostgreSQL's own log.** With a base backup and an archive of the
write-ahead log, a server can be brought back to any moment, with every table. A cell
can use that too. But it needs the same major version of PostgreSQL and someone who runs
the archive, and a customer who leaves has only exports.

**Make a new cell from the old records.** The ids of the Documents come from the id of
the cell, so they would all change, and so would the record tree. Nobody could compare
an old export with a new one.

**Restore the content from exports that have it.** The files in an export are in the
clear. The store would have to encrypt all of them again. And the customer would have
to keep a second copy of every file, not encrypted, from which nothing can be
destroyed.

**An export after each write.** The directory of the content could then never be newer.
Each export is a directory of its own, and a series needs all of them.

**Only the records, if the master key or the content is lost.** The restore refuses
this today. The cell would have contents that it can neither read nor destroy, and the
store has no state for that. The exports still have the records.

## Consequences

- What the cell wrote after the last copy of `content` is lost, and if it has no
  `content`, what it wrote after the last export. A connector finds its Documents and
  Versions in the source again. A Decision or a label is gone, and with it a hold.
- A content that was destroyed after the last copy is there again. So each destruction
  needs a new backup after it.
- A destruction makes older copies of the content useless: their keys are encrypted
  with the master key that it destroyed. So the copy and the kept master key have to be
  replaced together.
- A cell can write several series. The restored one goes on with the series that it was
  given, and does not know the exports of the others. If another series is newer than
  this one and than the log, its last records are lost, and their positions get other
  records. An export of that series and a new one are then `invalid` together. So the
  restore needs the series whose last export is the newest.
- Only one store can go on with a cell. The restore cannot see a second one. If two do,
  the log of one does not fit the exports or the database of the other, and the store
  and the restore refuse to mix them.
- If the program was killed between the commit and the second line, and nobody has
  written since, a database that lacks only this transaction is not refused. The store
  takes the transaction for one that was undone.
- The restore refuses a log with a damaged line that it needs, a damaged key of the log,
  and an object whose inventory is damaged or missing. If the key or the file of a
  content is damaged, only that content is unreadable, and if an object is gone, only
  the contents of its Document.
- The restore cannot tell a log that lacks its last lines from an older copy. So someone
  who can write to the directory can remove the last transactions, and nobody notices it
  if no export has them.
- Whoever has the key of the log and can write to the directory can add records that the
  cell never wrote. The restore takes them, because the log has no signature.
- The store does not notice an older `wrapped-keys.jsonl` in place of the current one,
  if no content was destroyed between the two. Each later copy then lacks the keys from
  between, until the next destruction writes all of them again.
- The cursors of the connectors and the access lists are not in the exports or in the
  log. The next run of each Source reads all of it, and a reader sees nothing of the
  Source before that run is complete. The maximum age of the lists is not there either,
  so whoever restores the cell gives it again.
- The key of the log is encrypted with the master key, and never changes. So someone
  who has an older master key and an older copy of the directory can read a newer log.
  That person could read the contents of that time, but not a content that was kept
  later.
- A cell that keeps content writes each record twice. In a run of 2,000 contents, the
  log got 640 bytes for each record. On a laptop, it added 4 ms to each transaction
  with records, because the disk has to have it before the commit.
