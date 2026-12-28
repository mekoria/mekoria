---
status: accepted
date: 2026-12-25
---

# A name only suggests that two files are versions of one

Many people save each version as a file of its own: `見積書_v2.xlsx`, then
`見積書_v3.xlsx`. For the cell these are two Documents, so nobody was asked why v3 was
sent after v2 ([0010](0010-questions.md)). The names say that the two can belong
together. They do not say it for certain, and an Edge that a rule writes stays in the
records.

**The rule writes nothing by itself.** If a file is sent after another one whose name
differs only in the version, the person gets one question: "Are these two versions of one
file, and why did you send this one after that one?" Without a reason to ask, two such
files stay unconnected. The timeline of a file shows both, and says that it knows this
only by the name ([0014](0014-the-timeline.md)).

**A series** is the files whose names are the same without their version marks, and not
the same with them. All separators count as equal, and a letter has to be left. All are
workbooks, or all are documents. Two files of a series are asked about if they are in one
folder, or if one folder is directly in the other, such as `旧/`. The versions of a
standard letter for each customer are often in folders beside each other, and these are
different files.

**A mark is a version number or, if the cell wants it, a full date.** `v2`, `Ver.2.1`,
`rev 3`, `第2版` and `初版` are numbers. A number alone is none, because most of them count
sheets, branches or months. A date is left out by default: a weekly report has another
date each week and is not a new version of the last one. A rule is a function that gets
one name and returns where a mark is, so a rule pack can add words such as `最新版`
([0001](0001-open-core.md)). An error in such a function costs only the questions about
the file with that name.

**The question must not be "is it a new version?"** If v2 is sent again after v3, the true
answer is no, and it would end the questions about files that belong together.

**The answers are these records:**

| Answer | Record |
|---|---|
| a reason | The Decision of 0010, and in most cases an Edge `derived_from` between the two files, decided by the person. |
| different files | The Edge `derived_from` of the rule `version-name`, and a `relabeled` Event of the person that withdraws it, both in one transaction. |

- The person who gives a reason says that both are versions of one file, and not which one
  was made from the other. So the Edge is written only if the earlier file was saved
  before the other one had bytes of its own, and if the numbers or the dates in the names
  do not say the opposite. The times alone are not enough. A run sees only the last state
  of a file, so an old version that was saved again before the first run looks new.
- The statement of the Decision is the same for every reason about a send, and no longer
  says that another version was sent before. In a filtered export without that version,
  the sentence told of it.

**"Different files" is about the folders and the names that the two files had.** Within one
folder it closes the series there. Between two folders it closes only the link between
them. So a new `v4` in that folder brings no question, also if v2 or v3 was moved.

**After it, the version that was sent brings at most one more question about another file.**
`見積書_v2` in a folder can be near a `見積書_v1` in the folder of each customer below it.
Otherwise the person would say "different files" once for each customer, and again each time
the same version is sent. By decision 0010, all sends of the same text are one question. So
the answer is about all of them, also if the file was saved again without a change.

- If the two files are in two folders, the version can still bring a question about a file
  in its own folder, and none about other folders. The last send counts, so the file of a
  customer can hide the real v1 beside v2.
- If they are in one folder, it brings none.
- An older version of the same file can still bring a question.

**It counts for whoever can read both files, or both sends that the question was about.**
The person who gave it first can read the sends also after a file is moved or deleted,
whatever bytes were sent.

**A later answer corrects an earlier one.** `report` has the questions that an answer
closed. For such a question the app asks: "Was this one made from that one, and why did
you send it?" A reason then always writes the Edge, because the person was asked just
that. It opens the series in both folders. Two files that someone called different stay
closed until there is a reason about these two, and so does the version that was sent. If
v3 is no version of v2, and v4 was made from v3, both answers are true.

## Considered options

**An Edge for each two versions, if the text is nearly the same.** In 64 series of real
files, 127 of 619 neighbouring versions had less than a fifth of their values in common.
In 43 of 366 comparisons, a file of another series in the folder had half of the values.
So the text can neither confirm nor refuse what the name says.

**One question for each new file.** It would ask about files that nobody sent.

**Two questions, "is it a version?" and "why?"** Both would be about the same two files,
one after the other.

**The number says which one came first.** The two sends say it already. The number is used
only to leave out an Edge.

**"Different files" counts for whoever has the bytes of both.** A person with a copy of the
bytes in their own mail would miss a question about other files of the folder, because of
an answer about files that they cannot open. And the answer would be lost if a file was
saved again before it was sent, and then deleted.

**It counts only for whoever can read both sends.** Then nobody could notice a message that
they cannot read. But most people can read only their own mail, so each of them would be
asked about the same two files.

## Consequences

- **What other people can notice.** An answer closes or opens the whole series in that
  folder, and each send of the text that it was about, for everybody for whom it counts.
  Their report shows it.
  - Somebody who can read both files and not the messages can tell that both were sent
    outside, because there is a question only after a send.
  - Somebody who can read both messages and not the files can tell that both files are in
    this folder, or that one is in the folder directly above or below.
  - A reason ends the question for everyone who can read the sent copy, also for those who
    cannot read the earlier file.
- If two people sent both files, the first "different files" of one of them is found by the
  sends of that person. The second person can give the same answer, but the Edge is there
  already, and does not name their sends. If a file is moved or deleted then, the second
  person is asked once more.
- After "different files" about a file in one folder, nobody asks whether the version that
  was sent belongs to a file in a third folder, even if it does.
- There can be two answers "different files" about one send: about a file in another folder,
  and then about one in the same folder. `report` has one question for each send, and shows
  the one about the same folder, because that answer closed the whole series there. If the
  other answer was wrong, `report` offers no way to correct it.
- A Decision with no earlier version in a filtered export still tells a reader who knows
  this rule that something was sent before. The same is true for a person who sees the
  Decision in the cell, and not the earlier send ([0012](0012-claims-in-the-reader.md)).
- The Edge can be wrong in two ways. The file can have been made from an older state of the
  other one than the one that was sent. And if a rule pack finds the marks, the cell does
  not know their order.
- How often the rule for numbers asks about files that do not belong together is not
  known. `V100` and `V200` of a product look like versions. A minus sign counts as a hyphen,
  so `試験_−5℃_v1` and `試験_5℃_v2` look like versions of one file. The person can say once
  for each folder that they are different files.
- A version is missed if its name differs in more than the mark, if it was moved two
  folders away, or if it was sent and never saved in the folder.
- If a whole folder gets another name, or both files are moved, the answers do not count
  in the new place. The next send from there can bring the question once more.
- If the rules of a cell change, an answer closes what the new rules see as the series of
  its two files. The record stays true, because it is only about these two.
- A later version has to read an Edge that is withdrawn, with the rule `version-name`, as
  "different files".
