# Axiomatic design

This document says what Mekoria must do, what we chose for each of these, and which
choice has an effect on which requirement. Read it before you change a part of the
design: it shows what else you have to check.

It uses the terms of Nam P. Suh's *Axiomatic Design*:

- A **customer need** (CN) is what the customer wants, in the customer's words.
- A **functional requirement** (FR) is what the system must do for that. It does not
  say how.
- A **design parameter** (DP) is what we chose to satisfy one FR.
- A **constraint** (C) limits every DP.

Two axioms judge a design. The first says that each FR can be satisfied without an
effect on another. The second says that, of the designs for which this is so, the
best one is the one that is most likely to work.

A **design matrix** has a row for each FR and a column for each DP. `X` marks the DP
that was chosen for the FR, and `x` another DP that has an effect on it.

- If all the marks are on the diagonal, the design is *uncoupled*: the DPs can be
  chosen in any order.
- If they are on and below it, the design is *decoupled*: it works when the DPs are
  chosen from left to right.
- A mark above it, written `(x)`, makes a *coupling*: two choices that each have an
  effect on the other's requirement. This document says why each one is there.

The [spec](../spec/spec.md) has the rules of the format, and the
[decision records](decisions/) have the options that we did not take. Neither is
repeated here.

## Customer needs

| | Need | Source |
|---|---|---|
| CN1 | Know which version of a document we sent, and why. | [README](../README.md) |
| CN2 | Show this to someone who does not trust us. | [0002](decisions/0002-record-tree.md), [0004](decisions/0004-plain-digest.md) |
| CN3 | Nobody outside can read our data, also not the vendor. | README, "They exploit it. We can't." |
| CN4 | Read our data without the vendor. | README, Read |
| CN5 | Keep working without the vendor. | README, Cut-off |
| CN6 | Leave, and take everything with us. | README, Leave |
| CN7 | Nobody but us changes the software that we run. | README, Push |
| CN8 | Destroy a file when a person asks for it or a policy says so, and not while a legal hold covers it. | spec [3.4](../spec/spec.md#34-labels), [4.8](../spec/spec.md#48-tombstone) |
| CN9 | Nobody sees a document here that they cannot see in its source. | [SECURITY.md](../SECURITY.md) |
| CN10 | Not lose all this when a computer is lost. | [core](../core/README.md#the-directories-and-their-backup) |

## Constraints

| | Constraint | Source |
|---|---|---|
| C1 | The system runs in the customer's environment, and calls nothing outside an allowlist that the customer can inspect. | README, Cut-off |
| C2 | It never asks the vendor for permission to run. | README, Cut-off |
| C3 | The open parts build and run with no proprietary part, and a proprietary part writes only the open formats. | [0001](decisions/0001-open-core.md) |
| C4 | A record is never rewritten or removed. | spec [2](../spec/spec.md#2-serialization) |
| C5 | A text from a source is kept as the source gave it. | spec 2 |
| C6 | A program can be killed and the power can fail at any time, and every FR still holds after the next start. | [core](../core/README.md#what-the-store-guarantees) |

CN3 and CN5 have no FR of their own. C1 and C2 satisfy them, because no DP may break
one of these.

## The system

| | Requirement | Design parameter | Needs | Status |
|---|---|---|---|---|
| FR1 | Keep what the cell learned, in an order, so that a later change to any of it can be noticed. | DP1: eight types of records, each with a position in one record tree (spec 2 to 5, [0002](decisions/0002-record-tree.md)) | CN1, CN2 | works |
| FR2 | Learn from the sources which versions exist, and what people did with them. | DP2: connectors that say what they found, and one SDK that makes the records (`mekoria.sdk`) | CN1 | versions in a folder only |
| FR3 | Keep the bytes of the versions that matter. | DP3: an OCFL store in which each content has a key of its own (spec 7.5) | CN1, CN8 | works on a local disk |
| FR4 | Destroy the bytes of a version, only when that is allowed, and say so. | DP4: a new master key for all the other contents, and a Tombstone ([0005](decisions/0005-content-keys.md)) | CN8 | works for the store, not for its exports |
| FR5 | Give all of it, or a part, to someone in a form that they can read without Mekoria. | DP5: exports, which are BagIt bags with JSON Lines and OCFL (spec 6 and 7) | CN2, CN4, CN6 | works from Python; there is no command, and the store writes no filtered ones |
| FR6 | Let that person check it without trusting the one who gave it. | DP6: a validator that reads exports only, and checkpoints that the reader keeps elsewhere (spec 8 and 3.6) | CN2 | works; a checkpoint is not signed |
| FR7 | Say which version was sent, and why. | DP7: rules that connect versions with events, and questions to a person for the rest | CN1 | not built |
| FR8 | Show each person only what the sources let them see. | DP8: the access lists of the sources, as permissions of the cell | CN9 | not built |
| FR9 | Change the software only when the customer decides, and show which public source it was built from. | DP9: releases that the customer pulls, with an attestation ([releasing](releasing.md)) | CN7 | the Python package only |
| FR10 | Continue a cell from a copy of it. | none | CN6, CN10 | open |
| FR11 | Take back a claim that was wrong. | none | CN1, CN2 | open |

### Matrix

| | DP1 records | DP2 connectors | DP3 content | DP4 destruction | DP5 exports | DP6 validator | DP7 answers | DP8 access | DP9 releases |
|---|---|---|---|---|---|---|---|---|---|
| FR1 keep | X | | (x) | | (x) | | | | |
| FR2 learn | x | X | | | | | | | |
| FR3 bytes | x | x | X | | | | | | |
| FR4 destroy | x | | x | X | (x) | | | | |
| FR5 give | x | | x | x | X | | | | |
| FR6 check | x | | | | x | X | | | |
| FR7 answer | x | x | x | | | | X | | |
| FR8 show | x | x | | | x | | x | X | |
| FR9 change | | | | | | | | | X |

The design has three couplings, and is decoupled apart from them. The rows FR7 and
FR8 are what we expect, because their DPs do not exist yet. FR10 and FR11 are not in
the matrix: see [Open points](#open-points).

- **The column DP1** is the widest one. Every part reads or writes records, so a
  change to the format can reach all of them. This follows from C3.
- **FR3 and DP2.** Only a connector can read the bytes, and the source can lose
  them. What the cell did not copy in time is gone.
- **FR4 and DP3.** One content can be destroyed alone because no two contents have
  the same key. Two versions with the same bytes are therefore stored twice.
- **FR5 and DP4.** An export leaves out the content that was destroyed, and no
  content is destroyed while an export reads it.
- **FR8 and DP5, DP7.** Someone can read a document through an answer or through an
  export. Both need the permissions, so choose DP8 before the first user interface
  for more than one person.

### The three couplings

**A record names the storage of its bytes (FR1 and DP3).** The content pointer of a
Version has the number of an OCFL version, and these numbers have no gap and follow
the order of the records (spec [7.2](../spec/spec.md#72-objects-and-their-inventories)).
So the record is not complete before its place in the store is known, and its place
depends on the records before it. The store chooses the number in the transaction
that writes the record, while no other program can write. For the same reason a
filtered export cannot have content: leaving out a version would leave a gap. A
pointer with the digest and the file name only would remove the coupling, and would
change the spec.

**An export has an effect on the time of the next record (FR1 and DP5).** The time
`recorded_at` says when a record was written. It also says on which side of an export
the record is, so it must be later than that of the last export and never earlier
than that of the record before (spec [3.5](../spec/spec.md#35-the-record-tree)). If
the clock is wrong once and shows a later year, every later record says that year
too, until the real time has passed it. The positions already say what an export
covers. A rule that uses only them would remove the coupling, and would change the
spec.

**An export keeps what was destroyed later (FR4 and DP5).** An export is not
encrypted, and cannot change. The exports with content that the cell wrote before a
destruction still have the file, and a series needs all of its exports. So FR4 is
satisfied only when someone starts a new series after the destruction and removes the
old one. The store does not say which exports have the file.

## The format

The parts of DP1 and DP5 that the spec defines:

| | Requirement | Design parameter |
|---|---|---|
| F1 | Describe sources, documents, versions, their relations, events and people. | Six types of records (4.1 to 4.6) |
| F2 | Give the same thing the same name each time it is read. | Ids that are made from what the source says (3.1) |
| F3 | Say why, and whether a person said it or software inferred it. | The type Decision, with two forms of a reason (4.7) |
| F4 | Fix the order of the records, so that a change is noticed. | `seq`, `salt` and the record tree (3.5) |
| F5 | Say what changed about a record later. | `relabeled` and `embedded` Events, and Tombstones (3.4, 4.5, 4.8) |
| F6 | Say when something happened, and when the cell wrote it down. | `occurred_at` and `recorded_at` (3) |
| F7 | Say which bytes a version has. | The content pointer with its digest (4.3) |
| F8 | Let common tools read and check the files. | BagIt and OCFL (6.1, 7) |
| F9 | Give a part, or only what is new, and say what is missing. | The scope, the series, and the hashes in `tree.jsonl` (6.3, 6.4) |

| | F1 | F2 | F3 | F4 | F5 | F6 | F7 | F8 | F9 |
|---|---|---|---|---|---|---|---|---|---|
| F1 describe | X | | | | | | | | |
| F2 same name | x | X | | | | | | | |
| F3 why | x | | X | | | | | | |
| F4 order | | | | X | | | | | |
| F5 later changes | x | | | x | X | | | | |
| F6 time | | | | x | | X | | | (x) |
| F7 which bytes | | | | x | x | | X | (x) | |
| F8 common tools | | | | | x | | x | X | |
| F9 a part | x | | | x | x | x | | x | X |

The two marks above the diagonal are the first two couplings of the system. F4 does
not depend on any type of record, so a new type does not change the tree.

## The store

The parts of FR1 to FR5 that `core/` satisfies:

| | Part of | Requirement | Design parameter |
|---|---|---|---|
| S1 | FR1 | No program of the cell changes or removes a record. | A database role that can only add, and a store that does not open with a stronger one (`_refuse_a_writer`) |
| S2 | FR1 | The records have one order with no gap, also when several programs write. | One lock for writers, the last position plus one, and a foreign key to the position before (`_writing`, `tables.sql`) |
| S3 | FR1 | Each record says when it was written, and these times do not go back. | The clock, or the time of the last record or export if that is later (`_next`) |
| S4 | FR1 | Each record follows the spec. | The models of the package, and a check of the references (`_check`) |
| S5 | FR1 | A change by someone with more rights can be noticed. | The hash of each record, saved with it and compared for each export (`_intact`, `_refuse_another_series`) |
| S6 | FR2 | Reading a source again adds nothing. | The ids of F2, and one row for each id |
| S7 | FR2 | A source is continued with nothing left out. | A cursor that is saved last, and only if nothing was skipped (`run`) |
| S8 | FR3 | A stored file says nothing to someone without the key. | AES-256-GCM with a random key for each content, and a master key outside the database (`sealing.py`, `keys.py`) |
| S9 | FR3 | Anyone can check the stored files for damage without the key. | OCFL objects whose digests are those of the encrypted bytes (`content.py`) |
| S10 | FR3 | A content is in the store exactly when its record is. | The file first, then the record and the key in one transaction, and a note that the next writer uses to clean up (`content.py`, `vault.py`) |
| S11 | FR4 | Nobody can read a destroyed content, also not with an older copy of the database. | The other keys are encrypted with a new master key, and the old one is destroyed (`vault.py`) |
| S12 | FR4 | Content under a hold stays. Before the end of its retention, only a deletion request destroys it. | The labels at that moment, from the records, and the clock (`_check_destruction`) |
| S13 | FR5 | An export has everything up to one moment, and fits the exports before it. | The end of the export is chosen under the lock for writers, and saved (`export`) |

| | S1 | S2 | S3 | S4 | S5 | S6 | S7 | S8 | S9 | S10 | S11 | S12 | S13 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| S1 no change | X | | | | | | | | | | | | |
| S2 order | x | X | | | | | | | | | | | |
| S3 time | | x | X | | | | | | | | | | (x) |
| S4 follows the spec | | x | | X | | | | | (x) | | | | |
| S5 change noticed | | x | | | X | | | | | | | | |
| S6 nothing twice | | x | | | | X | | | | | | | |
| S7 nothing left out | | | | | | x | X | | | | | | |
| S8 secret | | | | | | | | X | | | | | |
| S9 check without key | | | | | | | | x | X | | | | |
| S10 both or none | | x | | | | | | x | x | X | | | |
| S11 destroyed | | x | | | | | | x | | x | X | | (x) |
| S12 held | | x | x | | | | | | | | | X | |
| S13 complete | | x | x | | x | | | x | x | | x | | X |

The three marks above the diagonal are the three couplings of the system.

- **The column S2** is the widest one here. While a store has the lock, nothing that
  it read can change: a name that a record refers to, an id that exists, a label, the
  last number in an OCFL object. If you replace the lock, for example to let two
  programs write at the same time, check every row with a mark.
- **S2 and the rights of S1.** A program that could delete the last row would free its
  position, and another record would get it.
- **S12 and S3.** The time of a Tombstone comes from S3. It is that of the last
  record if the clock was ahead once, so it does not show that a retention is over.
  The store reads the clock again for that.
- **S11 and S10.** One place, `_finish`, finishes what a killed program left, for
  both. It first removes files that have no record, and then finishes a destruction.

## An export

FR5 and FR6 in the `mekoria` package:

| | Part of | Requirement | Design parameter |
|---|---|---|---|
| E1 | FR5 | A part of the records can be left out, without hiding that. | A filter, and the rules for what must stay with what (`RecordFilter`, `_choose`) |
| E2 | FR5 | A reader can place each record in the record tree. | The hashes of the parts that the export does not hold (`_Leaves`) |
| E3 | FR5 | Common tools can read the files and check them. | BagIt, JSON Lines and OCFL (`_Files`, `_Inventory`, `_write_tags`) |
| E4 | FR6 | A mistake in the writer does not hide in the validator. | The validator does not use the models, the reader or the writer |
| E5 | FR6 | Each rule of the spec that an export can show is checked. | One named check for each rule (`mekoria.validate`, spec 8.3) |
| E6 | FR5 | An export that has its name is complete and valid. | It is written beside its place, validated, flushed and then renamed (`write_export`) |
| E7 | FR6 | Someone outside can tell that the records are those of the cell. | A checkpoint that they got earlier (`mekoria.validate.checkpoint`) |

| | E1 | E2 | E3 | E4 | E5 | E6 | E7 |
|---|---|---|---|---|---|---|---|
| E1 left out | X | | | | | | |
| E2 place | x | X | | | | | |
| E3 common tools | x | x | X | | | | |
| E4 no shared mistake | | | | X | | | |
| E5 each rule | x | x | x | x | X | | |
| E6 complete | | | x | | x | X | |
| E7 those of the cell | | x | | | | | X |

This part is decoupled.

- **E4 is satisfied in part only.** The validator and the writer share `tree.py`,
  `rules.py`, `bag.py` and `values.py`. A mistake in the hashes of the tree would be
  in both. The tests therefore compute the tree a second time, from RFC 9162 and
  with another JSON library (`python/tests/spec_support.py`).
- **E6 and E5.** The writer calls the validator, so a new check can refuse an export
  that could be written before.

## What must go right outside the code

The second axiom asks how likely it is that a DP works. These ones need something
that the code does not check. Each one is a reason to prefer another DP if there is
one.

| DP | What must be so | What happens if not |
|---|---|---|
| S11 | No backup and no snapshot of the disk has an older master key. A person leaves the directory out of both, and replaces their own copy after each destruction. | Someone with the older key and an older copy of the database can read what was destroyed. |
| DP4 | A person removes the exports that were written before the destruction. | The file is still there, not encrypted. |
| S8 | Someone keeps a copy of the master key. | The stored content is lost with the disk. The exports with content are the only other copy. |
| E7 | The reader got a checkpoint from the cell before the question came up. | The export can be valid and still not be the cell's real history. The validator does not say that no checkpoint was given. |
| S1 | No other software uses the role of the app, and no other role connects to the database. | It can add a row that is no valid record, or keep the lock for writers. |
| S3 | The clock of the computer is right. | One time in the future stays in all the later records, with no message. |
| S6 | The text that names the account of a source is the same each time. | Every document of the source is there a second time, and cannot be removed. |
| S7 | Each thing that a connector finds fits the types of records. | The run fails, and so does the next one. What comes after it is never read. |
| S10, E6 | The disk keeps what it was told to flush. | After a power loss, a record can be there without its content, or an export without all of its files. |

## Open points

These come from the matrices and from a review of the design. None is decided.

1. **FR10 has no DP.** A store whose database was restored from an older backup works,
   and writes other records at positions that an older export has already. The
   validator then says `invalid` for the two together, as it does for a forged one.
   No code makes a store from an export, and decision 0001 promises import tools.
2. **FR11 has no DP.** An Edge that a rule wrote by mistake stays. A `relabeled` Event
   can give it a label of the cell's own, such as `x-withdrawn`, but the spec does not
   say what that means, so another reader still takes the Edge for right. A Decision
   cannot name an Edge or another Decision. This matters before DP7 writes the first
   Edge.
3. **DP8 needs an access list that is up to date.** A Version has the list at the time
   when its record was written. If an access is removed in the source and the source
   makes no new version, the cell does not learn it.
4. **The first two couplings can only be removed in the spec.** That is cheaper before
   a cell with real records exists, as it was for the record tree.
5. **Nothing sends a checkpoint away from the cell.** Without that, E7 depends on a
   person who thinks of it.
6. **"Read-only" after a license ends is not defined.** An export and a destruction
   both write to the database. CN6 and CN8 need them to work then too.

## When you change something

1. Find the FR. If there is none, add one, and name the need that it serves. An FR
   with no need is a reason to stop.
2. Write the FR without its solution. If it names a tool or a file, it is a DP.
3. Choose one DP for it. If the new DP satisfies two FRs, check whether each can
   still change alone.
4. Go down the column of the DP that you change. Each mark is an FR to check.
5. Fill the row of the new FR from the code. A mark above the diagonal needs a
   reason in this document, or another DP.
6. If the choice is hard to undo, surprising, and had a real alternative, write a
   [decision record](decisions/) too.
