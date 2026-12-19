# Spec changelog

Changes to the Mekoria open format, by spec version. Software releases have
their own release notes.

## v0.1

The first published version, with the tag `spec-v0.1`. It defines:

- **Records.** Eight types, each with a JSON Schema: Source, Document, Version,
  Edge, Event, Person, Decision and Tombstone. Records are I-JSON (RFC 7493).
  The spec gives the fields that every record has, the rules for identifiers,
  timestamps and digests, and the labels `confidentiality`, `retention` and
  `hold`.
- **Changes to a record.** A record is never rewritten. A `relabeled` Event
  changes its labels, an `embedded` Event says that the cell copied a Version's
  bytes later, and a Tombstone says that they were destroyed on purpose.
- **The record tree.** One Merkle tree over every record of a cell, built as in
  RFC 9162 with SHA-512. A checkpoint is the size and the root of the tree at
  one time. A reader can keep one and check exports against it.
- **PROV.** A JSON-LD context and a vocabulary that map records to W3C PROV.
- **The export.** A BagIt bag with the records, the hashes that a reader needs to
  check the record tree, and optionally the content. An export can be full or
  incremental, and a filter can leave records out.
- **The content.** An OCFL 1.1 storage root in the export, with one object for
  each Document that has an embedded Version, and what the records require of a
  cell's own encrypted store.
- **Validation.** A name for each check that a validator makes, the results
  *valid*, *invalid* and *incomplete*, and what a valid export does not show.
- **Examples.** One record of each type, and the golden bag, a whole export with
  content.

It does not specify encryption, and `spec.md` ends with a list of open
questions.

### Changes since the package 0.1.0a1

The package `0.1.0a1` follows an earlier draft. Its records and exports do not
conform to v0.1.

- The record tree replaces a hash chain that covered only Events and Tombstones.
  Every record has the new field `seq`. Every record also has a `salt`, which only
  those two types had. `prev_hash` is gone, `data/tree.jsonl` replaces
  `data/chain.jsonl`, and `tree` replaces `chain` in `manifest.json`.
- Checkpoints are new.
- The `embedded` Event is new.
- The `id` of an Edge that a rule decided is made from the name of the rule too.
- A record names only records that come before it, and a manifest's `actor_id` is
  a Person that the cell wrote before the export.
- The spec says what `occurred_at` is when the source gives no time.
- A Tombstone needs a target whose content the cell had embedded, and a Version
  has at most one Tombstone for each `method`. Under a retention policy, the
  Tombstone's `occurred_at` is not earlier than `delete_after`. The draft
  compared only `recorded_at`.
- An access entry has a `person_id` only if its `principal_kind` is `user`.
- A file name cannot be a Windows device name with spaces before its `.`, such as
  `nul .txt`. A timestamp cannot have the year `0000`.
- In the JSON-LD context, an Edge is a `prov:Derivation` only if its `relation`
  is `derived_from`.
- The checks whose names start with `tree-`, `cell-tree` and `cell-checkpoint`
  replace those of the hash chain and `cell-record-kept`. `reference-order`,
  `embed-target` and `tombstone-target` are new.
