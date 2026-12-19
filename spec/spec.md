# Mekoria spec v0.1

**Status:** published with the tag `spec-v0.1`. This document covers the records
(metadata), the export (BagIt), the content (OCFL) and how an export is
validated. Two kinds of encryption are not specified; see
[Not yet specified](#not-yet-specified). [CHANGELOG.md](CHANGELOG.md) lists what
each version changes.

The key words MUST, MUST NOT, SHOULD and MAY are used as in RFC 2119.

## 1. Overview

A **cell** is one Mekoria installation and the data it holds. A cell stores
two kinds of thing:

- **Records** describe documents, their versions, what people did with them
  and why. Records are JSON objects. This document defines them.
- **Content** is the bytes of files. Content is stored apart from records, and
  a record points to it.

There are eight record types. Six map to a term of
[W3C PROV](https://www.w3.org/TR/prov-o/). Source and Decision have no PROV
equivalent. Decision and Tombstone are the two types Mekoria adds for what no
existing standard records: the reason for a decision, and the deliberate
destruction of content.

| Record | PROV term | What it is |
|---|---|---|
| [Source](#41-source) | none | One account in one source system, read by one connector |
| [Document](#42-document) | `prov:Entity` | The logical thing that exists across versions |
| [Version](#43-version) | `prov:Entity` | One version of a Document |
| [Edge](#44-edge) | `prov:Derivation` if `derived_from`, otherwise none | A relation between two Versions |
| [Event](#45-event) | `prov:Activity` | Something a person did to a Document or Version, a change to a record's labels, or the copying of a Version's bytes after its record was written |
| [Person](#46-person) | `prov:Agent` | Someone who acts on, receives or can read documents |
| [Decision](#47-decision) | none | What was decided about a record, and why |
| [Tombstone](#48-tombstone) | `prov:Activity` | The deliberate destruction of a Version's content |

The files that define the format:

| File | Contents |
|---|---|
| [`schema/`](schema/) | One JSON Schema (draft 2020-12) per record type, `common.schema.json` for shared definitions, `record.schema.json`, which accepts any record, `manifest.schema.json` and `tree.schema.json` for the two export files of [section 6](#6-export), and `checkpoint.schema.json` for a checkpoint ([3.6](#36-checkpoints)) |
| [`context.jsonld`](context.jsonld) | A JSON-LD 1.1 context that maps record fields to PROV terms |
| [`vocab.ttl`](vocab.ttl) | The Mekoria classes and how they relate to PROV classes |
| [`examples/`](examples/) | One valid record of each type, in `export/` the manifest and tree file of an export that holds those records, and in `golden-bag/` a whole export with content |

A record conforms to this specification when it satisfies both its schema and
every rule in this document. The schemas cannot express every rule: they
check one record at a time, and some rules compare records. A record that a
schema accepts and this document forbids does not conform. Where a schema
rejects a record that this document allows, one of the two has a bug.

### 1.1 Terms

This list says where each term is defined. The definitions are in those
sections only. The record types and the files are in the tables above.

| Term | Section |
|---|---|
| cell, content, record | [1](#1-overview) |
| checkpoint | [3.6](#36-checkpoints) |
| connector | [4.1](#41-source) |
| content pointer, effective pointer, embedded Version, pointer record | [4.3](#43-version) |
| content state | [6.6](#66-content-states) |
| copy of an export, run, whole run | [8.1](#81-input-and-result) |
| cut point | [3.5](#35-the-record-tree) |
| effective labels, hold | [3.4](#34-labels) |
| evidence item | [4.4](#44-edge) |
| export | [6](#6-export) |
| filled and empty version | [7.3](#73-filled-and-empty-versions) |
| full, incremental and filtered export | [6.3](#63-scope) |
| position, record tree, root, leaf hash | [3.5](#35-the-record-tree) |
| series, in the series so far | [6.3](#63-scope) |
| validator | [8](#8-validation) |

## 2. Serialization

- A record is a JSON object encoded as UTF-8 with no byte order mark.
- A record MUST be an I-JSON message
  ([RFC 7493](https://www.rfc-editor.org/rfc/rfc7493)), with I-JSON's advice
  on numbers made a requirement:
  - No object has two members with the same name.
  - No string contains an unpaired surrogate or a Unicode noncharacter.
  - Every number has at most 17 significant digits, not counting zeros at the
    start and at the end. Its value as an IEEE 754 double is between −(2⁵³−1)
    and 2⁵³−1, however it is written, and is 0 only if the number is 0. Any
    other number can be given as a string.

  Two JSON parsers can read anything else differently, and would then compute
  different hashes for one record ([3.5](#35-the-record-tree)).
- These two rules also hold for `manifest.json` ([6.2](#62-manifestjson)), for
  each line of `tree.jsonl` ([6.4](#64-the-record-tree-in-an-export)) and for a
  checkpoint ([3.6](#36-checkpoints)).
- Records are stored as JSON Lines: one record per line.
- A record MUST NOT contain a field that its schema does not define. The only
  place for custom data is a label whose name starts with `x-`.
- Text taken from a source is kept exactly as the source gives it, apart
  from the encoding in the next rule. A writer MUST NOT normalize it: no
  Unicode normalization, no case folding, no rewriting of spelling variants.
  Normalization belongs to indexes built from the records.
- A source can give text that I-JSON forbids: a file system can give a name
  with an unpaired surrogate, for example. For each field of a source that
  can give such text, a connector MUST encode every text it takes from that
  field, not only the texts that I-JSON forbids, in a reversible way that it
  documents. One such way is to percent-encode each `%`, each byte that is
  not valid UTF-8 and each character that I-JSON forbids. An unpaired
  surrogate has no UTF-8 bytes, and this way takes the three bytes that the
  UTF-8 bit pattern gives it: `%ED%A0%80` for U+D800. Encoding only the texts
  that I-JSON forbids is not enough, because an encoded text could equal a
  real name such as `report%80.txt`. A connector MUST NOT replace the
  forbidden characters with U+FFFD or drop them: two source names would then
  become one, and identifiers are made from these names
  ([3.1](#31-identifiers)).
- A record is immutable. A cell never rewrites or deletes a record, and an
  `id` appears once in a cell. A change in the world is recorded as a new
  record: a new Version, Event, Edge, Decision or Tombstone. A change to a
  record's labels is recorded as a `relabeled` Event ([3.4](#34-labels)), and
  the later copying of a Version's bytes as an `embedded` Event
  ([4.3](#43-version)).

## 3. Fields every record carries

| Field | Type | Meaning |
|---|---|---|
| `id` | UUID | The record's identifier. See [3.1](#31-identifiers). |
| `type` | string | `source`, `document`, `version`, `edge`, `event`, `person`, `decision` or `tombstone` |
| `spec_version` | string | `"0.1"` |
| `cell_id` | UUID | The cell the record belongs to. A version 7 UUID chosen when the cell is created. |
| `occurred_at` | timestamp | When the thing the record describes happened or came to exist, as the source reports it, below |
| `recorded_at` | timestamp | When the cell wrote the record |
| `seq` | integer | The record's position in the cell's record tree, counted from 0. See [3.5](#35-the-record-tree). |
| `salt` | string | 64 lowercase hexadecimal characters of random data. See [3.5](#35-the-record-tree). |
| `labels` | object | See [3.4](#34-labels). May be empty. |

All nine are required.

A source often does not report when something came to exist. A writer that does
not know the time gives the latest time that it can be:

- for a Source, when the cell first connected to the account;
- for a Document, the `occurred_at` of the first Version of it that the cell
  writes;
- for a Person, the time of the item in which the connector first found the
  person, such as an email, or the time when it read a list of users;
- for an Edge, the later `occurred_at` of its two Versions;
- for a Decision, the time that [4.7](#47-decision) gives;
- for any other record, when the cell read it.

### 3.1 Identifiers

An identifier is a UUID in lowercase canonical form, such as
`3c751b80-182d-5bf6-9388-5d6b35d3b992`.

**Records made by software use UUID version 5**, so that reading the same
source twice produces the same identifiers and no duplicates. The name is a
UTF-8 string:

| Record | Namespace | Name |
|---|---|---|
| Source | `cell_id` | `source:` + `kind` + `:` + `account` |
| Document | its `source_id` | `document:` + `native_id` |
| Version | its `document_id` | `version:` + `native_id` |
| Event read from a source | its `source_id` | `event:` + `action` + `:` + a key the connector documents |
| Event whose `action` is `embedded` | `cell_id` | `event:embedded:` + `target_id` |
| Person read from a source | its `source_id` | `person:` + `scheme` + `:` + `value` of its first identifier |
| Edge decided by a rule | `cell_id` | `edge:` + `relation` + `:` + `subject_id` + `:` + `object_id` + `:` + the `rule` in `decided_by` |
| Tombstone written by a retention job | `cell_id` | `tombstone:` + `method` + `:` + `target_id` |

A Version's namespace is its Document, because source systems number versions
per file: two Documents in one Source can both have a version `2.0`.

An Event or Person read from a source MUST carry `source_id`, so that a reader
can recompute its identifier.

Any other record made by software uses `cell_id` as the namespace. Its name
starts with the record's `type` and a colon, and is the same on every run. It is
not a name that the table gives to another record with the namespace `cell_id`.

**Records made by a person use UUID version 7.** Examples: a Decision or an
Edge a person enters, and a Tombstone for a deletion request, also when
software carries the request out. A Decision or an Edge that a connector reads
from a source is made by software, also when a person stated the reason or
decided the Edge. A Tombstone that a retention job writes is made by software
too, although its `actor_id` names a Person ([4.8](#48-tombstone)). So is every
`embedded` Event, also when a person asked for the copy ([4.5](#45-event)).

### 3.2 Timestamps

A timestamp is an [RFC 3339](https://www.rfc-editor.org/rfc/rfc3339)
date-time, narrowed as follows:

- It has an uppercase `T` and a time zone, which is `Z` or a numeric offset:
  `2026-11-06T17:02:31+09:00`.
- It names a real date and time, in a year from `0001` to `9999`. `2026-02-30`
  is not a real date.
- Seconds run from `00` to `59`. A leap second is written as `59`.
- Fractional seconds are allowed, with at most nine digits.

A writer SHOULD keep the source's offset and not convert to UTC.

Wherever this document compares the times of two timestamps, such as when one
must not be earlier than another, it compares the instants they name, with
every fractional digit. `2026-11-06T17:00:00+09:00` and `2026-11-06T08:00:00Z` are
the same instant, and `2026-11-06T08:00:00.000000001Z` is later than both. A
reader whose date type keeps fewer than nine digits needs another way to
compare them.

The schemas check the shape and the ranges with a pattern, and the calendar
with `format: date-time`. JSON Schema validators ignore `format` unless told
to assert it, so a validator of this format MUST assert it or check the date
another way.

### 3.3 Digests

A digest is `sha512:` followed by 128 lowercase hexadecimal digits. SHA-512 is
the only algorithm in v0.1 and is used everywhere: content digests, the record
tree, OCFL inventories and BagIt manifests.

### 3.4 Labels

`labels` holds what policy acts on.

| Label | Values |
|---|---|
| `confidentiality` | `public`, `internal`, `confidential`, `restricted` |
| `retention` | An object, below |
| `hold` | An array of one or more distinct text values, below |
| `x-…` | Any value an I-JSON message allows ([2](#2-serialization)). A custom label's name is `x-` followed by lowercase letters, digits, hyphens or underscores, starting with a letter or digit: `x-project`. |

No other label names are allowed. v0.1 defines no consent label; a cell that
records consent uses `x-consent`.

**Retention.** The `retention` label names the retention policy that applies
to the record's content.

| Field | Required | Type | Meaning |
|---|---|---|---|
| `policy` | yes | text | The policy's name. The cell's operator chooses the names. |
| `delete_after` | no | timestamp | The content is kept until this time, and the policy calls for its destruction after it. Absent when the policy sets no such time. |

A Tombstone that destroys content under a retention policy cites this label;
see [4.8](#48-tombstone).

**Hold.** The `hold` label lists the holds on a record, each by a reference
the cell's operator chooses, such as the identifier of a legal matter. Only a
Version or a Document may have a `hold` label, in its `labels` or through a
`relabeled` Event. A hold on a Version covers that Version. A hold on a
Document covers every Version of the Document, including Versions written
after the hold was placed.

While a hold covers a Version, its content MUST NOT be destroyed, whatever
its `retention` label says and whoever asks; see [4.8](#48-tombstone). A hold
is placed, extended and released with `relabeled` Events. Releasing one of
two holds sets `hold` to the reference that remains; releasing the last one
unsets the label.

**Effective labels.** The `labels` field holds the labels a record had when
it was written. A `relabeled` Event ([4.5](#45-event)) changes them later
without rewriting the record. A record's effective labels at a position in the
record tree ([3.5](#35-the-record-tree)) are its `labels` with the `changes`
of every `relabeled` Event that targets it and has a `seq` lower than that
position, applied in the order of `seq`:

1. Remove each label named in `unset`.
2. Add each label in `set`, replacing a label of the same name.

A record's effective labels, with no position named, are those after the
cell's last record. Wherever this specification makes a rule depend on a
record's labels, it means the effective labels. A `relabeled` Event changes
the one record it targets: relabelling a Document does not change the labels
of its Versions.

### 3.5 The record tree

All the records of a cell, of every type, are the leaves of one Merkle tree,
the cell's **record tree**. It fixes the order in which the records were
written. Its **root** is one digest that covers every record. A reader who has
every record and knows the right root and number of records detects that a
record was changed, added or removed.

**Position.** `seq` is the record's position in the tree. The cell gives each
record it writes the next position, starting from 0. The records of a cell
that has written *n* of them have the positions 0 to *n* − 1, each once.

**Order.** One record comes before another if its `seq` is lower. A reader
MUST use `seq`, and not `recorded_at`, `occurred_at` or the place of a record
in a records file, wherever this specification says that one record comes
before another.

**References.** A record MUST name only records that come before it. A cell
therefore writes a Person before the first Event of that Person, and no record
names itself. [8.3](#83-checks-on-one-run) lists the fields that name a record.

**Hashes.** The tree is the one that
[RFC 9162](https://www.rfc-editor.org/rfc/rfc9162#section-2.1.1),
section 2.1.1, defines, with SHA-512 as its hash function. Its entries are the
records in the order of `seq`. The entry of a record is the UTF-8 bytes of the
whole record, serialized with the JSON Canonicalization Scheme
([RFC 8785](https://www.rfc-editor.org/rfc/rfc8785)). That gives every node of
the tree a hash:

- A record's **leaf hash** is the SHA-512 digest of the byte `0x00` followed by
  its entry. It is the hash of the node that covers this one position.
- A node that covers *n* positions, with *n* more than 1, has two children.
  The left one covers the first *k* of them, where *k* is the largest power of
  two that is smaller than *n*. The right one covers the rest. The node's hash
  is the SHA-512 digest of the byte `0x01`, the 64 bytes of the left child's
  hash and the 64 bytes of the right child's hash, in this order.
- The root is the hash of the node that covers every position. With one
  record, it is that record's leaf hash. With no record, it is the SHA-512
  digest of no bytes.

Wherever a hash is written down, it has the form of a digest
([3.3](#33-digests)). This is the tree of a cell with five records:

```
root             covers 0 to 4
├── node         covers 0 to 3
│   ├── node     covers 0 and 1
│   │   ├── record 0
│   │   └── record 1
│   └── node     covers 2 and 3
│       ├── record 2
│       └── record 3
└── record 4
```

**Salt.** `salt` encodes 32 bytes from a cryptographically secure random
generator, drawn anew for each record. The salt is part of the entry, so a
record's leaf hash cannot be found by guessing the record's other fields.
Without it, someone who holds a leaf hash could confirm a guess at a record
whose identifier and timestamps are predictable.

**Time.** `recorded_at` never decreases as `seq` rises: a record's
`recorded_at` MUST NOT be earlier than that of a record before it.

A cell's clock can step back. A cell therefore never writes a `recorded_at` on
a record, or a `created_at` on an export or a checkpoint, that is earlier than
the latest of those times it has already written. It writes that latest time
again instead. Three cases need a later time still:

- After a cell writes an export or a checkpoint, every `recorded_at` it writes
  is later than that `created_at`. The `created_at` is the **cut point**: a
  record is at or before it, or after it ([6.3](#63-scope)). In this
  document, a cell writes an export at its cut point. Copying the export's
  files can take longer, and what the cell does while it copies them is after
  the export.
- When a cell destroys content after it writes an export, the Tombstone's
  `occurred_at` is later than that export's `created_at`, also when the
  cell's clock gave the same time or an earlier one.
- A Tombstone's `recorded_at` is not earlier than its `occurred_at`. Under a
  retention policy, neither of the two is earlier than the `delete_after` of the
  label it cites ([4.8](#48-tombstone)).

This keeps every rule that compares two of these times.

### 3.6 Checkpoints

A **checkpoint** says what a cell's record tree was at one time. Someone who
keeps it apart from the cell's exports can check an export against it
([6.4](#64-the-record-tree-in-an-export)). It is one JSON object with five
fields, and its schema is `checkpoint.schema.json`:

| Field | Required | Type | Meaning |
|---|---|---|---|
| `spec_version` | yes | string | `"0.1"` |
| `cell_id` | yes | UUID | The cell whose record tree this is |
| `created_at` | yes | timestamp | When the cell made the checkpoint |
| `size` | yes | integer | The number of records the cell had written |
| `root` | yes | digest | The root of the record tree over those records |

```json
{
  "spec_version": "0.1",
  "cell_id": "01a0f4c2-c400-75dc-8d3a-e7fc39d307e2",
  "created_at": "2026-12-01T09:00:00+09:00",
  "size": 34,
  "root": "sha512:…"
}
```

Every export gives a checkpoint: the `spec_version`, `cell_id` and
`created_at` of its `manifest.json`, with the `size` and `root` of the
manifest's `tree` ([6.2](#62-manifestjson)). A cell MAY also make a checkpoint
without an export.

A checkpoint needs both the root and the size. The root alone does not fix the
number of records, because someone can present the hash of one record as the
hash of a node that covers several.

A checkpoint has about 300 bytes, however many records the cell has. It shows
the number of records and nothing else about them. v0.1 does not define how a
checkpoint is signed (open question 4).

## 4. Record types

Each table lists the fields a type adds to those in section 3. "Text" means a
string with at least one character.

### 4.1 Source

A Source is one account in one source system. A **connector** is the software
that reads a Source and writes what it finds as records.

| Field | Required | Type | Meaning |
|---|---|---|---|
| `kind` | yes | string | The source system. Known values: `m365_mail`, `onedrive`, `box`, `gmail`, `git`, `fs`. Other values matching `[a-z][a-z0-9_]*` are allowed. |
| `account` | yes | text | The account, mailbox, repository or root folder inside the source system |
| `connector` | yes | object | `name` and `version` of the connector that read the source when the record was written |

The `id` of a Source comes from the `cell_id`, the `kind` and the `account`
([3.1](#31-identifiers)), so a cell writes one record for each account.
`connector` therefore keeps its values when the connector is upgraded or
replaced, and v0.1 has no record that says so (open question 2).

### 4.2 Document

A Document belongs to one Source. The same file found in two Sources is two
Documents, which Edges between their Versions can link.

| Field | Required | Type | Meaning |
|---|---|---|---|
| `source_id` | yes | UUID | The Source the document lives in |
| `native_id` | yes | text | The source's own identifier for the document |

### 4.3 Version

| Field | Required | Type | Meaning |
|---|---|---|---|
| `document_id` | yes | UUID | The Document this is a version of |
| `native_id` | yes | text | The source's own identifier for the version. It need only be unique within the Document. |
| `location` | yes | text | Where the version sits in the source, such as a folder path or a mailbox folder |
| `filename` | no | text | The original filename, as the source gives it ([2](#2-serialization)) |
| `content` | yes | object | The content pointer that the Version was written with, below |
| `access` | no | array | Who can read the version in the source, below |

**Content pointer.** `kind` says which of three forms it is. Every form has a
`digest`, which is the digest of the plaintext bytes, with no key and no salt.
Anyone who has a file can therefore find out whether it is the one that a
Version was made from. So can someone who can guess the file's bytes.

| `kind` | Other fields | Use |
|---|---|---|
| `embedded` | `ocfl_object`, `version`, `path`, `digest` | The bytes are copied into the cell's OCFL store ([7](#7-content)). `ocfl_object` MUST be `urn:uuid:` + the Version's `document_id`. `version` is the OCFL version directory name, such as `v2`: `v` and a number with no leading zero. `path` is the file's logical path in that version: one file name that Linux, macOS, Windows and BagIt tools accept ([7.3](#73-filled-and-empty-versions)). |
| `referenced` | `uri`, `version_id`, `digest`, optional `path` | The bytes stay in a system the customer controls. For git: `uri` is the repository, `version_id` the commit and `path` the file. For a versioned bucket: `uri` is the object and `version_id` its version ID. |
| `fingerprint` | `digest` | The cell does not keep the bytes. |

A `uri` is a URI as [RFC 3986](https://www.rfc-editor.org/rfc/rfc3986)
defines it, so any other character, such as a Japanese one, is
percent-encoded. At least one character MUST follow the colon after the
scheme. The schema checks this, the scheme and the characters, and not the
rest of the syntax.

The `path` of a `referenced` pointer is text taken from the source, so it can
carry a connector's encoding ([2](#2-serialization)). A reader decodes it as
the Source's connector documents before it fetches the bytes.

**Effective pointer.** `content` holds the pointer that the Version had when it
was written. If the cell copies the bytes later, an `embedded` Event
([4.5](#45-event)) gives the Version another pointer without rewriting the
record. A Version's effective pointer at a position in the record tree
([3.5](#35-the-record-tree)) is the `content` of the `embedded` Event that
targets it, if that Event has a `seq` lower than that position. Otherwise it is
the Version's own `content`. With no position named, it is the one after the
cell's last record.

An **embedded Version** is one whose effective pointer is of the `embedded`
kind. Its **pointer record** is the record that holds that pointer: the Version
itself, or the `embedded` Event. Wherever this specification speaks of the
pointer of a Version, it means the effective pointer, unless it says that it is
the Version's own.

**Access list.** Each entry names one principal that can read the version:
`principal_kind` is `user`, `group`, `domain` or `anyone`. `principal` is the
source's identifier for it. It is not allowed if the kind is `anyone`, and
required otherwise. `person_id` MAY give the Person record if the kind is
`user`, and is not allowed otherwise. An absent `access` means the source
reported no access list. It does not mean everyone can read the version.

`location`, `filename` and `access` are as the source gave them when the record
was written. v0.1 cannot record a later change of one of them for which the
source makes no new version (open question 2).

### 4.4 Edge

An Edge reads "`subject_id` `relation` `object_id`". Both are Versions, and
they MUST be two different Versions.

| Field | Required | Type | Meaning |
|---|---|---|---|
| `relation` | yes | string | `derived_from`, `duplicate_of` or `near_duplicate_of` |
| `subject_id` | yes | UUID | The Version the relation is stated about |
| `object_id` | yes | UUID | The Version the subject is derived from or duplicates |
| `similarity` | see below | number | From 0 to 1. Required for `near_duplicate_of`, not allowed for the other relations. |
| `evidence` | yes | array | At least one evidence item |
| `decided_by` | yes | object | `{"kind": "rule", "rule", "rule_version"?}` or `{"kind": "person", "person_id"}` |

An **evidence item** is an object with a `record_id` (a record in the cell
that supports the claim), a `description` (text), or both.

Two rules that find the same relation between two Versions make two Edges,
because the name of the rule is a part of the `id` ([3.1](#31-identifiers)). One
rule makes one. If a later `rule_version` finds another `similarity`, v0.1
cannot record it (open question 2).

### 4.5 Event

| Field | Required | Type | Meaning |
|---|---|---|---|
| `action` | yes | string | `created`, `modified`, `sent_external`, `shared_link`, `received`, `approved`, `relabeled` or `embedded` |
| `actor_id` | yes | UUID | The Person who acted. For `embedded`: the Person who asked for the copy or, when a rule of the cell did, the one responsible for that rule. |
| `target_id` | yes | UUID | The Version or Document acted on. For `relabeled`: the record whose labels change, which may be of any type. For `embedded`: the Version whose bytes the cell copied. |
| `recipients` | no | array of UUID | The Persons a send or share went to, each listed once |
| `source_id` | no | UUID | The Source the event was read from. Not allowed for `embedded`, which is not read from a source. |
| `changes` | see below | object | Required for `relabeled`, not allowed for the other actions |
| `content` | see below | object | Required for `embedded`, not allowed for the other actions |

**Relabelling.** A `relabeled` Event changes the labels of its target
([3.4](#34-labels)). `changes` has `set`, `unset` or both:

| Field | Type | Meaning |
|---|---|---|
| `set` | object | Labels to add or replace, each with its new value. It follows the same rules as `labels` and has at least one label. |
| `unset` | array of string | Names of labels to remove. At least one name, none repeated. |

- A label name MUST NOT appear in both `set` and `unset`.
- `set` MUST NOT give a `hold` label to a record that is not a Version or a
  Document.

This Event places a hold on a Version:

```json
{
  "action": "relabeled",
  "target_id": "34615527-eb06-584b-ac5b-0791ce9cf5f6",
  "changes": { "set": { "hold": ["LH-12"] } }
}
```

The other Event fields are left out here. A Decision whose `subject_id` is the
Event can record why the labels changed.

**Embedding later.** A cell can write a Version without copying its bytes, and
copy them once they matter, for example when the Version is sent outside or a
Decision names it. It stores the bytes ([7](#7-content)) and then writes an
`embedded` Event. `content` is the Version's new pointer, an `embedded` one as
[4.3](#43-version) defines it.

- The target MUST be a Version, and its effective pointer at the Event's
  position MUST NOT be `embedded`. A Version therefore has at most one such
  Event.
- The pointer's `digest` MUST be that of the Version's own `content`. A cell
  that can no longer get these bytes cannot embed the Version.
- The pointer's `ocfl_object` MUST be `urn:uuid:` + the target's `document_id`.
- A Tombstone that targets the Version MUST NOT come before the Event. Content
  that was destroyed on purpose is not embedded again.
- `occurred_at` is when the cell copied the bytes.

This Event embeds a Version that the cell first kept as a fingerprint:

```json
{
  "action": "embedded",
  "target_id": "8f0e5c1a-2d4b-5c7e-9a16-3b5d7f9e1c24",
  "content": {
    "kind": "embedded",
    "ocfl_object": "urn:uuid:3c751b80-182d-5bf6-9388-5d6b35d3b992",
    "version": "v3",
    "path": "見積書_v1.xlsx",
    "digest": "sha512:…"
  }
}
```

The other Event fields and the digest are left out here. The pointer names `v3`,
because the cell had embedded two later versions of the file before this one.
The Version's own `content` does not change, so a `referenced` one still says
where the bytes came from. No action says the opposite: a cell that gives up its
copy destroys the content and writes a Tombstone ([4.8](#48-tombstone)).

### 4.6 Person

| Field | Required | Type | Meaning |
|---|---|---|---|
| `display_name` | yes | text | The name as the source showed it when the record was written |
| `identifiers` | yes | array | At least one `{"scheme", "value"}`. Known schemes: `email`, `entra_oid`, `git_author`, `pseudonym`. Other schemes matching `[a-z][a-z0-9_]*` are allowed. |
| `source_id` | no | UUID | The Source the person was read from |

`display_name` and identifier values MAY be pseudonyms. A cell writes a Person
that it reads from a source once, like a Source ([4.1](#41-source)), so a later
change of the name is not recorded (open question 2).

### 4.7 Decision

| Field | Required | Type | Meaning |
|---|---|---|---|
| `subject_id` | yes | UUID | The Version, Document or Event the decision is about |
| `statement` | yes | text | What was decided |
| `reason` | yes | object | A stated or an inferred reason, below |

A stated reason and an inferred reason are different things and are never
merged.

| `kind` | Other fields | Meaning |
|---|---|---|
| `stated` | `text`, `stated_by` | A person gave the reason. `stated_by` is that Person and is required. |
| `inferred` | `text`, `evidence`, `confidence` | Software worked the reason out. `evidence` has at least one evidence item ([4.4](#44-edge)). `confidence` is `low`, `medium` or `high`. |

`occurred_at` is when the decision was made, which can be earlier than when
someone stated its reason or software inferred it. A writer that does not know
the time gives the latest time the decision can have been made. That is the
`occurred_at` of the Version or Event that the decision led to. If the cell has
no such record, it is the time when the reason was stated or inferred.

### 4.8 Tombstone

A Tombstone records that a Version's content was destroyed on purpose. The
Version record and everything that points to it stay. The record has the digest
of the destroyed bytes ([4.3](#43-version)), so a reader who has the file from
elsewhere can still confirm that its bytes are the same.

| Field | Required | Type | Meaning |
|---|---|---|---|
| `target_id` | yes | UUID | The Version whose content was destroyed |
| `method` | yes | string | `key_deleted`: the content's encryption key was deleted. `content_purged`: the stored bytes were removed. |
| `actor_id` | yes | UUID | The Person who ordered the destruction. When a retention job destroyed the content: the Person responsible for the policy. |
| `policy` | yes | object | `kind` is `retention` or `deletion_request`, with a `reference`, below |

`occurred_at` is when the content was destroyed. It MUST NOT be later than
the Tombstone's `recorded_at`, and it MUST be later than the `created_at` of
every export the cell wrote before it destroyed the content
([3.5](#35-the-record-tree)).

The rules below use the effective labels ([3.4](#34-labels)) and the effective
pointer ([4.3](#43-version)) at the Tombstone's position: those that the Events
before the Tombstone give.

For every Tombstone:

- The target's effective pointer MUST be `embedded`. A cell cannot destroy
  content that it does not have, so no Tombstone says that a customer deleted a
  file in the source system.
- Another Tombstone with the same `method` for the same Version MUST NOT come
  before it. A cell that deleted the key MAY remove the stored bytes later, and
  then writes a second Tombstone.
- The target Version and its Document MUST NOT have a `hold` label. A hold
  blocks destruction under a retention policy and under a deletion request
  alike.

When `policy.kind` is `retention`:

- The target MUST have a `retention` label.
- `reference` is required and MUST equal the `policy` of that label.
- If that label has a `delete_after`, the Tombstone's `occurred_at` MUST NOT
  be earlier than it.

When `policy.kind` is `deletion_request`, `reference` MAY give the request's
identifier. A deletion request can destroy content before `delete_after`.

## 5. Reading records as PROV

Adding `context.jsonld` as the `@context` of a record makes it JSON-LD.
The context maps:

| Record field | PROV property |
|---|---|
| Version `document_id` | `prov:specializationOf` |
| Document and Version `occurred_at` | `prov:generatedAtTime` |
| Event and Tombstone `occurred_at` | `prov:startedAtTime` |
| Event and Tombstone `actor_id` | `prov:wasAssociatedWith` |
| Edge `subject_id`, if `relation` is `derived_from` | the subject's `prov:qualifiedDerivation` is the Edge |
| Edge `object_id`, if `relation` is `derived_from` | `prov:entity` |
| Tombstone `target_id` | `prov:invalidated` |

`type` and an Edge's `relation` both give the record a class. `relation` gives
`prov:Derivation` for `derived_from`, and `Duplicate` or `NearDuplicate` in the
namespace `https://mekoria.dev/ns#` for the other two.

Every other field maps to a term in that namespace with the field's own name.
There are two exceptions, because `version` is also the name of a record type:
`version` inside `connector` maps to `connector_version`, and `version` inside
a content pointer maps to `ocfl_version`. `labels` and `changes` are carried as
JSON literals.

`vocab.ttl` declares each Mekoria class and the class it is a subclass of, if
there is one.

**Duplicates.** An Edge whose `relation` is `duplicate_of` or
`near_duplicate_of` says nothing in PROV terms. The nearest term,
`prov:alternateOf`, would say too much. It is transitive and symmetric, and it
holds between a Version and its Document, because a specialization is also an
alternate ([PROV-CONSTRAINTS](https://www.w3.org/TR/prov-constraints/),
inferences 17, 18 and 20). One pair of duplicates would therefore make every
version of both Documents an alternate of every other one.

**Base IRI.** Record identifiers are bare UUIDs, so a JSON-LD processor
resolves them against a base IRI that the reader supplies. Written as
`urn:uuid:` IRIs they would need no base, but every reference in every record
would be longer.

## 6. Export

An **export** is a copy of a cell's records, and optionally its embedded
content, that can be read and checked without Mekoria. It is a BagIt bag
([RFC 8493](https://www.rfc-editor.org/rfc/rfc8493)), so tools that archives
already use can verify that nothing in it changed.

### 6.1 Layout

```
<any directory name>/
  bagit.txt
  bag-info.txt
  manifest-sha512.txt
  tagmanifest-sha512.txt
  data/
    manifest.json
    tree.jsonl
    context.jsonld
    records/
      source.jsonl
      document.jsonl
      version.jsonl
      edge.jsonl
      event.jsonl
      person.jsonl
      decision.jsonl
      tombstone.jsonl
    ocfl/
```

| File | Contents |
|---|---|
| `bagit.txt` | `BagIt-Version: 1.0` and `Tag-File-Character-Encoding: UTF-8` |
| `bag-info.txt` | Facts about the export for a person to read ([6.5](#65-bag-infotxt)) |
| `manifest-sha512.txt` | The SHA-512 checksum of every file under `data/`. It is the only payload manifest. |
| `tagmanifest-sha512.txt` | The SHA-512 checksum of `bagit.txt`, `bag-info.txt` and `manifest-sha512.txt`. Required, so that a change to those files is detected. |
| `data/manifest.json` | What the export covers ([6.2](#62-manifestjson)) |
| `data/tree.jsonl` | The hashes of the parts of the record tree that the export holds no record for ([6.4](#64-the-record-tree-in-an-export)) |
| `data/context.jsonld` | A copy of this spec version's `context.jsonld` |
| `data/records/<type>.jsonl` | The records of one type, one per line. All eight files are present; a file with no records is empty. |
| `data/ocfl/` | The OCFL storage root with the embedded content ([7](#7-content)). Absent when `scope.content` is `omitted`. |

In a records file every line is one record followed by a line feed, with no
blank lines. A line has no white space before or after the record, so it
does not end in a carriage return. The order of the lines has no meaning.

The top level of the bag holds the four tag files and `data/`, and nothing
else. No other file may be under `data/`, apart from what is inside
`data/ocfl/`. Everything in the bag is a regular file or a directory: it
holds no symbolic links. The bag MUST NOT have a `fetch.txt`: every file the
manifests list is in the bag, so an export never depends on a download.

### 6.2 manifest.json

`data/manifest.json` is the file software reads to learn what an export
holds. Its schema is `manifest.schema.json`.

| Field | Required | Type | Meaning |
|---|---|---|---|
| `spec_version` | yes | string | `"0.1"` |
| `export_id` | yes | UUID | The export's identifier, a version 7 UUID |
| `cell_id` | yes | UUID | The cell the records come from. Every record in the export has this `cell_id`. |
| `created_at` | yes | timestamp | When the cell wrote the export. No record in the export has a `recorded_at` later than it. |
| `actor_id` | no | UUID | The Person who ran the export. The cell wrote that record before the export, so its `seq` is lower than `tree.size`. |
| `scope` | yes | object | Which records and content the export holds ([6.3](#63-scope)) |
| `record_counts` | yes | object | For each of the eight record types, the number of records in its file |
| `tree` | yes | object | The cell's record tree at `created_at`, below |

`tree` has three fields, and all are required:

| Field | Type | Meaning |
|---|---|---|
| `base` | integer | The first position the export covers: 0 for a full export, and the `tree.size` of the export before for an incremental one |
| `size` | integer | The number of records the cell had written at `created_at`. The export covers the positions from `base` to `size` − 1, and none if the two are equal. |
| `root` | digest | The root of the record tree over those records ([3.5](#35-the-record-tree)) |

### 6.3 Scope

`scope` has three parts.

| Field | Values | Meaning |
|---|---|---|
| `range` | `full` | The export covers the cell from its first record. `previous_export_id` is not allowed. |
| | `incremental` | The export adds to the export named by `previous_export_id`, which is required. |
| `content` | `included` | `data/ocfl/` holds the content of every embedded Version whose pointer record ([4.3](#43-version)) is in the export. Not allowed with a `filter`, below. |
| | `omitted` | The export holds records only. This is a metadata-only export. |
| `filter` | absent | The export holds every record its range covers. |
| | an object | The export belongs to a filtered series and may leave out records its range covers: for example those above a confidentiality level, or those a named reader cannot access. `description` says what the filter leaves out, for a person to read. |

A filtered export MUST have `content` of `omitted`. An OCFL object numbers
its versions without gaps, and its inventory lists every version. An object
for a Document with a left-out Version would have to show that Version's
place, and v0.1 does not define how (open question 5).

**Series.** A full export and the incremental exports that build on it, each
naming the one before as `previous_export_id`, form a series. A reader that
holds a whole series reads the union of its records. Two incremental exports
can name the same export, for example when a cell writes one again. They then
belong to two series that share the exports up to that one.

- A record appears in at most one export of a series.
- Either every export of a series has a `filter` or none has.
- Every export of a series has the same `content`. An OCFL object needs every
  version directory from `v1`, so a series that included content in some
  exports only would hold objects with versions missing.

**What an export covers.** An export covers a range of positions in the
cell's record tree ([3.5](#35-the-record-tree)), from `tree.base` to
`tree.size` − 1:

- A full export covers every record the cell wrote before the export. An
  incremental export covers those that the cell wrote after the export before
  it.
- An export holds only records that it covers. With no filter, it holds all
  of them. With a filter, it holds those that the filter keeps.
- A record that an export of a filtered series left out stays out of the
  series, whatever happens to its labels later, because no later export of
  the series covers it. To export it, start a new series with a full export.

The `created_at` of an export is its cut point. A cell writes every later
record with a later `recorded_at` ([3.5](#35-the-record-tree)), so each record
is on one side of it. A reader that holds the export before an incremental
export checks that every record in the incremental export has a
`recorded_at` later than the earlier export's `created_at`.

In an incremental export with content, `data/ocfl/` holds only what was
added ([7.4](#74-the-storage-root-of-an-incremental-export)).

**What a filter may leave out.** A filter chooses whole records. A filter
MUST keep a series readable. In these rules, "in the series so far" means in
the export or in an earlier export of its series:

- If a Version is in the export, its Document is in the series so far. If a
  Document is in the export, its Source is in the series so far. If an
  `embedded` Event is in the export, its target is in the series so far,
  because the Event's pointer has the digest and often the file name of that
  Version.
- If a record is in the series so far, the export holds every `relabeled` and
  every `embedded` Event and every Tombstone that targets it, among the records
  the export covers.

The second rule takes precedence over what the filter is meant to hide. Each of
these Events and Tombstones comes after its target, so the export that holds
the target, or a later one, covers it. A reader of the series therefore
computes the right effective labels and the right effective pointer for every
record it has, and does not take destroyed content for lost content.

**References.** In an unfiltered export, every identifier that a record or
`manifest.json` uses to refer to a record MUST name a record in the series so
far. In a filtered export it MAY name a record that was left out; a reader
reports such a reference as *not in this export*, and it is not an error.
[8.3](#83-checks-on-one-run) lists the fields.

### 6.4 The record tree in an export

`data/tree.jsonl` gives the hashes that a reader needs to compute the root of
the record tree and cannot compute from the export's records. The export has
no record at a position for one of two reasons. Either the position is lower
than `tree.base`, and its record belongs to an earlier export, or a filter
left the record out.

The file has one line for each node of the tree over the first `tree.size`
records ([3.5](#35-the-record-tree)) that meets all four conditions:

- The number of positions that the node covers is a power of two: 1, 2, 4 and
  so on. Such a node stays in the tree, with the same hash, when the cell
  writes more records.
- The export holds no record at any position that the node covers.
- The positions that the node covers are all lower than `tree.base`, or none
  of them is.
- The node has no parent, or its parent does not meet the first three
  conditions.

The lines of the next export of the series for positions below its `tree.base`
therefore follow from the records and the lines of this one.

Each line is one JSON object, and its schema is `tree.schema.json`. The lines
are written as those of a records file are ([6.1](#61-layout)), in the order
of `start`.

| Field | Meaning |
|---|---|
| `start` | The first position the node covers |
| `count` | The number of positions the node covers |
| `hash` | The node's hash ([3.5](#35-the-record-tree)) |

With no filter, the file is empty in a full export, and has at most 53 lines in
an incremental one. This is the file of a filtered full export that holds only
record 2 of a cell with five records, with the hashes shortened:

```
{"start":0,"count":2,"hash":"sha512:…"}
{"start":3,"count":1,"hash":"sha512:…"}
{"start":4,"count":1,"hash":"sha512:…"}
```

A reader checks the tree like this:

1. Check the positions. The `seq` of every record in the export MUST be at
   least `tree.base` and lower than `tree.size`, and no two records have the
   same `seq`. In an export with no filter, every position from `tree.base` to
   `tree.size` − 1 MUST have a record.
2. Check the lines of `tree.jsonl`. They MUST be for the nodes that the rule
   above gives, each once and in order.
3. Compute the root. The records, each with its leaf hash, and the lines are
   the pieces of the tree. Together they cover every position below
   `tree.size` once.
   - Take the pieces in the order of their positions, and put each one on top
     of a stack. While the top two pieces cover the same number of positions,
     replace them with their parent. The upper piece is the right child.
   - After the last piece, replace the top two pieces with their parent until
     one piece is left. Its hash is the root. With no pieces, the root is that
     of a tree with no record.

   The root MUST equal `tree.root`.
4. Check the base. In a full export, `tree.base` MUST be 0. For an incremental
   export, if the reader holds the export named by `previous_export_id`,
   `tree.base` MUST equal that export's `tree.size`, and the root of the first
   `tree.base` records MUST equal that export's `tree.root`. Step 3 computes
   that root from the pieces below `tree.base` alone.

**Checking against a checkpoint.** A reader can have a checkpoint of the cell
([3.6](#36-checkpoints)) from somewhere else, such as one that the cell's
operator or a customer kept, or one that another export gives. An export and a
checkpoint of one cell MUST agree on three things:

- **Size.** If the export's `created_at` is earlier than the checkpoint's, its
  `tree.size` is not larger than the checkpoint's `size`. If it is later,
  `tree.size` is not smaller. If the two times are the same, so are the sizes.
- **Records.** A record in the export has a `seq` lower than the checkpoint's
  `size` if its `recorded_at` is not later than the checkpoint's `created_at`,
  and only then.
- **Root.** The root of the tree over the cell's first `size` records is the
  checkpoint's `root`. Step 3 computes it from the pieces below `size` alone.
  This needs an export whose `tree.size` is not lower than `size`, and in which
  no line of `tree.jsonl` covers positions on both sides of `size`.

What the checks prove depends on what the reader already holds:

- The four steps alone show that the export is consistent with itself. They
  do not show that the export is the cell's real history, because someone who
  rewrites the records can also compute a new root.
- If an export agrees on the root with a checkpoint that the reader knows to
  be right, then every record it holds at a position below the checkpoint's
  `size` is one of the cell's, unchanged and in its place. If the export also
  has no filter, it holds every record that it covers below that `size`. The
  checkpoint says nothing about the records after it.
- Agreement does not show that a filtered export holds every record its
  writer chose to keep. Anyone who has the export can take a record out and
  give its hash in `tree.jsonl` instead, and the root stays the same.
- The tree covers the records only. It does not cover the rest of
  `manifest.json`, such as `created_at`, `actor_id` and `scope`, which says
  whether the export has a `filter` and whether it has content. Anyone who has
  the export can also change these.
- A reader who needs to know that nothing was taken out or changed in these two
  ways relies on how it received the bag, such as a digest of
  `tagmanifest-sha512.txt` that it got separately. The bag's manifests alone do
  not show it, because whoever changes the bag can write them again.
- An incremental export whose `tree.base` the reader cannot check may lack the
  first records that its writer put in it.
- For a record that a filter left out, the reader learns the position, and the
  hash of a node that covers it alone or with its neighbours. The `salt` keeps
  that hash from confirming a guess at the record
  ([3.5](#35-the-record-tree)). The reader cannot check the rules of this
  specification against a record it does not have.
- The `salt` hides nothing that the records in the export say. The
  `recorded_at` of the records before and after a left-out one show between
  which times the cell wrote it. If a record in the export refers to it, the
  reader has its identifier. A version 5 identifier is made from a name with no
  salt, so it confirms a guess at that name ([3.1](#31-identifiers)): the
  `actor_id` of an Event can confirm the email address of a Person that the
  filter left out.

**A small export as a proof.** A filtered export can prove to someone who has
only a checkpoint that a few records are in the cell. It holds those records
and the ones that [6.3](#63-scope) requires with them. If a cell has 1,000,000
records and a full export of it holds *n* of them, `tree.jsonl` has at most
17 × *n* + 8 lines, so at most 25 for one record. An incremental export whose
filter keeps no record proves that the cell's later tree begins with the same
records as the earlier one.

The reader needs a checkpoint that the proof can be compared with, as the rule
for the root above says. One whose `size` is the export's `tree.size` always
can be, so the cell can send the checkpoint that the export gives in another
way than the export. An older one often cannot: if an export holds only record
5 of 1,000,000, it gives the root for 27 of the 1,000,001 sizes from 0 to
1,000,000 (open question 6).

### 6.5 bag-info.txt

`bag-info.txt` repeats a few facts from `manifest.json` for a person or an
archive's catalogue. Software reads `manifest.json`. Where the two disagree,
the export is invalid.

| Label | Required | Value |
|---|---|---|
| `Bagging-Date` | yes | The first ten characters of `created_at`, which are its date |
| `External-Identifier` | yes | `urn:uuid:` + `export_id` |
| `Mekoria-Spec-Version` | yes | `0.1` |
| `Mekoria-Cell-Id` | yes | `cell_id` |
| `Mekoria-Created-At` | yes | `created_at`, character for character |
| `Mekoria-Export-Scope` | yes | `scope.range`, then `, metadata-only` when `scope.content` is `omitted`, then `, filtered` when `scope.filter` is present: `full, metadata-only, filtered` |
| `Payload-Oxum` | no | As RFC 8493 defines it. A writer SHOULD include it. |

### 6.6 Content states

A reader gives the content of every Version in an export one state. It takes
the first row of this table that applies. Only *missing* and *corrupt* are
errors. The pointer is the Version's effective pointer
([4.3](#43-version)) after the last record that the reader holds of the series.
A reader that holds a later export of the series can therefore find content in
it that an earlier one has only a fingerprint of.

| State | When |
|---|---|
| *corrupt* | The pointer is `embedded`, `data/ocfl/` holds bytes for the Version, and their digest does not match. A Tombstone does not excuse this. |
| *missing* | The pointer is `embedded`, the export that holds the pointer record has `scope.content` of `included` and holds no Tombstone that targets the Version, and `data/ocfl/` holds no bytes for it. A Tombstone in a later export does not excuse this. |
| *intentionally destroyed* | A Tombstone targets the Version, in the series so far or in a later export of the series that the reader holds. This holds whether or not bytes are present. |
| *fingerprint only* | The pointer is `fingerprint`. There is nothing to check. |
| *unverified external* | The pointer is `referenced`, and the reader did not or could not fetch the bytes. |
| *corrupt* | The pointer is `referenced`, the reader fetched the bytes, and their digest does not match. |
| *verified* | The reader has the bytes and their digest matches. |
| *intentionally omitted* | The pointer is `embedded`, and the export that holds the pointer record has `scope.content` of `omitted`. |

The bytes of an embedded Version are in the export that holds its pointer
record ([7.3](#73-filled-and-empty-versions)), and `data/ocfl/` in the table is
that of this export. It is never an export before the one that holds the
Version. A filtered export has `scope.content` of `omitted`
([6.3](#63-scope)), so none of its embedded Versions is *missing*.

## 7. Content

The bytes of an embedded Version are kept in an OCFL object
([OCFL 1.1](https://ocfl.io/1.1/spec/)). OCFL gives each object numbered
versions that are not rewritten and a JSON inventory of digests, and tools
other than Mekoria can read and validate it.

There are two places with OCFL objects, and this section defines them to
different depths:

- The storage root in an export, `data/ocfl/`. It is defined in full
  ([7.1](#71-the-storage-root-in-an-export) to
  [7.4](#74-the-storage-root-of-an-incremental-export)), because an export is
  how content leaves a cell.
- The cell's own store. Only what the records depend on is defined
  ([7.5](#75-the-cells-own-store)).

### 7.1 The storage root in an export

`data/ocfl/` is an OCFL 1.1 storage root. The files in it are plaintext: an
export is defined in the clear ([Not yet specified](#not-yet-specified)).

```
data/ocfl/
  0=ocfl_1.1
  ocfl_layout.json
  extensions/
    0007-n-tuple-omit-prefix-storage-layout/
      config.json
  3c75/
    1b80/
      3c751b80-182d-5bf6-9388-5d6b35d3b992/
        0=ocfl_object_1.1
        inventory.json
        inventory.json.sha512
        v1/
          content/
            見積書_v2.xlsx
        v2/
          inventory.json
          inventory.json.sha512
          content/
            見積書_v3.xlsx
```

| File | Contents |
|---|---|
| `0=ocfl_1.1` | The line `ocfl_1.1` |
| `ocfl_layout.json` | `{"extension": "0007-n-tuple-omit-prefix-storage-layout", "description": …}`. The description is free text. |
| `extensions/0007-n-tuple-omit-prefix-storage-layout/config.json` | `{"extensionName": "0007-n-tuple-omit-prefix-storage-layout", "delimiter": ":", "tupleSize": 4, "numberOfTuples": 2, "zeroPadding": "left", "reverseObjectRoot": false}` |

The layout is the OCFL community extension
[0007](https://ocfl.github.io/extensions/0007-n-tuple-omit-prefix-storage-layout.html)
with the configuration above. It places the object `urn:uuid:` + a Document's
`id` in the directory named by the first four characters of the `id`, then
the next four, then the whole `id`. A person who knows a Document's `id` can
find its directory without a tool. The storage root holds these three files,
the two `extensions` directories that contain the third, and the directories
the layout makes for the objects, and nothing else. A reader compares the
two JSON files with the table above as JSON values, so white space and the
order of the members do not matter.

Not every OCFL tool knows this extension. Of three validators tried on a storage
root built as section 7 says, rocfl 1.7.0 accepted all of it, ocfl-py 2.1.0
validated the objects and rejected the layout as unknown, and gocfl 2.0.5
failed. rocfl finds an object through the layout, but its `validate` command
also accepts an object in a directory that the layout does not give. The
extension 0004 is more widely supported. It names an object's directory by a
hash, so a person could not find a Document's directory from its `id`.

### 7.2 Objects and their inventories

There is one object for each Document that has an embedded Version. Its OCFL
identifier is `urn:uuid:` + the Document's `id`, which is the `ocfl_object`
of every embedded Version of the Document ([4.3](#43-version)).

The pointers of a Document's embedded Versions name the OCFL versions `v1`, `v2`
and so on, with no gaps and no leading zeros, in the order the cell wrote the
pointer records ([4.3](#43-version)). Each names a different OCFL version, and
the pointer record with the higher number has the higher `seq`. The order is
the cell's, not the source's: if a connector reads an older version of a file
later, or the cell embeds one later, that version gets the higher number, and
an OCFL tool shows it as the object's current state.

The object's inventory follows OCFL 1.1, with these values:

| Key | Value |
|---|---|
| `id` | The object's identifier |
| `type` | `https://ocfl.io/1.1/spec/#inventory` |
| `digestAlgorithm` | `sha512` |
| `head` | The highest version the object has in the series so far |
| `contentDirectory` | Absent, so the content directory is `content` |
| `fixity` | Absent |
| `manifest` | One key for each digest, listing the content path of every content file with that digest, below |
| `versions` | One block for each version from `v1` to `head`, below |

The block of a version has:

| Key | Value |
|---|---|
| `created` | The `recorded_at` of the pointer record that names this OCFL version, character for character |
| `message` | The `id` of the Version that has this pointer, also when the pointer record is an `embedded` Event |
| `state` | One file or none, below |

A version block has no `user`. An OCFL validator reports that as a warning,
which is not an error.

The object root holds `0=ocfl_object_1.1` with the line `ocfl_object_1.1`,
`inventory.json` and its digest file `inventory.json.sha512`. It holds nothing
else: an object in an export has no `logs` or `extensions` directory, which
OCFL allows.

The directory of a version holds an inventory and its digest file in two
cases, and otherwise holds neither:

- **The version is the last one that the export adds to the object.** The
  inventory is a byte-for-byte copy of the one that the export has in the
  object root.
- **The version is empty** ([7.3](#73-filled-and-empty-versions)). The
  directory has no other file, and a bag does not keep an empty directory. The
  inventory is the object's inventory as it was when that version was the
  head.

OCFL 1.1 says that every version directory SHOULD have an inventory. An OCFL
validator reports each one without it as a warning, which is not an error.
Inventories in the other version directories would only repeat parts of the
last one, and their total size would grow with the square of the number of
versions.

An inventory is UTF-8 JSON that escapes only the characters RFC 8259
requires it to escape. A file name such as `見積書_v3.xlsx` is written as
those characters, not as `\u` escapes, which some OCFL validators reject in
a path.

### 7.3 Filled and empty versions

An OCFL version is **filled** or **empty**. Which one is decided once, in the
export that holds the pointer record ([4.3](#43-version)), and later exports of
the series do not change it:

- It is empty if a Tombstone that targets the Version is in that export. The
  content was destroyed before the export's cut point.
- It is filled otherwise.

Three rules make the records and the bytes agree in every export:

- A cell stores a Version's bytes before it writes the pointer record.
- Between destroying a Version's content and writing the Tombstone that
  records it, a cell writes no export, and no `relabeled` Event that targets
  the Version or its Document. The labels that allowed the destruction are
  then the effective labels at the Tombstone's position
  ([4.8](#48-tombstone)).
- Until a cell has copied the files of an export, it destroys no content that
  the export holds in a filled version.

A crash can interrupt the first two. Before the cell stores another version
of the same object, writes a `relabeled` Event that targets the Version or
its Document, or writes an export, it repairs the gap:

- If it stored a version's bytes and did not write the pointer record, it
  writes the record, or replaces the object with one that does not have that
  version. If that record is an `embedded` Event, the cell also does this before
  it writes a Tombstone that targets the Version, because no such Tombstone can
  come before the Event ([4.5](#45-event)).
- If it destroyed a Version's content and did not write the Tombstone, it
  writes the Tombstone.

With these rules and the clock rules of [3.5](#35-the-record-tree), a
Tombstone's `occurred_at` and `recorded_at` are on the same side of every
export's `created_at`. A reader that holds an export and a Tombstone of the same cell,
in the same series or not, checks this: if the Tombstone's `recorded_at` is
later than the export's `created_at`, its `occurred_at` MUST be later too.

OCFL 1.1 does not mention a version with an empty `state`. The validators
ocfl-py 2.1.0 and rocfl 1.7.0 both accept one.

| | Filled | Empty |
|---|---|---|
| `state` | `{<digest>: [<path>]}`, with the 128 hexadecimal digits of the pointer's `digest` and the pointer's `path` | `{}` |
| Version directory | `content/<path>` holds the bytes | No `content` directory. The inventory of [7.2](#72-objects-and-their-inventories) and its digest file are the only files. |
| `manifest` | `<digest>` lists `<version>/content/<path>` | Nothing for this version |

A filled version stores its own copy of the bytes, also when another version
of the object has the same bytes. The manifest then lists both content paths
under the one digest. Each embedded Version's bytes are therefore in the export
that holds its pointer record, and destroying one Version's content never
touches another's.

A Tombstone written after the export does not empty the version in later
exports of the series. The bytes are already in the earlier export, which the
cell cannot change. The Tombstone records that the cell destroyed its own
copy. A reader that holds both exports reports the content as *intentionally
destroyed*, or as *corrupt* or *missing* if the bytes in the earlier export
do not match or are not there ([6.6](#66-content-states)). Whoever holds the
earlier export decides what to do with the copy in it.

A writer chooses `path` when it writes the pointer record, and every export
uses it as a file name. It MUST therefore be a name that Linux, macOS,
Windows and BagIt tools all accept:

- at most 255 bytes in UTF-8;
- no character below U+0020, no U+007F, U+0085, U+2028 or U+2029, and none of
  `" * / : < > ? \ | %`;
- not ending in a `.`, or in a space of any width: U+0020, U+00A0, U+1680,
  U+2000 to U+200A, U+202F, U+205F or U+3000;
- not `CON`, `PRN`, `AUX`, `NUL`, `CONIN$` or `CONOUT$`, nor `COM` or `LPT`
  with one of `1` to `9`, `¹`, `²` or `³` after it, in any letter case, alone
  or followed by a `.` and more, also with spaces before the `.`.

All three systems accept a `%`. It is excluded because a BagIt manifest
writes it as `%25` (RFC 8493, section 2.1.3), and not every BagIt tool does:
bagit-python 1.9.0 rejects a valid bag that has a `%` in a file name. It also
rejects one with U+0085, U+2028 or U+2029 in a file name, where it ends the
line of the manifest, or with any of the spaces above at the end of one, which
it removes.

These rules cover the name alone. By default, Windows also limits a whole
path to 260 characters, and the directories of a bag take at least 68 of
them, so a long `path` can fail to unpack there. A writer can choose a
shorter one.

`path` SHOULD be the Version's `filename` when that meets these rules, and
SHOULD be in Unicode Normalization Form C, because some file systems change
other forms. Otherwise the writer chooses another `path`, and the `filename`
field keeps the original.

For every embedded Version in a series with content, a reader checks that:

- the storage root is a valid OCFL 1.1 storage root, once the exports of the
  series are put together ([7.4](#74-the-storage-root-of-an-incremental-export));
- the object and the version that the pointer names exist, and the version
  block's `message` is the Version's `id`;
- the version is filled or empty as this section requires;
- for a filled version, the `state` has the pointer's `path` under the
  pointer's `digest`, and the bytes have that digest.

### 7.4 The storage root of an incremental export

An incremental export with content holds the three storage root files of
[7.1](#71-the-storage-root-in-an-export) and, for each object that gained a
version in this export:

- the object root's `0=ocfl_object_1.1`, `inventory.json` and
  `inventory.json.sha512`, as they are after the new versions;
- the directories of the new versions, with an inventory where
  [7.2](#72-objects-and-their-inventories) asks for one.

It does not hold the directories of earlier versions, so `data/ocfl/` in an
incremental export alone is in general not a valid OCFL storage root: the
inventory of an object that had versions in an earlier export lists version
directories and content files that are in those exports. Copying each
export's `data/ocfl/` over the one before, in series order, gives a valid
storage root.

### 7.5 The cell's own store

A cell keeps embedded content in OCFL objects of its own. They have the
identifiers, version names and logical paths of
[7.2](#72-objects-and-their-inventories) and
[7.3](#73-filled-and-empty-versions), which the content pointers name. The
stored bytes and their digests differ. So can whether a version is empty: in
the store, a version is empty only after `content_purged`. The records
depend on four properties of that store:

- **Encryption.** The stored bytes of each embedded Version are encrypted
  under a key that no other Version's bytes use. Two Versions with the same
  plaintext are stored as two files under two keys.
- **Fixity without keys.** The digests in the store's OCFL inventories cover
  the stored, encrypted bytes, so the store can be checked for damage by
  someone who has no key. The pointer's `digest` covers the plaintext, and
  only someone who can decrypt the bytes can check it.
- **`key_deleted`.** A Tombstone with this method records that the cell
  destroyed the Version's key and every copy of the key it controls. The
  stored bytes stay, and the object still passes OCFL validation. An export
  written earlier still holds the plaintext
  ([7.3](#73-filled-and-empty-versions)).
- **`content_purged`.** A Tombstone with this method records that the cell
  removed the stored bytes. OCFL has no operation that removes content from
  an earlier version, so the cell replaces the object with one in which that
  version is empty ([7.3](#73-filled-and-empty-versions)).

The cipher, the form of the stored bytes and where the keys are kept are not
part of v0.1. A cell's content is read by another system through an export.

## 8. Validation

A **validator** is a reader that checks exports against this document. This
section names each check, says when a check cannot be made, and separates
errors from gaps that are intended. It adds no rule about exports: the
"Section" column of each table links to the rule itself.

### 8.1 Input and result

A validator is given one or more exports. Two bags are **copies**, and count
as one export, if they hold the same directories, the same files with the same
bytes, and the same names of anything else, such as a symbolic link. An export
and its backup are an example.

The validator puts the exports together into runs: in a **run**, each export
after the first names the one before it as `previous_export_id`, and the first
is a full export or names an export that the validator was not given. The
validator makes every such run that cannot be made longer. Where two exports
name the same one, there is a run for each of them, and the runs share the
exports before. A run that starts with a full export is **whole**. The checks
of [8.3](#83-checks-on-one-run) are made on each run, and those of
[8.5](#85-checks-across-runs-of-one-cell) on all the runs of one cell.

The validator gives one of three results:

| Result | When |
|---|---|
| *invalid* | At least one check failed. |
| *incomplete* | No check failed, and at least one check was not made. |
| *valid* | Every check was made, and none failed. |

- For each check that failed, a validator MUST report the check's name and
  where it failed: the record's `id`, or the file and, in a JSON Lines file,
  the line.
- For each check it did not make, it MUST report the name and the reason. The
  reasons are that the run is not whole ([8.4](#84-a-run-that-is-not-whole)),
  that the check needs something that failed another check, that the check
  reached a limit ([8.2](#82-validating-an-export-from-someone-else)), that no
  export of the run gives the root to compare with a checkpoint
  (`tree-checkpoint`), and that the validator does not have the check or was
  told to leave it out.
- A check with nothing to apply to counts as made. So does a check that needs
  a record that a filter left out of a whole run, such as `tombstone-hold`
  for a Tombstone whose target is not in the run. The note
  `reference-omitted` reports the field that names the record.
- It reports the notes of [8.6](#86-notes). A note never changes the result.
- It SHOULD go on after a failed check and make every check it still can. One
  fault can fail several checks: a changed content file fails `bag-checksum`,
  `ocfl-valid` and `content-corrupt`.

A result is about the exports the validator was given. A full export can be
*valid* alone, and a later export of its series can still show a Tombstone
that changes a content state ([6.6](#66-content-states)). The form of a
report is not specified.

If `data/manifest.json` has a `spec_version` other than `0.1`, the export
follows another version of this specification. A validator that does not
support that version says so and gives no result.

The person who runs the validator can also give it checkpoints
([3.6](#36-checkpoints)). If one of them does not follow section 3.6, or if it
is of a cell that none of the exports is of, the validator says so and gives
no result. It would otherwise call exports *valid* that it compared with
nothing.

### 8.2 Validating an export from someone else

An export can come from someone the reader does not trust.

- A validator MUST NOT read or write a file outside the bag because a path in
  a manifest or an OCFL inventory, or a symbolic link, leads there.
- A validator MUST NOT fetch a `referenced` pointer unless the person who
  runs it asks for that. A fetch tells the other system that the export is
  being read, and the `uri` is the export writer's choice.
- A validator MAY set limits, such as on the size of a file or the depth of a
  JSON value, so that an export cannot use up the machine it runs on. A check
  that reaches a limit is not made, and the validator reports the limit.

### 8.3 Checks on one run

Where a check compares an export with earlier ones, "earlier" means earlier
in the run.

**The bag.**

| Check | Fails when | Section |
|---|---|---|
| `bag-valid` | The directory is not a complete BagIt 1.0 bag: a tag file is missing or malformed, a manifest lists a file that is not there, a file under `data/` is in no manifest, or `bag-info.txt` has a `Payload-Oxum` that is not right. | [6](#6-export), [6.5](#65-bag-infotxt) |
| `bag-checksum` | A file does not have the checksum that a manifest gives it. | [6.1](#61-layout) |
| `bag-files` | A file of the layout is missing, there is a file that section 6.1 forbids, `tagmanifest-sha512.txt` does not list the three other tag files, or something in the bag is neither a regular file nor a directory. | [6.1](#61-layout) |
| `bag-context` | `data/context.jsonld` is not the same bytes as this spec version's file. | [6.1](#61-layout) |
| `bag-info` | A required label of `bag-info.txt` is missing or repeated, or its value disagrees with `manifest.json`. | [6.5](#65-bag-infotxt) |

**The manifest and the records.**

| Check | Fails when | Section |
|---|---|---|
| `manifest-schema` | `manifest.json` breaks a JSON rule of section 2, its schema rejects it, or a timestamp in it names a date that does not exist. | [2](#2-serialization), [3.2](#32-timestamps), [6.2](#62-manifestjson) |
| `record-json` | A line of a records file is not one I-JSON object, has white space before or after it, or is blank, the file has a byte order mark, or the file is not empty and does not end with a line feed. An empty file has no lines and passes. | [2](#2-serialization), [6.1](#61-layout) |
| `record-schema` | The schema of the file's record type rejects a record, or a timestamp in it names a date that does not exist. | [3.2](#32-timestamps), [4](#4-record-types) |
| `record-count` | A records file does not have the number of records in `record_counts`. | [6.2](#62-manifestjson) |
| `record-cell` | A record's `cell_id` is not the manifest's. | [6.2](#62-manifestjson) |
| `record-time` | A record's `recorded_at` is later than the export's `created_at`. | [6.2](#62-manifestjson) |
| `record-id-unique` | Two records have the same `id`, in one export or in two. | [2](#2-serialization), [6.3](#63-scope) |
| `id-version` | An identifier has the wrong UUID version. Version 5: a Source, a Document, a Version, an Event or Person with a `source_id`, an `embedded` Event, and an Edge decided by a rule. Version 7: `cell_id`, `export_id` and a Tombstone with a `policy.kind` of `deletion_request`. For any other record the validator cannot tell which UUID version is right. | [3](#3-fields-every-record-carries), [3.1](#31-identifiers), [6.2](#62-manifestjson) |
| `id-name` | The `id` of a Source, a Document, a Version, a Person with a `source_id`, an `embedded` Event, an Edge decided by a rule, or a Tombstone with a version 5 `id` and a `policy.kind` of `retention` is not the one that the table in section 3.1 gives. The name of an Event read from a source has a key that only the connector knows, so its `id` is not checked. | [3.1](#31-identifiers) |
| `version-pointer` | The `ocfl_object` of an `embedded` pointer is not `urn:uuid:` + the Version's `document_id`, or its `path` is longer than 255 bytes in UTF-8. Or the `digest` in an `embedded` Event is not that of the target's own `content`. | [4.3](#43-version), [4.5](#45-event), [7.3](#73-filled-and-empty-versions) |
| `version-numbers` | The pointers of two embedded Versions of a Document name the same OCFL version, the pointer record with the higher number has the lower `seq`, or, in an unfiltered run, the numbers do not start at `v1` or have a gap. This applies also when `scope.content` is `omitted`. | [7.2](#72-objects-and-their-inventories) |
| `edge-ends` | An Edge's `subject_id` and `object_id` are the same. | [4.4](#44-edge) |

**References.** The table gives every field that names a record, and the types
the record can have.

| Field | Names |
|---|---|
| Document, Event and Person `source_id` | Source |
| Version `document_id` | Document |
| Version `access[].person_id` | Person |
| Edge `subject_id` and `object_id` | Version |
| Edge `decided_by.person_id` | Person |
| Edge `evidence[].record_id` | Any type |
| Event `actor_id` and `recipients[]` | Person |
| Event `target_id` | Version or Document; any type when `action` is `relabeled`, and Version only when it is `embedded` |
| Decision `subject_id` | Version, Document or Event |
| Decision `reason.stated_by` | Person |
| Decision `reason.evidence[].record_id` | Any type |
| Tombstone `target_id` | Version |
| Tombstone `actor_id` | Person |
| `manifest.json` `actor_id` | Person |

| Check | Fails when | Section |
|---|---|---|
| `reference-found` | In an unfiltered export, a field names a record that is not in the series so far. | [6.3](#63-scope) |
| `reference-type` | The record a field names has a type the table does not give. | [4](#4-record-types) |
| `reference-order` | A record names a record that does not come before it, or `manifest.json` names one whose `seq` is not lower than `tree.size`. Not made on a run in which `tree-seq` failed. | [3.5](#35-the-record-tree), [6.2](#62-manifestjson) |
| `filter-parent` | In a filtered export, a Version's Document, a Document's Source or the target of an `embedded` Event is not in the series so far. | [6.3](#63-scope) |

**The record tree.** These checks are the reader's check of
[6.4](#64-the-record-tree-in-an-export) and the rules of
[3.5](#35-the-record-tree).

| Check | Fails when | Section |
|---|---|---|
| `tree-schema` | A line of `tree.jsonl` is not one I-JSON object that its schema accepts, or the file breaks a rule that `record-json` checks for a records file. | [6.4](#64-the-record-tree-in-an-export) |
| `tree-seq` | Two records have the same `seq`, or a record's `seq` is lower than its export's `tree.base` or not lower than its `tree.size`. | [3.5](#35-the-record-tree), [6.4](#64-the-record-tree-in-an-export) |
| `tree-omitted` | An export with no `filter` has no record at a position that it covers. | [6.3](#63-scope), [6.4](#64-the-record-tree-in-an-export) |
| `tree-lines` | The lines of `tree.jsonl` are not those that section 6.4 asks for. | [6.4](#64-the-record-tree-in-an-export) |
| `tree-root` | The root that the records and the lines give is not `tree.root`. | [6.4](#64-the-record-tree-in-an-export) |
| `tree-base` | `tree.base` is higher than `tree.size`, is not 0 in a full export, or is not the `tree.size` of the export before in an incremental one. Or the root of the first `tree.base` records is not the `tree.root` of the export before. | [6.4](#64-the-record-tree-in-an-export) |
| `tree-time` | A record's `recorded_at` is earlier than that of a record before it. | [3.5](#35-the-record-tree) |
| `tree-checkpoint` | The person who runs the validator gave it a checkpoint of the cell, and an export of the run does not agree with it. For a checkpoint whose root no export of the run lets the validator compare, the check is not made. | [6.4](#64-the-record-tree-in-an-export) |

`tree-lines` is not made on an export in which `tree-seq` or `tree-omitted`
failed, and `tree-root` is not made on one in which `tree-lines` failed.
`tree-time` is not made on a run in which `tree-seq` failed.

**Labels, later embedding and Tombstones.** `relabel-target`, `embed-target`,
`tombstone-target`, `tombstone-hold`, `tombstone-policy` and `tombstone-early`
follow the records in their order, so they are not made on a run in which
`tree-seq` failed.

| Check | Fails when | Section |
|---|---|---|
| `relabel-names` | A label name is in both `set` and `unset`. | [4.5](#45-event) |
| `relabel-target` | A `relabeled` Event gives a `hold` label to a record that is not a Version or a Document. | [4.5](#45-event) |
| `embed-target` | The target of an `embedded` Event already has an `embedded` pointer at the Event's position, or a Tombstone that targets the same Version comes before the Event. | [4.5](#45-event) |
| `tombstone-time` | A Tombstone's `occurred_at` is later than its `recorded_at`. | [4.8](#48-tombstone) |
| `tombstone-target` | The target of a Tombstone does not have an `embedded` pointer at the Tombstone's position, or a Tombstone with the same `method` for the same Version comes before it. | [4.8](#48-tombstone) |
| `tombstone-hold` | The target Version or its Document has a `hold` label at the Tombstone's position. | [4.8](#48-tombstone) |
| `tombstone-policy` | `policy.kind` is `retention`, and the target has no `retention` label at the Tombstone's position or the label's `policy` is not the `reference`. | [4.8](#48-tombstone) |
| `tombstone-early` | `policy.kind` is `retention`, and the Tombstone's `occurred_at` is earlier than the label's `delete_after`. | [4.8](#48-tombstone) |

**The series.**

| Check | Fails when | Section |
|---|---|---|
| `series-links` | Two exports that are not copies ([8.1](#81-input-and-result)) have one `export_id`, or the `previous_export_id` links of an export lead back to it. This check is made on all the exports given, before they are put into runs. | [6.2](#62-manifestjson), [6.3](#63-scope) |
| `series-cell` | An export and the one before it have different `cell_id`s. | [6.3](#63-scope) |
| `series-scope` | One of them has a `filter` and the other has none, or their `content` differs. | [6.3](#63-scope) |
| `series-time` | An export's `created_at` is earlier than that of the one before it, or is the same while their `tree.size`s differ. Or a record in the export has a `recorded_at` that is not later than the `created_at` of the one before. | [3.5](#35-the-record-tree), [6.3](#63-scope) |

**The content.** These checks apply to a run whose `scope.content` is
`included`, except `content-corrupt`, which also applies to a `referenced`
pointer the validator fetched.

| Check | Fails when | Section |
|---|---|---|
| `ocfl-valid` | The storage roots of the run, put together in order, are not a valid OCFL 1.1 storage root. | [7.3](#73-filled-and-empty-versions), [7.4](#74-the-storage-root-of-an-incremental-export) |
| `ocfl-layout` | The three files of the storage root are not as section 7.1 gives them, an object is not where the layout places it, an export does not hold the three files that section 7.4 asks for in the root of each object that gained a version, as they are after its new versions, or an export's storage root holds something else, such as the directory of a version that an earlier export holds. An inventory or its digest file in the directory of a version that the export adds is for `ocfl-inventory`. | [7.1](#71-the-storage-root-in-an-export), [7.4](#74-the-storage-root-of-an-incremental-export) |
| `ocfl-inventory` | An inventory has a value that section 7.2 does not give, or escapes a character it need not. Or a version directory lacks an inventory or its digest file where section 7.2 asks for them, has either of them where it does not, or has an inventory that is not the object's inventory as it was when that version was the head. | [7.2](#72-objects-and-their-inventories) |
| `ocfl-versions` | The pointers of a Document's embedded Versions and the OCFL versions of its object do not match one to one. | [7.2](#72-objects-and-their-inventories) |
| `ocfl-state` | A version is filled where it must be empty or the reverse, or its `state` is not the pointer's `path` under the pointer's `digest`. | [7.3](#73-filled-and-empty-versions) |
| `content-missing` | A Version's content state is *missing*. | [6.6](#66-content-states) |
| `content-corrupt` | A Version's content state is *corrupt*. | [6.6](#66-content-states) |

### 8.4 A run that is not whole

A reader can hold an incremental export and not the exports before it. The
validator still checks what it has. It does not make these checks, and the
result is therefore *incomplete* or *invalid*, never *valid*:

- `tree-base`, `series-cell`, `series-scope` and `series-time`, for the first
  export of the run against the one before it;
- `reference-found`, `reference-type`, `reference-order` and `filter-parent`,
  for a field that names a record the run does not hold. The record can be in an
  export the reader does not have;
- `record-id-unique`, against the exports the reader does not have;
- `tree-time`, against the records of those exports;
- the checks on labels, later embedding and Tombstones, for a target or a
  target's Document that the run does not hold;
- `version-pointer`, for an `embedded` Event whose target the run does not
  hold;
- `version-numbers` and the `ocfl-` checks, for a Document that the run does
  not hold, against its Versions in exports the reader does not have. An
  unfiltered run that holds a Document holds all its Versions, and the
  `embedded` Events that target them, up to the run's last export, because a
  Document is never in a later export than any of these.

For a record the run does hold, the effective labels and the effective pointer
are known, unless a filter left out an Event that section 6.3 requires. A
`relabeled` or an `embedded` Event comes after its target, so it is in the
export that holds the target or in a later one.

A run can hold an `embedded` Event and not its target. The content state of that
Version, `version-numbers` and the `ocfl-` checks then use the Event alone: its
`target_id` is the Version's `id`, its pointer has the digest, and `ocfl_object`
names the Document.

### 8.5 Checks across runs of one cell

A reader can hold two series of one cell, for example a full export from each
month. A cell has one record tree, so each run checks the other, as far as
their records and lines cover the same positions. The note `cell-not-compared`
([8.6](#86-notes)) says where they do not. `cell-tree`, `cell-checkpoint` and
`cell-filter-kept` are not made on a run in which a check of the record tree
failed.

| Check | Fails when | Section |
|---|---|---|
| `cell-record` | Two records in different runs have the same `id` and are not the same JSON value. A record is never rewritten. | [2](#2-serialization) |
| `cell-tree` | Two runs have different records at one position, or a line of `tree.jsonl` in one run has another hash than the records and lines of the other run give for the same positions. | [3.5](#35-the-record-tree) |
| `cell-checkpoint` | An export in one run does not agree with the checkpoint that an export in the other run gives. The roots are compared where section 6.4 says that a reader can. | [6.4](#64-the-record-tree-in-an-export) |
| `cell-filter-kept` | A run has a `relabeled` or an `embedded` Event or a Tombstone at a position that a filtered run covers and has no record for, and the filtered run has the record it targets. | [6.3](#63-scope) |
| `cell-destroyed` | A Tombstone has a `recorded_at` later than an export's `created_at` and an `occurred_at` that is not. This check is also made inside one run. | [7.3](#73-filled-and-empty-versions) |

### 8.6 Notes

These are intended gaps or facts for the person who reads the report. None is
an error.

| Note | Meaning | Section |
|---|---|---|
| `content-destroyed` | A Version's content state is *intentionally destroyed*. | [6.6](#66-content-states) |
| `content-fingerprint` | The state is *fingerprint only*. | [6.6](#66-content-states) |
| `content-external` | The state is *unverified external*. | [6.6](#66-content-states) |
| `content-omitted` | The state is *intentionally omitted*. | [6.6](#66-content-states) |
| `reference-omitted` | In a filtered export, a field names a record that the run does not hold: it is *not in this export*. | [6.3](#63-scope) |
| `checkpoint-reach` | The largest checkpoint whose root was compared with a run has a lower `size` than the run's last export. The note gives both numbers. The checkpoints show nothing about the records from that `size` on. | [6.4](#64-the-record-tree-in-an-export) |
| `cell-not-compared` | Two runs of a cell end at different sizes, and the run with the larger one does not give the root for the smaller one. `cell-checkpoint` then did not compare these roots. Unless the comparisons with other runs rule it out, the two runs can have different records that no check finds. | [6.4](#64-the-record-tree-in-an-export) |
| `ocfl-warning` | An OCFL validator gave a warning, such as the one for a version with no `user` or for a version directory with no inventory. | [7.2](#72-objects-and-their-inventories) |

A validator MAY add notes of its own, for example where an export departs
from a SHOULD.

### 8.7 What a valid export does not show

Some rules bind the writer, and an export does not hold what a reader would
need to check them. A validator cannot tell:

- whether the records are the cell's real history. If the reader has a
  checkpoint of the cell from somewhere else and gives it to the validator
  (`tree-checkpoint`), this is known for the records below the checkpoint's
  `size` and not for later ones. The note `checkpoint-reach` gives the numbers;
- whether `created_at`, `scope` and the other fields of `manifest.json` that
  the record tree does not cover are as the cell wrote them;
- whether two runs of one cell have the same history, where the note
  `cell-not-compared` says that their roots were not compared, and the
  comparisons with other runs do not show it;
- whether a filter left out a `relabeled` or an `embedded` Event or a Tombstone
  that targets a record in the series, which section 6.3 forbids. The validator
  sees only that a position has no record, unless another run has it
  (`cell-filter-kept`);
- in a filtered run, whether a check that needs a record the filter left out
  would pass. The note `reference-omitted` shows where that is so;
- whether text was kept as the source gave it, whether a `salt` is random,
  and whether an `occurred_at` is true;
- whether a record that was read from a source has the `source_id` it must
  have, and whether the name behind a version 5 `id` is right where `id-name`
  does not cover it;
- whether a cell wrote a `relabeled` Event between destroying content and
  writing the Tombstone ([7.3](#73-filled-and-empty-versions));
- whether the cell destroyed what a Tombstone says it destroyed, or anything
  else about the cell's own store ([7.5](#75-the-cells-own-store)).

## Not yet specified

v0.1 leaves these parts open:

- **Encryption in the cell's store:** the cipher, the form of the stored
  bytes and where the keys are kept ([7.5](#75-the-cells-own-store)).
- **Export encryption:** an export is defined here in the clear. Encrypting
  one with the customer's key, for storage or transfer, wraps the whole bag
  and is not specified.

## Open questions

1. **Filters are described in prose only.** `scope.filter` says that records
   were left out and describes them for a person. A reader cannot tell from
   the export which rule chose them. A filtered export also discloses how
   many records it left out, the position of each, between which times it was
   written, and its identifier if a record in the export refers to it
   ([6.4](#64-the-record-tree-in-an-export)).
2. **Things that change.** v0.1 cannot record these changes:
   - A connector was upgraded ([4.1](#41-source)).
   - A person's display name changed ([4.6](#46-person)).
   - A file was renamed or moved, or its access list changed, and the source made
     no new version ([4.3](#43-version)). A `shared_link` Event says that a file
     was shared, and does not give the new access list.
   - A file was deleted in the source.
   - A new version of a rule finds another `similarity` ([4.4](#44-edge)).

   A record is never rewritten, and the identifier of a second record for the
   same thing would be that of the first. An Event could carry the new values, as
   a `relabeled` one does for labels.
3. **The same person in two Sources.** Two Sources produce two Person records
   for one human. v0.1 has no record that links them.
4. **Signed checkpoints.** A checkpoint shows nothing about who made it or
   when. v0.1 does not define a signature, which would stop an outsider from
   forging one, or a timestamp from a third party, which would also stop the
   cell's operator from rewriting the records before it. Either can cover the
   checkpoint as it is.
5. **Content in a filtered export.** A filtered export holds records only.
   To carry content, the object of a Document with a left-out Version could
   give that Version an empty OCFL version, as
   [7.3](#73-filled-and-empty-versions) does for destroyed content. The export
   would then disclose how many embedded Versions each Document has.
6. **A small export for an older checkpoint.** A filtered export that holds few
   records can be compared with few of the cell's older checkpoints
   ([6.4](#64-the-record-tree-in-an-export)). The manifest's `tree` could list
   sizes at which the lines of `tree.jsonl` end, as they do at `tree.base`. A
   cell could then prove a record to someone who holds any one of its
   checkpoints, with at most 19 lines more for each size in a cell of 1,000,000
   records.
