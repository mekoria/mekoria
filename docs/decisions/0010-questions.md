---
status: accepted
date: 2026-12-25
---

# A person is asked only what no file says, and only about what they can read

The cell knows which file was sent, and often which file of a folder it was made from
([0009](0009-equal-text.md)). Two things are in no file: which file it was made from if
no text is equal, and why another version was sent than before. Only the person who sent
it knows. People stop answering if there are many questions, or if the questions are
about things that do not matter. An answer is a record, and a record is never deleted.

**There are two questions, and both are about a file that was sent outside.**

- "Was it made from this file?", if no file that the person can read is known to be the
  right one, and there is a candidate.
- "Why did you send a new one?", if the file is known, another version of it was sent
  before, and nobody has stated a reason. The other version is one of the same Document,
  or a file whose name differs only in the version ([0011](0011-version-names.md)).

They come for 14 days after the send, at most five at a time, the last send first.
Several sends of the same bytes or the same text are one question. After that, nobody is
asked. Someone who looks at the timeline of a file can still answer the first question
there ([0014](0014-the-timeline.md)).

**The questions are not stored.** They are worked out each time from the records, from
the texts in memory, and from what the person can read at that moment. So an answer
counts at once, and a question about a file that the person can no longer read is gone.
What a person could not answer is no record either: the app keeps those keys.

**A question comes only from files and Events that the person can read.** The same holds
for what makes a question go away. So the Edges of the rule `equal-text` are not used
here. The rule writes them from all the files of the cell: a hidden file decides which
file such an Edge names, and whether there is one. The cell compares the texts that the
person can read instead, which says the same as long as nothing is destroyed.

**An answer counts for the Document that it names, with its later versions.** A person
who can no longer read this Document can often read another one with the same bytes: the
file was moved. Then the answer counts for every Document that has a version with these
bytes. As long as they can read the one that they named, a yes does not count for a copy
of it, which can become another file. After a no, the same bytes are not asked about
again in any file.

If several people can read a sent copy, one of them can notice that another one has
answered. A reason ends the question for all of them. A yes or a no does so only for
those who can read the file that it names, or another one with the same bytes.

**Two Documents can have the same bytes, and only one of them was sent.** A new file
often begins as a copy of an old one. For the question about a reason, the filename of
the sent copy decides, if one of them has it. If both versions were sent under one
filename, every Document counts that had both, because some people keep a copy of each
version that they send.

**The answers are these records:**

| Answer | Record |
|---|---|
| yes | An Edge `derived_from` from the sent copy to the file, decided by the person. If the file was saved only after the first send, it is `near_duplicate_of`, with the similarity that the rule found. |
| no | The Edge `derived_from` that the rule of the candidate would write, and a `relabeled` Event of the person that withdraws it, both in one transaction. |
| a reason | A Decision about the Event of the send, with the reason as the person stated it. |

[0011](0011-version-names.md) has the answers about two files. If a person shares a reason,
there is one more Decision, about the file ([0013](0013-shared-reasons.md)).

The spec has no record for "this file was not made from that one". An Edge of the rule
that is withdrawn at once says it, and its `id` is the same each time. So the cell finds
it again, and two people who say no write one Edge. Nobody can read it as a valid claim
between the two writes, because there is no moment between them.

The statement of the Decision is always the same sentence, and a shared reason has another
one that is always the same. A filename in it, or that another version was sent before,
would stay in a filtered export that leaves out that file.

## Considered options

**A question about each new version in the folder.** It would ask whether v3 was made
from v2. Most versions of a folder are never sent. [0011](0011-version-names.md) asks
about two files only if both were sent.

**A table with the open questions.** It would have to follow each new record, each
access list and each destruction, and it would name files that the person can no longer
read. To work the questions out took 0.2 seconds with 1,400 workbooks.

**No question if any file of the cell has the same text.** It would save a person a
question that the cell can answer. But then no question says that a hidden file has this
text.

**A new record type for "no".** The spec is fixed in version 0.2, and the validator would
have to know the type.

**The reason of the last send for each later one.** The cell would write a reason that
nobody stated for this send.

## Consequences

- **What a person wrote as a reason cannot be deleted.** To destroy the file does not
  remove it. The app has to say so before they write it.
- A wrong yes stays in the records too, and can only be withdrawn. So the question has to
  show that the candidate can be a wrong file.
- A wrong no is corrected by a yes, which counts more. To remove the label from the Edge
  is no way to do it: the rule would then say that the copy was made from the file, and
  nobody decided that. So `report` still gives the question that was answered with no,
  until the 14 days are over or a file of another Document is nearer. After the 14 days,
  the timeline gives it.
- If the content of one of two files with equal text is destroyed, no record that is used
  here says that they were equal. Until the 14 days are over, a question about another
  file can come, and a question about a reason can go away.
- The form of the answers cannot change for the cells that have some. A later version
  has to read an Edge that is withdrawn, with the rules `equal-text`, `near-text`,
  `same-name` and `version-name`, as a no. If one of these rules changes, it needs a new
  name.
- The store does not check who answered. The app gives the Person, and the principals.
- A person who cannot read the right file can be asked about a wrong one.
- If a file is changed after it was moved, and no version that the person can read has
  the bytes of the answer, the question can come again.
- There can be a wrong question about a reason if two files are sent under one filename,
  and a Document has had the bytes of both. This is so if one file began as a copy of the
  other, or if both are copies of a file that is changed for each customer. The records
  look the same as those of a file with a copy of each version that was sent.
