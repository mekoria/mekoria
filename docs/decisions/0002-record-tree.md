---
status: accepted
date: 2026-12-19
---

# One Merkle tree over every record, in place of a hash chain

Mekoria has to show which version of a document was sent, and why. A reader
must therefore be able to notice a change to any record that answers this. The
first draft of the spec linked Events and Tombstones in a hash chain, and the
other six record types were outside it. Someone with a copy of an export could
do any of the following and write its checksums again. A reader who knew the
right chain hash still got the result `valid`:

- replace the file that was sent with another one
- rewrite the reason of a Decision, or remove the Decision
- remove an Edge
- change the name of the person who sent the file

Each cell now has one Merkle tree over the records of all eight types. It is the
tree that [RFC 9162](https://www.rfc-editor.org/rfc/rfc9162#section-2.1) defines
for Certificate Transparency, with SHA-512.
[Section 3.5 of the spec](../../spec/spec.md#35-the-record-tree) defines it. A
change to any record changes the root of the tree.

A cell never rewrites a record, so a cell that started with the chain would have
to keep both forms. We made the change before the first real cell.

## Considered options

The first column is an estimate for a full export of an invented cell with
1,000,000 Versions, 1,000,000 Events and 575,000 other records. It counts the
records and, for a chain, the file with its hashes. The second column is what an
export needs to show that one record is in a cell of 1,000,000 records.

| | Records and hashes | Hashes to show one record |
|---|---|---|
| The first draft's chain | 1.69 GB | up to 150 MB, for an Event or a Tombstone only |
| A chain over more records | 1.86 GB | up to 150 MB |
| A chain over every record | 2.28 GB | up to 150 MB |
| **The tree** | 1.55 GB | up to 4 KB, or 10 KB for a Version |

**A chain over more records.** Decisions would join the chain, and each Event,
Decision and Tombstone would carry the digest of the record it names. An Edge
that no other record names and the name of a sender stay unprotected.

**A chain over every record.** It covers as much as the tree. A reader of one
record needs the digest of each later one.

**The tree.** An Event no longer holds the hash of the one before, and the file
of hashes in a full export is empty. To show one record, an export needs at most
25 hashes. An export that holds a Version also holds its Document and its Source,
and needs at most 59.

## Consequences

- A reader still needs the right root from somewhere other than the export.
  Whoever can rewrite every record can also compute a new root. The chain had
  the same limit. A
  [checkpoint](../../spec/spec.md#36-checkpoints) is the form in which a reader
  keeps a root.
- A filtered export shows how many records of any type it left out, and where
  they are. The chain showed this for Events and Tombstones only.
- The positions of the records have no gaps, so a store has to number records in
  the transaction that writes them. The hashes can be computed later or in
  parallel. With the chain, each record waited for the hash of the one before.
- The tree shows that a record was written. It does not show that the record's
  labels or content are still the same, because later records change these.
- Exports made with the package `0.1.0a1` follow the first draft and do not
  conform to the spec.
