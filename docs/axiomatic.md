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
| FR2 | Learn from the sources which versions exist, and what people did with them. | DP2: connectors that say what they found, and one SDK that makes the records (`mekoria.sdk`) | CN1 | versions in a folder, and files in the sent mail of Gmail and of hosted servers ([0008](decisions/0008-sent-mail.md)) |
| FR3 | Keep the bytes of the versions that matter. | DP3: an OCFL store in which each content has a key of its own (spec 7.5) | CN1, CN8 | works on a local disk |
| FR4 | Destroy the bytes that the cell keeps of a version, only when that is allowed, and say so. | DP4: a new master key for all the other contents, and a Tombstone ([0005](decisions/0005-content-keys.md)) | CN8 | works for the store; a person removes the exports and the backups that have the file |
| FR5 | Give all of it, or a part, to someone in a form that they can read without Mekoria. | DP5: exports, which are BagIt bags with JSON Lines and OCFL (spec 6 and 7) | CN2, CN4, CN6 | works from Python; there is no command |
| FR6 | Let that person check it without trusting the one who gave it. | DP6: a validator that reads exports only, and checkpoints that the reader keeps elsewhere (spec 8 and 3.6) | CN2 | works; a checkpoint is not signed |
| FR7 | Say which version was sent, and why. | DP7: rules that connect versions with events, and questions to a person for the rest | CN1 | the store finds the events about the same bytes, and the file of the cell that a sent copy was made from ([0009](decisions/0009-equal-text.md)), and works out the questions to a person ([0010](decisions/0010-questions.md)), also about two files whose names differ only in the version ([0011](decisions/0011-version-names.md)), and the timeline of a file ([0014](decisions/0014-the-timeline.md)); no app shows them |
| FR8 | Show each person only what the sources let them see. | DP8: the access list that each source gave last, kept by the store, and row-level security for the role of the readers ([0006](decisions/0006-access-lists.md)), also for the links and the reasons of people ([0012](decisions/0012-claims-in-the-reader.md)), and a second Decision about the file if a person shares a reason ([0013](decisions/0013-shared-reasons.md)) | CN9 | works in the store; the connector for sent mail gives access lists, the one for a folder gives those that the caller writes, and no app gives principals |
| FR9 | Change the software only when the customer decides, and show which public source it was built from. | DP9: releases that the customer pulls, with an attestation ([releasing](releasing.md)) | CN7 | the Python package only |
| FR10 | Continue a cell from a copy of it. | DP10: a series of exports, and a copy of the directory of the content, which also has the keys and a log of every record ([0007](decisions/0007-restore.md)) | CN6, CN10 | works from Python; there is no command, and nothing makes the copies |
| FR11 | Take back a claim that was wrong. | DP11: the label `withdrawn`, which only a `relabeled` Event gives, and only to an Edge, a Decision or an Event (spec [3.4](../spec/spec.md#34-labels)) | CN1, CN2 | works in the format and the store |

### Matrix

| | DP1 records | DP2 connectors | DP3 content | DP4 destruction | DP5 exports | DP6 validator | DP10 copies | DP11 withdrawn | DP7 answers | DP8 access | DP9 releases |
|---|---|---|---|---|---|---|---|---|---|---|---|
| FR1 keep | X | | | | | | | | | | |
| FR2 learn | x | X | | | | | | | | | |
| FR3 bytes | x | x | X | | | | | | | | |
| FR4 destroy | x | | x | X | (x) | | (x) | | | | |
| FR5 give | x | | x | x | X | | | | | | |
| FR6 check | x | | | | x | X | (x) | | | | |
| FR10 continue | x | x | x | x | x | x | X | | | | |
| FR11 take back | x | | | | x | | x | X | | | |
| FR7 answer | x | x | x | | | | | x | X | (x) | |
| FR8 show | x | x | x | | x | | | | x | X | |
| FR9 change | | | | | | | | | | | X |

The design has four couplings, and is decoupled apart from them. FR10 comes after FR6,
because a restore takes only exports that the validator calls valid. FR11 comes before
FR7, because DP7 reads the label of DP11.

- **The column DP1** is the widest one. Every part reads or writes records, so a
  change to the format can reach all of them. This follows from C3.
- **FR3 and DP2.** Only a connector can read the bytes, and the source can lose
  them. What the cell did not copy in time is gone.
- **FR4 and DP3.** One content can be destroyed alone because no two contents have
  the same key. Two versions with the same bytes are therefore stored twice.
- **FR5 and DP4.** An export leaves out the content that was destroyed, and no
  content is destroyed while an export reads it.
- **The row FR10** has a mark for every DP before it. A change to any of them can make
  a cell that cannot go on from its copies. So test a restore after such a change.
- **FR10 and DP2.** No copy has the cursors, so each connector reads its source from the
  start after a restore. It finds again what the cell wrote after the last copy, if the
  source still has it.
- **FR10 and DP4.** A destruction makes every older copy of the keys useless. So a copy
  of the content must be made again after each one.
- **FR11 and DP10.** A restore has what the last copy has. If a claim was taken back
  since then, it is there again, with no label.
- **FR8 and DP10.** After a restore, a person sees no Document of a Source until a run
  has read all of it. Nobody sees more than the source allows, so FR8 has no mark in
  this column. But no copy has the maximum age of a list. If that was less than 24
  hours, and the person who restores the cell does not give it again, a list counts for
  up to 24 hours.
- **FR11 and DP5.** A filtered export keeps each `relabeled` Event with its target
  (spec [6.3](../spec/spec.md#63-scope)), so its reader also sees that a claim was
  taken back.
- **FR7 and DP11.** An answer must leave out a withdrawn record (spec 3.4). So DP7
  reads the effective labels of each record that it uses. One withdrawn record has a
  meaning: an Edge `derived_from` of a rule that is withdrawn is the "no" of a person
  ([0010](decisions/0010-questions.md), [0011](decisions/0011-version-names.md)).
- **FR7 and DP3.** The text of a file is read from the content that the cell keeps. So
  a file or a sent copy that no run kept has only its name.
- **FR8 and DP5, DP7.** Someone can read a document through an answer or through an
  export. The candidates for a sent copy and the questions are worked out only from what
  the person can read, so also a missing one tells of no other file. The other parts of DP7
  use every Source: `Store.events` checks no access list, and the rule `equal-text`
  writes its Edges from all the files. So an answer can show a person only what the
  role of the readers gives for that person. This role gives a link or a reason only with
  everything that it names, and no claim that a rule or other software made
  ([0012](decisions/0012-claims-in-the-reader.md)). An export for one person needs a filter
  that asks the access lists, and the store has none yet. A filtered export also holds
  each `relabeled` and `embedded` Event and each Tombstone of a record that it holds,
  whatever the filter says (spec [6.3](../spec/spec.md#63-scope)). It holds no other
  Event that names a recipient whom it leaves out, because the id of a Person confirms
  a guess at the address ([0008](decisions/0008-sent-mail.md)). It holds no Edge, no
  Decision and no Tombstone that names a record which it leaves out, because these say
  something about that record ([0009](decisions/0009-equal-text.md)). A label is
  another matter: if the reason about the send is in the export, it has the `id` of the
  shared one, also if that one is left out. And the export holds a shared reason without
  the send, unless the filter leaves out its label
  ([0013](decisions/0013-shared-reasons.md)).
- **FR8 and DP3.** A reader reads a content through the store of DP3, and sees its key
  only with its Version.
- **FR8 and DP2.** A run takes the lists of a Source as current, if the connector
  gives a version again when its list changes, or gives the lists of all Documents at
  the end of the run. A connector that does neither keeps old lists in force for as
  long as it runs. The list of a file in sent mail names only the account of the
  mailbox, and never changes. The lists of a folder are those that the caller wrote
  for its connector.

### The couplings

CN8 asks for the end of a file, and FR4 covers only the bytes that the cell keeps. The
first two couplings are about the bytes that a person keeps for the cell.

**An export keeps what was destroyed later (FR4 and DP5).** An export is not
encrypted, and cannot change. The exports with content that the cell wrote before a
destruction still have the file, and a series needs all of its exports. So while the
cell keeps such exports, FR4 is satisfied only when someone starts a new series after
the destruction and removes the old one. The store names the exports that can have the
file (`exports_with`).

A cell does not need to keep them. DP10 needs only exports without content, which a
destruction does not change. An export with content is then for the person who gets it.

**A backup keeps what was destroyed later (FR4 and DP10).** A copy of the content from
before a destruction has the file and its key, and the copy of the old master key opens
it. A restore from the two brings the content back, with no Tombstone. It also lacks a
hold that was set since, so the cell can then destroy what the hold covers. FR4 is
satisfied only when a person has replaced both copies after the destruction. The store
cannot do this, because it does not know where the copies are.

**A restore can contradict an export that someone has (FR6 and DP10).** The cell goes on
from one series and a copy of the content. A record that only another series has is
lost, and its position gets another record. The validator then says `invalid` for the
new exports together with those of that series, and the checkpoint of their reader no
longer fits. Nobody changed a record, but the reader cannot see that. FR6 is satisfied
only when a person restores the cell from the series whose last export is the newest, or
from a copy of the content that is at least as new.

**A person is not told what the cell knows from a hidden file (FR7 and DP8).** A question
goes only to someone who can read the sent copy, and rests only on what they can read. So
if the right file is hidden from everyone who can read the copy, the cell asks about a
wrong file or about none, although it can have the right one. If the access lists are
older than their maximum age, it asks nobody. The mark on the other side is that of FR8
and DP7: an answer can show a file. FR8 goes first here. Choose the access lists before
the questions, and after each change of DP7, compare the questions of a cell with those
of one that never had the hidden files (`core/tests/test_triage.py`,
`core/tests/test_series.py`). The answers of other people are the exception:
[0010](decisions/0010-questions.md), [0011](decisions/0011-version-names.md),
[0012](decisions/0012-claims-in-the-reader.md) and
[0013](decisions/0013-shared-reasons.md) say what a person can notice of them.

Version 0.2 of the spec removed two other couplings, of FR1 with DP3 and of FR1 with
DP5: see [The format](#the-format).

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

| | F1 | F2 | F3 | F4 | F6 | F5 | F7 | F8 | F9 |
|---|---|---|---|---|---|---|---|---|---|
| F1 describe | X | | | | | | | | |
| F2 same name | x | X | | | | | | | |
| F3 why | x | | X | | | | | | |
| F4 order | | | | X | | | | | |
| F6 time | | | | | X | | | | |
| F5 later changes | x | | | x | x | X | | | |
| F7 which bytes | | | | x | | x | X | | |
| F8 common tools | | | | x | x | x | x | X | |
| F9 a part | x | | | x | | x | | x | X |

The format is decoupled. F4 does not depend on any type of record, so a new type does
not change the tree. F6 comes before F5, because one rule compares two times: under a
retention policy, the `occurred_at` of a Tombstone must not be earlier than the
`delete_after` of the label (spec [4.8](../spec/spec.md#48-tombstone)). No rule
compares a `recorded_at` or a `created_at` with another time. Only the note
`time-order` says where they disagree with the order of the records
(spec [3.5](../spec/spec.md#35-the-record-tree)).

Version 0.2 of the spec removed two couplings that this matrix had:

- F7 and F8: a content pointer had the number of a version in an OCFL object. Now it
  has only the digest. An export numbers the versions of its objects in the order of
  the records with the pointers (spec
  [7.2](../spec/spec.md#72-objects-and-their-inventories)), and the cell's own store
  numbers its own (spec [7.5](../spec/spec.md#75-the-cells-own-store)).
- F6 and F9: a record had to be later than the last export, so an export had an
  effect on the time of the next record. Now the positions alone say which records an
  export covers (spec [6.3](../spec/spec.md#63-scope)).

## The store

The parts of FR1 to FR5, of FR7, of FR8, of FR10 and of FR11 that `core/` satisfies:

| | Part of | Requirement | Design parameter |
|---|---|---|---|
| S1 | FR1 | No program of the cell changes or removes a record. | A database role that can only add, and a store that does not open with a stronger one (`_refuse_a_writer`) |
| S2 | FR1 | The records have one order with no gap, also when several programs write. | One lock for writers, the last position plus one, and a foreign key to the position before (`_writing`, `tables.sql`) |
| S3 | FR1 | Each record says when it was written. | The clock of the computer, also if it went back (`_next`) |
| S4 | FR1 | Each record follows the spec. | The models of the package, and a check of the references and of the labels that a `relabeled` Event gives (`_check`) |
| S5 | FR1 | A change by someone with more rights can be noticed. | The hash of each record, saved with it and compared for each export (`_intact`, `_refuse_another_series`) |
| S6 | FR2 | Reading a source again adds nothing. | The ids of F2, and one row for each id |
| S7 | FR2 | A source is continued with nothing left out. | One run of a Source at a time, and a cursor that is saved last, and only if nothing was skipped (`_only_run`, `_end_run`) |
| S8 | FR3 | The bytes and the name of a stored file say nothing to someone without the key. | AES-256-GCM with a random key for each content, a master key outside the database, and the name `content` for each file (`sealing.py`, `keys.py`, `content.py`) |
| S9 | FR3 | Anyone can check the stored files for damage without the key. | OCFL objects whose digests are those of the encrypted bytes (`content.py`) |
| S10 | FR3 | A content is in the store exactly when its record is. | The file first, then the record and the key in one transaction, and a note that the next writer uses to clean up (`content.py`, `vault.py`) |
| S11 | FR4 | Nobody can read a destroyed content, also not with an older copy of the database. | The other keys are encrypted with a new master key, and the old one is destroyed (`vault.py`) |
| S12 | FR4 | Content under a hold stays. Before the end of its retention, only a deletion request destroys it. | The labels at that moment, from the records, the clock, and the rules that the validator uses too (`_check_destruction`, `broken_destruction`) |
| S13 | FR5 | An export has every record that the cell had when it began, and fits the exports before it. | The end of the export is chosen under the lock for writers, and saved (`export`) |
| S14 | FR8 | A person sees a Document only by the list that its source gave last, and only if that list is not older than the maximum age. | The list of the last version that the connector gave, written with each new Version, with each new Event about one, and at the end of a run that read all; at that end, instead of it, the list that the connector's `lists_of` gives for each Document of the Source; a time for each Source, saved with the cursor; and row-level security for the role of the readers (`_append`, `_end_run`, `may_read`, `Reader`) |
| S15 | FR5 | An export of a filtered series adds no content that the first export of a new series with the same filter would leave out. | A question to the filter for each Version whose content the export would hold, for its Document and for its Source, and a refusal (`_refuse_hidden_content`) |
| S16 | FR10 | The directory of the content has every record and every key that the database has, and no older database writes to it, except in the case that [0007](decisions/0007-restore.md) names. | An encrypted copy of each key, and an encrypted log with a line for each transaction, on the disk before the database commits; and a comparison of the end of the log and of the first line of that copy with the database before each write (`add_keys`, `log`, `repair`) |
| S17 | FR10 | A new store has every record at its position, and each content or its Tombstone. | One transaction that takes the records from the exports, and the later ones and the keys from the directory of S16, and refuses what does not fit (`restore_store`) |
| S18 | FR7 | The app finds every valid Event about the bytes of a Version, in each Source. | The digest of each Version, saved with its record, and a search by it that leaves out withdrawn Events and checks no access list (`_insert`, `events`) |
| S19 | FR7 | A sent copy is connected with a file of the cell that has the same text, and no rule connects it with a file that has another text. | The exact text of each Office file that the cell keeps, read as a stream with limits, and an Edge whose id has the name of the rule (`read_office`, `Texts.update`) |
| S20 | FR7, FR8 | A person gets the file that a sent copy was most likely made from, and learns nothing of a file that they cannot see. | A comparison with only the files that the role of the readers gives for that person, by their texts or by their names (`Texts.candidates`, `Reader.visible`) |
| S21 | FR7, FR11 | What a person answers is a claim that others can check, counts once, and can be taken back. | An Edge decided by the person, an Edge of the rule that they withdraw in the same transaction, or a Decision with their reason, and one more about the file if they share it; the question has the ids of these records, and labels connect the two Decisions, so that both are withdrawn together; one function withdraws a claim and the shared reasons that are wrong without it ([0010](decisions/0010-questions.md), [0013](decisions/0013-shared-reasons.md); `FileQuestion`, `ReasonQuestion`, `take_back`) |
| S22 | FR7, FR8 | A person is asked only what nothing that they can read answers, only about a file that was sent outside lately, and learns nothing of what they cannot see. | Questions that are worked out for each call from the Versions that the role of the readers gives for that person, from the Events and the Edges about these, and from the names and the folders of the files; and limits of 14 days and five questions (`questions`, `read_name`) |
| S23 | FR7, FR8 | A person sees a link or a reason only if they see everything that it names, but for a shared reason that S24 finds after a move. `get`, `about` and `decisions` never give a withdrawn one, and a missing one tells no more than [0012](decisions/0012-claims-in-the-reader.md) says. | The Documents that a reader must be able to read, written with each record; one function that asks for all of them, for the policy and for the names; no Document for a claim that a rule or other software made; one SQL statement in each of the three methods for a claim and the Events that withdraw it; and only the names and the identifiers of the Persons (`_named`, `may_read_record`, `people`, `Reader`) |
| S24 | FR7, FR8 | A person sees at any time what they can know of the history of a file, and which part of it is a guess. A shared reason whose file was moved is shown only to whom [0014](decisions/0014-the-timeline.md) names. | A list that is worked out for each call: the versions that the role of the readers gives for that person, the sends that S22 connects with them, and the candidates of S20 with their questions; a mark at each entry that says how it is known; and one search for the shared reasons about the same bytes, with the rights of the app and the conditions of 0014 (`timeline`, `_moved`, `_new_place`) |

| | S1 | S2 | S3 | S4 | S5 | S6 | S7 | S8 | S9 | S10 | S11 | S12 | S13 | S14 | S15 | S16 | S17 | S18 | S19 | S20 | S21 | S22 | S23 | S24 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| S1 no change | X | | | | | | | | | | | | | | | | | | | | | | | |
| S2 order | x | X | | | | | | | | | | | | | | | | | | | | | | |
| S3 time | | | X | | | | | | | | | | | | | | | | | | | | | |
| S4 follows the spec | | x | | X | | | | | | | | | | | | | | | | | | | | |
| S5 change noticed | | x | | | X | | | | | | | | | | | | | | | | | | | |
| S6 nothing twice | | x | | | | X | | | | | | | | | | | | | | | | | | |
| S7 nothing left out | | | | | | x | X | | | | | | | | | | | | | | | | | |
| S8 secret | | | | | | | | X | | | | | | | | | | | | | | | | |
| S9 check without key | | | | | | | | x | X | | | | | | | | | | | | | | | |
| S10 both or none | | x | | | | | | x | x | X | | | | | | | | | | | | | | |
| S11 destroyed | | x | | | | | | x | | x | X | | (x) | | | | (x) | | | | | | | |
| S12 held | | x | x | | | | | | | | | X | | | | | (x) | | | | | | | |
| S13 complete | | x | | | x | | | x | x | | x | | X | | | | | | | | | | | |
| S14 by the source | | x | | | | x | x | x | | | x | | | X | | | | | | | | | | |
| S15 no hidden content | | | | x | | | | | | x | x | | x | | X | | | | | | | | | |
| S16 log and keys | | x | | | x | | | x | | x | x | | | | | X | | | | | | | | |
| S17 made again | | x | | | x | | | x | x | x | x | | x | | | x | X | | | | | | | |
| S18 events by the bytes | | x | | | | | | | | | | | | | | | x | X | | | | | | |
| S19 same text | | x | | | | x | | x | | | x | | | | | | | x | X | | | | | |
| S20 candidate | | | x | | | | | x | | | x | | | x | | | | | x | X | | | | |
| S21 answer | | x | | x | | x | | | | | | | | | | | | x | | x | X | | | |
| S22 question | | x | x | | | | | | | | x | | | x | | | | x | x | x | x | X | | |
| S23 link or reason | | x | | x | | | | | | | | | | x | | | x | | | | x | | X | |
| S24 timeline | | x | x | | | | | | | | x | | | x | | | | x | x | x | x | x | x | X |

The marks above the diagonal are the two couplings of FR4. S11 and S13: a destruction
waits until an export with content has all its files. S11 and S12 with S17: a store that
was made again from an older copy has a content that was destroyed since, and lacks a
hold that was set since. The coupling of FR7 and FR8 has no such mark here: S14 comes
before S20, S22, S23 and S24, which take what it gives.

- **S14 and S6.** The id of a Document comes from the account and the id of the file
  in its source, so a run finds the list of a Document that the cell has, also when
  the version is not new.
- **S14 and S2.** A run that writes a new Version, or a new Event about a Version,
  changes the list of the Document in the same transaction, under the lock for writers.
  Otherwise a person could see it by the older list until the next run that reads all.
- **S14 and S7.** If two runs of a Source could overlap, one of them could put back a
  list that the source has replaced, and the cursor could be past that change. The
  cursor is saved in the transaction that writes the lists and their time. If this
  fails, the next run reads more, never less, so S7 has no mark in this column.
- **S11 and S14.** PostgreSQL refuses `COPY FROM` into a table with row-level
  security, so a destruction writes the keys with `INSERT` since S14. With 1,000,000
  keys, both took 10 to 15 seconds on a laptop, so S11 has no mark in this column.
- **S15 and S13.** The check reads the records before the end of the export, which
  no store changes after it is chosen. So it runs after the lock for writers is
  released.
- **S16 and S11.** A destruction puts the Tombstones into the log first, then saves the
  keys, and then destroys the old master key. In every copy of the directory, a content
  therefore has its key or its Tombstone. If a copy has both, the destruction was not
  finished. The restore removes the key and changes the master key, so that the next
  writer finishes it.
- **S16 and S10.** The files come first, then the keys, then the line of the log, then
  the commit. So what the log says is there. `repair` removes the line and the files of
  a transaction that the database does not have.
- **S16 and S5.** Each line has the hash of its last record. If the database has another
  hash at that position, two stores went on with the cell.
- **S17 and S10.** The log can have one transaction more than the database had, if the
  program was killed right before the commit. The restore keeps it: its files and keys
  are there.
- **S17 and S9.** The restore compares the inventories with the log. A file that no
  record explains stops it, unless a killed writer left it.
- **S18 and S17.** No export has the column with the digests. The restore fills it from
  the records, because it adds them with the same function as a run (`_insert`).
- **S19 and S6.** The id of an Edge has the two Versions and the rule. So the store
  leaves out one that it has, and an Edge that a person withdrew is not written again.
  Two programs that call `Texts.update` at the same time can choose two files with the
  same text, and then a copy has two Edges.
- **S19 and S18.** No Edge is written if a Version outside the mailboxes has the same
  bytes: S18 finds the send of that file already.
- **S19, S20 and S11.** The texts are in memory only. The next `Texts.update` removes
  that of a destroyed content. Before that, `Texts.candidates` asks S11 whether the
  content of a file is still there. The Edge stays, and its evidence says how many values
  or paragraphs the file had.
- **S20, S22, S24 and S3.** The date of a message can be in the future. The time of a send
  is then that of S3.
- **S21 and S6.** The store leaves out a record whose id it has, without an error. So a
  question takes one answer: the second one would be lost.
- **S21 and S2.** The Edge of a "no" and the Event that withdraws it are written in one
  transaction. Otherwise the Edge would be a valid claim for a moment.
- **S21 and S18.** A "yes" counts for each send of the same bytes. So a shared reason that
  is wrong without it can belong to another send than the "yes". `take_back` finds these
  sends with S18, which asks no access list. So nobody may see what it returns.
- **S21 and S20.** The Edge of a "no" has the name of the rule that found the candidate.
  If S20 gets a new rule, S22 finds its answers too, because it does not ask which rule
  it was.
- **S22 and S19.** S22 takes the texts of S19 and not its Edges. S19 writes one Edge for a
  sent copy, from all the files of the cell. So the hidden files decide which file it
  names, and whether there is one.
- **S22 and S21.** If the person can no longer read the file that an answer names, the
  answer counts for each file with the same bytes. A file that is moved is another
  Document, and nobody can read the old one. The answer would be lost otherwise.
- **S22 and S11.** After a destruction, S22 no longer knows that two files had the same
  text. It can ask about another file, and a question about a reason can go away. The key
  of a question comes from the first send and the Document, not from the text. If two
  sent copies had the same text and other bytes, they are two questions after that. The
  report says that a content was destroyed only for a sent copy whose file is not known
  and that has no candidate.
- **S22 and S2.** If the same content was sent twice at one time, the send with the higher
  `seq` is the last one. For a question about a reason, several other versions can have
  been sent before at one time. Then the first of these that differs decides which one it
  names: a file that has the name of what was sent, a version of the same Document, a file
  in the same folder, the file that was saved last, and the higher `seq`. The labels say
  which Events, Edges and Decisions are withdrawn. Of two answers
  about the files of a series, the later one counts: "different files" has the position of
  the Event that withdraws the Edge, and a reason that of its own Edge.
- **S22 and S19.** The same rules for names have to be used each time. If they change,
  an answer closes or opens another set of files.
- **S22 and S21, for a series.** The answer names two files, and counts also for the later
  files in the same folder. It is found by the two files, or if the person can no longer
  read them, by the two Events in its evidence. The subject of the Edge and the first Event
  say which version was sent, and its text brings fewer questions from then on. So S21
  writes the sent version as the subject, and both Events in this order. If a second
  person gives the same answer, S6 leaves out the Edge, and no Edge names their sends.
- **S23 and S21.** Everything that an answer names decides who sees it. So a record that
  S21 adds to the evidence can hide the answer from someone who sees it today, and one
  that it leaves out can show it to more people. A shared reason is a Decision about the
  file for this cause. S21 writes it before the one about the send, which names it in a
  label. `decisions` reads the last ones first, so it meets the one about the send first,
  and leaves out the other one for a person who sees both.
- **S23, S2 and S4.** The Documents of a claim are taken from the records that it names. So
  these have to come before it, in the tables or in the same call, as S4 checks.
- **S23 and S17.** No export has these columns. The restore fills them with the same
  function as a run (`_insert`).
- **S23 and S14.** The store writes which Documents are needed, and S14 says for each read
  who may read them. So a list that changes later counts for the older claims too.
- **S24 and S14.** S14 has no time for each list. So a file that was moved looks the same
  as one in a folder that is not listed any more, and S24 follows a shared reason only to
  a folder below. It reads the lists before it looks for the copies. Otherwise a run in
  between could add a second copy and hide the old file, and the first copy would look like
  the only one.
- **S24 and S23.** S23 gives a shared reason after a move to nobody. So S24 reads it with
  the rights of the app, and checks alone who may see it. If you change who sees a shared
  reason, change both.
- **S24 and S2.** The `seq` of a reason and of a file say which one came first. The `seq`
  of two files do not say which one a person saved first: one run finds several changes,
  and gives them in an order of its own. So S24 compares each file only with the reason.
- **S24, S21 and S22.** S24 follows the answers with the same code as S22, so S22 also
  knows the file of each send that S24 shows as `sent` with a file. S22 names more files:
  also those that had the content only after the send. S24 also gives the question of S22
  after its limit of 14 days, and the answers are the same records.
- **S24 and S11.** If a content was destroyed, nobody can say any more which version was
  sent. S24 then gives no number for it.

- **The column S2** is the widest one here. While a store has the lock, nothing that
  it read can change: a name that a record refers to, an id that exists, a label, the
  last number in an OCFL object. If you replace the lock, for example to let two
  programs write at the same time, check every row with a mark.
- **S2 and the rights of S1.** A program that could delete the last row would free its
  position, and another record would get it.
- **S12 and S3.** The store checks the holds and the retention at the time of S3.
  That time is the `occurred_at` of the Tombstones, also if they are written later.
  A clock that is ahead ends a retention too early: see
  [What must go right outside the code](#what-must-go-right-outside-the-code).
- **S11 and S10.** One place, `_finish`, finishes what a killed program left, for
  both. It first puts the Tombstones of a destruction into the tables and the log. Then
  it removes files that have no record, saves the keys, and destroys the old master key.
  A store runs it before it writes and before it exports, so an export has the
  Tombstones of a destruction that a killed program began.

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
  with another JSON library (`python/tests/spec_support.py`). The store uses the
  rules on holds, on the retention and on the labels that an Event can give from
  `rules.py` too. If one of them allows too much, the store does what the spec forbids,
  such as to destroy a content under a hold, and the validator does not report it. The
  tests of the validator therefore write exports that break each of these rules, with
  nothing from `rules.py` (`python/tests/test_validate_faults.py`).
- **E6 and E5.** The writer calls the validator, so a new check can refuse an export
  that could be written before.

## What must go right outside the code

The second axiom asks how likely it is that a DP works. These ones need something
that the code does not check. Each one is a reason to prefer another DP if there is
one.

| DP | What must be so | What happens if not |
|---|---|---|
| S11 | No backup and no snapshot of the disk has an older master key. A person leaves the directory out of both, and replaces their own copy after each destruction. | Someone with the older key and an older copy of the database can read what was destroyed. |
| DP4 | A person removes the exports that still have the file. | It is still there, not encrypted. |
| DP10 | A person copies the content, the master key and the exports to another computer often, and at once after each destruction. | What the cell wrote after the last copy is lost. A content that was destroyed since is there again, or if the old master key is gone, nobody can read any content of the old copy. |
| DP10 | A person restores the cell from everything that is left: the newest copy of the content, and the series whose last export is the newest. | Records that someone has in an export are lost, and their positions get other records. |
| S17 | Only one store goes on with the cell. | Two stores use the same positions for different records, and their exports do not fit each other. The code notices it only when someone gives one of them the directory or the exports of the other. |
| S8 | Someone keeps a copy of the master key. | If it is lost, a cell that kept a file cannot be restored, also not its records alone. Only the exports still have the records, and those with content the files. |
| E7 | The reader got a checkpoint from the cell before the question came up. | The export can be valid and still not be the cell's real history. The validator does not say that no checkpoint was given. |
| S1 | No other software uses the role of the app, and no other role connects to the database. | It can add a row that is no valid record, or keep the lock for writers or that of a run. |
| S3, S12 | The clock of each computer that writes to the cell is right. | A record, a Tombstone or an export has a wrong time. `mekoria validate` notes it (`time-order`) only where two times disagree with the order of the records. A clock that is ahead lets a retention policy destroy a content before its end. |
| S6 | The text that names the account of a source is the same each time. | Every document of the source is there a second time, and cannot be removed. |
| S6 | No folder that a connector reads has the exports, the content or the keys of a cell, or a copy of them. A connector that reads files of the computer refuses the directories of the store's own content and keys (`check_directory`), as the one for folders does. | Each run adds the files of the exports as new Documents, or the encrypted contents and the master key. |
| DP2 | For sent mail: `inside` names each domain of the company, and no other. Each mailbox that sends outside is read, and `senders` has the other addresses of its owner. | A colleague is recorded as someone outside, which cannot be removed, or a file that was sent is missing. |
| DP2 | For sent mail: the From of each message in the folder is true, and the server gives the bytes of a file as they were sent. | An Event says that the owner sent what someone else wrote, or the digest is not that of the file that was sent. |
| DP2 | For sent mail: the copy in the folder has the Bcc header, if the message had recipients in Bcc. | The Event lacks them, which cannot be corrected. If To and Cc name only colleagues, the send is missing. Nothing tells of either. |
| DP2 | For sent mail: someone reads `left_out` after each run. | Nobody knows of the files that went out in encrypted mail or in a message that could not be read. |
| S7 | Each thing that a connector finds fits the types of records. | The run fails, and so does the next one. What comes after it is never read. |
| S14 | The app gives the principals of the person who logs in, as each source names them. A connector that gives access lists gives a version again when a list changes, or gives all of them at the end of each run. The lists that a person writes for a folder say who can open its files. A run takes less time than the maximum age. The clock of the database is right. No software but `Reader` uses the role of the readers, and the owner gives this role nothing more. No address of a mailbox is given to another person. | A person sees a Document that they cannot see in the source, or misses one that they can see. |
| S19, S20 | The runs keep the Office files of the folders and of the sent mail (`keeps`), and `Texts.update` is called after each run. | A sent copy has no file, or only a candidate with the same name. |
| S20, S21 | The app shows both files, and lets a person say that they do not know. The person looks at the candidate before they say that it is the file. | A file from the same template, such as the invoice of another month, is recorded as the one that was sent. The record can be withdrawn, and stays. |
| S21, S22 | The app asks whether two files are versions of one file, and not whether the second is a new version. | A person who sent an old version again says no, and nobody is asked about this file in the folder any more. |
| S21 | The app gives the Person who logged in as the one who answers. | A claim or a reason has the name of someone who did not say it. |
| S21 | A person knows that their reason stays in the cell before they write it. | It has something that a person can ask to have removed, and only the label `withdrawn` can be added. |
| S21, S23 | The app says who will see a reason before the person writes it: everyone who can read the message, also later. It says too that a reason tells of an earlier send. | Someone learns of a file or of a send that the person did not mean to show. The reason can be withdrawn, and stays in the records. |
| S21, S23 | The app lets the person choose whether to share a reason, and shows them the file, its folder and who will see the reason ([0013](decisions/0013-shared-reasons.md)). | People who can open the file read words that were not meant for them. Nobody can stop this later. |
| S21, S23 | The app takes back an answer or a send with `take_back`, and not with an Event of its own. | A wrong shared reason can stay. Those who can open the file read that it was sent, and cannot notice that this is wrong. |
| S21, S22, S24 | Before the app writes a shared reason, it works out the question again, and compares it with the one that the person saw. | If the "yes" or the send was taken back meanwhile, colleagues read a reason that is wrong. If the file got a new name, people who can open only a copy of it in a folder below can read the reason. |
| S21 | The app decides who may take back a claim: the person who wrote it, or someone who can read the message. | A person withdraws a reason that is right, also for those who can read the message. The records say who did it. |
| S22 | Someone looks at the questions within 14 days after a send. | Nobody is asked, and the cell does not learn the reason. It learns the file only if someone answers in the timeline of that file. |
| S24 | The app shows a guess as a guess: "maybe sent", and a file that is known only by its name. If a version has no send, it says that none is known, and not that it was not sent. | A person tells a customer that they got a version, or that they did not, and is wrong. |
| S10, E6 | The disk keeps what it was told to flush. | After a power loss, a record can be there without its content, or an export without all of its files. |

## Open points

These come from the matrices and from a review of the design. None is decided.

1. **FR10 depends on a person who makes the copies.** Nothing exports at fixed times,
   and nothing copies the exports and the content to another computer. A hold that was
   set after the last copy is lost with the other records, and the restored store cannot
   say so. If someone puts back an older backup of the database, a cell that keeps
   content notices it before it writes, except in the case that
   [0007](decisions/0007-restore.md) names. One that keeps none works, and writes other
   records at positions that an older export has already. The validator then says
   `invalid` for the two together, as it does for a forged one.
2. **DP8 needs an access list that is up to date.** The store keeps the list that the
   connector gave last, and a run that reads all of the Source makes all its lists
   current. This holds only if the connector gives a version again when its list
   changes, or gives the lists of all Documents at the end of each run. Those of sent
   mail never change. The connector for a folder gives all of them and hides the files
   that are gone, but it gets the lists from a function of the caller. Nothing compares
   them with the permissions of the file system.
3. **Nothing sends a checkpoint away from the cell.** Without that, E7 depends on a
   person who thinks of it.
4. **"Read-only" after a license ends is not defined.** An export and a destruction
   both write to the database. CN6 and CN8 need them to work then too.
5. **The directory of the content shows which Documents have stored bytes.** S8
   covers the bytes and the names of the files, not where they are. Each object is
   in a directory named by the id of its Document. That id is made from the id of
   the cell, the account and the id of the file in its source, such as its path
   (spec [3.1](../spec/spec.md#31-identifiers)), and `cell.json` has the id of the
   cell in the clear. Someone without the key who guesses an account and a path can
   see whether the cell keeps bytes of that file.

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
