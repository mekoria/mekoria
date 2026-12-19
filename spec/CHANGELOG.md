# Spec changelog

Changes to the Mekoria open format, by spec version. Software releases have
their own release notes.

## Unreleased

No spec version is published yet. The first is `spec-v0.1`. Drafted so far:

- The eight record types: Source, Document, Version, Edge, Event, Person,
  Decision and Tombstone, each with a JSON Schema.
- The fields every record carries, the identifier rules (UUID version 5 for
  records made by software, version 7 for records made by a person), the
  timestamp profile and the SHA-512 digest format.
- Records are I-JSON (RFC 7493), and every number in them is between −(2⁵³−1)
  and 2⁵³−1. The same holds for `manifest.json`, `tree.jsonl` and a checkpoint.
- The labels: `confidentiality` with four levels, `retention` with a policy
  name and an optional `delete_after` time, and `hold`, which blocks the
  destruction of content and is allowed on a Version or a Document. Consent
  has no defined label and goes in `x-consent`.
- The `relabeled` Event, which changes a record's labels without rewriting
  the record, and the rule for a record's effective labels.
- The `embedded` Event, which gives a Version that was first kept as a
  fingerprint or a reference an `embedded` pointer to the same bytes, and the
  rule for a Version's effective pointer.
- The record tree: one Merkle tree over every record of a cell, built as in
  RFC 9162 with SHA-512. Each record has its position in the tree, `seq`, which
  gives the order of the records, and a random `salt`, so its leaf hash cannot
  confirm a guess at the record.
- The checkpoint: the size and the root of a cell's record tree at one time,
  which a reader can keep and check exports against.
- An earlier draft, which the package `0.1.0a1` follows, had a hash chain over
  Events and Tombstones in place of the record tree. Records and exports of
  that draft do not conform to this one.
- The rules a Tombstone must meet: no hold on its target, and for a retention
  policy the policy's name and its `delete_after` time.
- A JSON-LD context and a vocabulary file that map records to W3C PROV. An Edge
  is a `prov:Derivation` only if its `relation` is `derived_from`.
- The export: a BagIt bag with `manifest.json`, one records file per type,
  `tree.jsonl` and an optional OCFL storage root. Its scope is a range (full
  or incremental), content included or omitted, and an optional filter.
- A series of exports, what each export of a series covers, and what a
  filter must keep. A filtered export holds records only, with no content.
- How a reader checks the record tree of an export, including one that leaves
  records out, and how a filtered export proves that a few records are in a
  cell.
- The content states that are not errors.
- The content: the OCFL 1.1 storage root in an export, with one object for
  each Document that has an embedded Version and one OCFL version for each
  embedded Version, and what the records require of a cell's own encrypted
  store. An embedded Version's pointer names the OCFL version as `v1`, `v2`
  and so on, with no leading zero, and its `path` is one file name that
  Linux, macOS, Windows and BagIt tools accept. It has no line separator and
  does not end in a space of any width. A version directory has a copy of the
  object's inventory only if the version is the last one that an export adds to
  the object, or is empty.
- Validation: a name for each check that a validator makes, the results
  *valid*, *invalid* and *incomplete*, the checks that two exports of one
  cell allow, the notes that are not errors, and what a valid export does not
  show.
- An export holds no symbolic links and no file that the layout does not
  give. In an unfiltered export, the `actor_id` of `manifest.json` names a
  Person in the series.
- Two incremental exports can build on the same export. They belong to two
  series that share their start.
- A Decision or an Edge that a connector reads from a source has a version 5
  identifier, also when a person stated the reason or decided the Edge.
- A Tombstone that a retention job writes has a version 5 identifier, and its
  `actor_id` names the Person responsible for the policy. A Tombstone for a
  deletion request has a version 7 identifier.
- A Decision's `occurred_at` is when the decision was made, or the latest time
  it can have been made.
- Timestamps are compared as instants, with every fractional digit. The
  copies of a timestamp in `bag-info.txt` and in an OCFL inventory have the
  same characters.
- The `uri` of a `referenced` pointer has only the characters that RFC 3986
  allows. The schema checks them with a pattern and not with `format`.
- The golden bag, a whole example export with content, in
  `examples/golden-bag/`.
