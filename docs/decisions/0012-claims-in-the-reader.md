---
status: accepted
date: 2026-12-27
---

# A reader sees a link or a reason only with everything that it names

An app has to show why a version was sent, and which file it was. The first is a Decision
with the reason of a person, and the second is a link: an Edge that a person decided. Until
now a reader saw neither, and no Person ([0006](0006-access-lists.md)). An Edge joins two
files, and someone can be allowed to open only one of them. So the access list of one
Document does not say who may see it.

**A person sees an Edge or a Decision if they see every record that it names:** both ends
of the Edge, the subject of the Decision, and each record in the evidence. If one of these
is hidden, the claim is hidden too. The Persons that it names do not count.

| Record | A person sees it if |
|---|---|
| Edge | a person decided it, and they see both Versions and the evidence |
| Decision | a person stated the reason, and they see the subject |
| `relabeled` Event about one of these | they see the Edge or the Decision |
| Person | never; the reader gives the name and the identifiers of each Person whom a visible record names |
| Source | never |

**Nobody sees the Edge of a rule, or a reason that software worked out.** Both are made
from all the files of the cell. If a sent copy has the same text as two files, the Edge of
`equal-text` names the one that the cell got first. If that one is hidden and the other is
not, a missing Edge tells of the hidden file. The app gets the file from `report`, which
uses only what the person can read ([0009](0009-equal-text.md),
[0010](0010-questions.md)). A claim that has one of these as evidence is hidden from
everyone, also from the person who decided it. The answers to our questions never have
one.

**Nobody sees the record of a Person.** It has the time and the Source of the first item
that named them. If that was a hidden message, the record would tell of an earlier
contact.

**The database decides this too.** The store writes with each record which Documents a
reader must be able to read, and the policy of row-level security asks for all of them. A
restore fills the same columns in the same way.

**An app shows claims from `get`, `about` and `decisions`.** These leave out what is
withdrawn. They read a claim and the Events that withdraw it in one SQL statement. With
two, a run could change an access list in between, and a withdrawn reason would look valid.
`records` gives the whole history, also what was withdrawn, and reads 1,000 records at a
time. So there a withdrawn reason can come without the later Event that withdraws it, if a
list changes between two reads.

## Considered options

**A claim is seen by whoever sees both ends, or only one.** A colleague who can open two
files would then see that one was made from the other, and in the evidence the ids of two
messages that they cannot read.

**The Edge of a rule is shown to whoever sees both ends.** This has the leak described
above. The same is true for a reason that software worked out. We could require that
software uses only what one person can see, but nothing can check that.

**No names, only ids.** Each app would have to look the names up past the access lists.

**A person can state a reason for any send.** Then a reason would no longer say that
another version was sent before. But this helps only if many people state one for the
first send of a file, and no question asks them for it.

**An answer counts for another file with the same bytes only if nobody can read the named
one any more.** Then nobody could conclude from an answer that such a file exists. But two
people would be asked the same question about one message.

**The tables of an older store are changed in place.** This needs code and tests for a
package that was never released. Export the cell with the older version, and restore it.

## Consequences

- **A reason is not shown to the colleagues of a folder.** A send is an Event in a mailbox,
  so only those who can read the mailbox see the send and its reason. A person can share
  the reason with them, and then there is a second Decision, about the file
  ([0013](0013-shared-reasons.md)). The rule above decides who sees that one too.
- **What the app has to say before a person writes a reason:** everyone who can read the
  message sees it, also people who get access later. It is free text, so it can name a
  file that they cannot open. And they learn that another version was sent before, also if
  that was from a mailbox that they cannot read. The question comes only if there was one.
- **A known file without a link can tell of a hidden one.** Alice and Bob read one mailbox,
  and both can open `sales/q.xlsx`. Bob can also open `board/q.xlsx`, which has the same
  bytes. He says that this one was sent. The answer counts for the same bytes, so the
  report of Alice names `sales/q.xlsx`, but she sees no link. She can conclude that there
  is or was another file with these bytes. She has the content already, and learns neither
  the name nor the folder. A file that was moved looks the same to her.
- **If a file is moved, its links are gone for every reader.** They name the file at its old
  path, and nobody can read that one any more. The reason stays, because it is about the
  send, and a shared one is gone too. `report` finds the file at its new path by its
  bytes, for the sends of the last 14 days, and only if it was not changed before the
  move. `timeline` does so for older sends. After some moves it also finds a shared
  reason, and 0014 says [who sees that one](0014-the-timeline.md).
- **A reason can have no send.** If someone takes back a send, because the message never
  left, the reason stays. Whoever sees a reason about a send can see the send. So one that
  is missing was taken back, or the person can no longer see either of the two. Those who
  see only a shared reason cannot notice this. So `take_back` withdraws that one with the
  send ([0013](0013-shared-reasons.md)).
- **The "no" of a person is not shown.** It is an Edge of a rule that the person withdrew. An
  app that forgets the label would show it as a link. `report` has it for 14 days,
  and the timeline of a file has the last ten.
- **The positions tell of hidden records.** Each record shows its `seq`, so a gap says that
  records were written there that the person may not see. In most cases, a reason about two
  files comes with a link, which has the next position. So if only one position is missing
  after a reason, a person who cannot see the link can guess that the earlier version was a
  file of its own. After a shared reason, the next position is always missing for someone
  who sees only that one: it has the reason about the send. If two are missing, the same
  guess is possible. If a shared reason is taken back and the position after that Event is
  missing, the person who did it may have written other words. A record keeps its position
  (spec [3.5](../../spec/spec.md#35-the-record-tree)), so this cannot be hidden.
- Whoever sees a send sees all its recipients with their names, also those in Bcc.
- The name and the identifiers of a Person are those in the first item of the Source that
  named them, also if that item is hidden. So if it had a telephone number too, and the
  visible one has only the address, the person sees both. The connector for mail gives only
  the address.
- A person who may use the role of the readers with SQL of their own can learn that a hidden
  record exists, from the numbers in `EXPLAIN ANALYZE`: a file with the same bytes, or a
  link to a file. They can learn no more of it. No software but the reader may use this
  role.
- A filtered export has almost the same rule ([0009](0009-equal-text.md)). It leaves out an
  Edge or a Decision that names a record which is not in the series. But there the Persons
  count too, and the Edges of rules are in it.
- The policy is checked for each record. In a cell with 41,605 records, of which a person
  could see 24,000, reading all of these took 0.9 to 1.6 seconds on a laptop, and the last
  100 reasons 0.03 seconds.
