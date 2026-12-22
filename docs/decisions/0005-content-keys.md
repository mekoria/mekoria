---
status: accepted
date: 2026-12-20
---

# A content is destroyed by changing the master key

The store of a cell encrypts each content that it keeps under a key of its own. A
Tombstone with the method `key_deleted` says that the cell destroyed this key and
every copy of it that the cell controls
([section 7.5 of the spec](../../spec/spec.md#75-the-cells-own-store)). The spec
leaves open what the cipher is and where the keys are.

The keys are in a table in PostgreSQL, next to the records. A record and the key of
its content are therefore written in one transaction. Each key in the table is
encrypted with a master key, which is in a file outside the database.

To destroy a content, the store does not only delete its row. An older backup of
the database still has the row, and so can the database's own log. The store makes
a new master key, encrypts all the other keys with it, and destroys the old master
key. The rows in every older copy of the table then give nothing.

The order of the steps matters, because the process can be killed between them:

1. In one transaction, the store deletes the row, encrypts the other keys with the
   new master key, and notes the Tombstone to write.
2. It puts the Tombstone into the log next to the content, and then saves a copy of the
   encrypted keys there.
3. It destroys the old master key.
4. In a second transaction, it writes the Tombstone and removes the note.

If the process is killed before step 1 is complete, nothing is destroyed. If it is
killed later, the next program that writes to the cell first does the steps that are
missing.

The stored bytes are encrypted with AES-256-GCM in chunks of 64 KiB. The text at
the top of [`sealing.py`](../../core/src/mekoria_core/sealing.py) describes the
file, byte by byte.

## Considered options

**Plain keys in the table.** Every backup of the database can read every content,
also one that was destroyed after the backup.

**Keys in the table, under one master key that never changes.** A destroyed key is
still in the older backups, and the master key that decrypts it still exists.

**A file for each key, outside the database.** To destroy a key is to remove its
file. But a key without a backup can be lost with the disk, and a backup has the
same problem as one of the table. The cell would have to find the key in every
backup.

**The [age](https://github.com/C2SP/C2SP/blob/main/age.md) format for the stored
bytes.** Other tools can read it, and ours is read only by this store. Its key for
each file has 128 bits, and ours has 256. On a laptop, its Python package `pyrage`
encrypted 430 MB per second, and AES-256-GCM about 4,000. A customer who leaves does
not need to read the stored bytes, because an export has the files as they were.

**A master key that changes with each destruction.** This is what we chose. One
small secret is outside the database, and the store can destroy it without a
search through the backups.

## Consequences

- Each destruction writes all the keys of the cell again. With 1,000,000 keys this
  took 10 to 15 seconds on a laptop, and other programs that write to the cell wait for
  it. So it is better to destroy many contents at once.
- If the master key is lost, nobody can read any stored content. The exports with
  content are not encrypted, so they are the only copy that does not need it.
- The rule is broken by any copy of an old master key. The directory of the master
  key must not be in a backup that keeps old files, or on a volume that has
  snapshots. A copy of the key has to be replaced after each destruction.
- The id of a master key is a hash of it. So the store notices a file with another key
  before it encrypts with it, and before it destroys the old one.
- The store overwrites the old master key before it removes the file. Many disks
  write the new bytes to another place, so the old ones can stay for a while. An
  encrypted disk makes them useless to someone who takes the disk.
- A backup of the database or of the content from before a destruction has all its
  keys under a master key that is gone. The copy of step 2 has them under the new
  one, except the key that was destroyed, and `restore_store` uses it
  ([0007](0007-restore.md)). So each destruction needs a new backup after it.
- The encrypted bytes of a destroyed content stay on the disk, and anyone can check
  their digests without a key. The store does not write `content_purged`, which
  would remove them.
- An export that was written before the destruction still has the content.
- The digest of the content stays in the records ([0004](0004-plain-digest.md)).
