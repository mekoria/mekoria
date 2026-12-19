---
status: accepted
date: 2026-12-19
---

# The digest of a file is its plain SHA-512

Each Version has a `digest` of the file's bytes: SHA-512 with no key and no salt
([section 4.3 of the spec](../../spec/spec.md#43-version)). Anyone who can read
the record and has the file can therefore confirm that the cell had this file.
This is still so after the content is destroyed, because a Tombstone does not
remove the Version ([section 4.8](../../spec/spec.md#48-tombstone)).

That is what the digest is for. Mekoria has to show which version of a document
was sent. The person who received the file can check the answer with a standard
tool such as `sha512sum`, and needs no key from the company that gives it.

It also has a cost. Someone who can read the record and can guess the bytes of a
file can confirm the guess.

## Considered options

**A keyed hash, with one key for each cell.** Someone without the key cannot
confirm a guess. Nor can a reader of an export check the content against the
records. An export that holds the key has the same cost as the plain digest. If
the cell loses the key, the digest of a Version whose bytes it does not keep
shows nothing.

**A salt in each Version.** A reader needs the salt to check the file, so it has
to be in the record, and whoever reads the record can still confirm a guess. The
salt only hides that two Versions have the same bytes, and the cell needs this
to find duplicates.

**A key for each Version, deleted with the content.** After the destruction,
nobody could confirm a guess. Nobody could show which file was sent either,
although the Event and the Decision about it are still there. An export made
before the destruction has the key, and the cell cannot delete it there.

**The plain digest.** The BagIt manifest and the OCFL inventories of an export
have the same value for the same file, so a tool that knows neither Mekoria nor
its records can check it. This is what we chose.

## Consequences

- A deletion request destroys the content and not the digest. Whether the digest
  of a destroyed file is personal data is a legal question that the format does
  not answer.
- A file with few possible contents, such as a form with one field, can be found
  by trying each of them.
- A filtered export can leave out a Version. It then gives at most the hash of
  the record, which covers a random `salt` and cannot confirm a guess
  ([section 3.5](../../spec/spec.md#35-the-record-tree)).
- A cell can embed the bytes of a Version later, because the digest shows that
  they are the same ([0003](0003-embed-later.md)).
- Two cells that hold the same file have the same digest for it.
