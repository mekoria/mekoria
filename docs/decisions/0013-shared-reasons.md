---
status: accepted
date: 2026-12-28
---

# A shared reason is a second Decision, about the file

Only those who can read the mailbox see why a version was sent
([0012](0012-claims-in-the-reader.md)). A colleague who opens the folder sees v2 and v3,
and not why v3 was sent. So a person who answers that question can share the reason with
everyone who can open the file.

**The cell then has the reason twice:** as a Decision about the send, as for every reason,
and as a Decision about the Version of the file that the question has. The rule of 0012
does the rest: whoever can open the file sees the second one. The format, the tables and
the policy of the database stay as they are.

**Two labels connect the two.** The one about the send has `x-shared-as` with the `id` of
the shared one. The shared one has `x-shared-reason`. Another program can write a Decision
about a Version too, and nobody chose to share that one.

| Decision | Who sees it | What it is for |
|---|---|---|
| about the send | those who can read the message | It ends the question, and leads to the recipients. |
| about the file | those who can open the file | It tells them why, when and who said so. |

**The person chooses it for each reason, and only with the answer.** The app tells them who
will see it: everyone who can open this file, now or later, and also who can open another
file with the same content, or a later file with the same name in this folder. That is
more than `Reader` shows today. A promise can be narrowed later, and not widened.

**The statement of the shared one is always the same:** "This version, or a file that was
made from it or is nearly the same, was sent outside for the stated reason." What was sent
can be a PDF of the file, or a copy with a changed cell. Or the file was saved only after
the send, and then the copy was not made from it.

**Nobody can stop sharing a reason that is right.** The label `withdrawn` says that a claim
is wrong (spec [3.4](../../spec/spec.md#34-labels)). And `records` has the whole history,
so whoever can open the file still finds the words there.

**`take_back` withdraws a wrong reason and its shared one together.** With other words, it
also returns a new reason about the same send, which is not shared. Without this, the
person would have to wait for the question to come back. It does not if 14 days have
passed since the send, if one of the two files is gone, or if somebody else has answered
too.

**It also takes back a "yes" or a send, with the shared reasons that are wrong then.** If
the "yes" named a wrong file, the words are about another file than the one they stand at.
If the message never left, no version was sent at all. Those who see only the shared
reason cannot notice either of the two. So `take_back` looks for these reasons in all the
records of the cell, and not only in those that the person can see: the file can be moved,
and a colleague can have shared the reason. A "yes" counts for all files and all sent
copies with the same bytes ([0010](0010-questions.md)), and `take_back` goes by the bytes
too.

## Considered options

**One Decision about the send, and a label that opens it for the folder.** A colleague
would see a record that names a send which they cannot see. The policy and the tables
would change.

**Only a Decision about the file.** Those who can read the mailbox and not open the file
would see no reason. And the cell would have to look for the answer to a question in two
places.

**No label, and a comparison of the words, the person and the time.** One message can have
two files, and a person can give both the same reason. Then these are equal, and do not
tell which two records belong together.

**A field of the format for this.** It needs a new version of the spec, and only one
program would use it. The labels that start with `x-` are for this case.

**Sharing by default.** The words can name what the readers of the folder cannot open, and
such a mistake cannot be undone.

**Sharing an older reason too.** The label of the one about the send would come from a
`relabeled` Event, and the shared one would come last. Both `Reader.decisions` and
`take_back` would need more rules. It can be added when people ask for it.

**Another text for colleagues.** Then the cell has two reasons for one send, and does not
say which one is right.

**A search with the rights of the person who takes something back.** The app would call
`Reader` for it, and would miss a reason about a file that was moved, or that is in a
folder which this person cannot open. The wrong words would stay for those who can.

## Consequences

- **If the file is moved, `Reader` no longer shows the shared reason.** It names the file
  at its old path, and nobody can read that one any more (0012). The timeline of a file
  finds it by the bytes, and [0014](0014-the-timeline.md) says who sees it then. That is
  after few moves only, such as one to `旧/`.
- **A later file at the same path brings it back.** The cell has one Document for each
  path, and one access list for all its Versions ([0006](0006-access-lists.md)). So
  whoever can open the later file sees the reason for the earlier one. The person is told
  this before they share.
- **An app has to use `take_back`** ([README](../../core/README.md#taking-an-answer-back)
  of `core/`). If it withdraws a claim with an Event of its own, a wrong shared reason can
  stay.
- **`take_back` does not compare texts.** A "yes" also counts for a sent copy that has the
  same text and other bytes. If someone shared a reason about a send of that one, it stays.
  And if the right "yes" is for that one, `take_back` does not count it, and can withdraw
  a shared reason that is right. The cell has the texts only in memory, and `take_back`
  does not need them for anything else.
- **A shared reason that was withdrawn does not come back.** If someone takes back a "yes"
  by mistake and says yes again, the send still has its reason, so there is no question to
  share it with. This goes for the reasons of colleagues too.
- **Those who see a shared reason also see who withdrew it,** with name and address. That
  can be a person who cannot open the folder, and of whom they knew nothing.
- **One message in two mailboxes is two sends** ([0008](0008-sent-mail.md)). A shared reason
  belongs to one of them, so both have to be taken back.
- **Whoever sees only the shared reason can take back both.** So a person can still correct
  a reason after they lost their access to the mailbox. The store does not check who takes
  something back. The app should offer it only to the person who wrote the reason, and to
  those who can read the message.
- **Two people who correct one reason at the same moment can write two.** After the first
  correction is written, a second one raises an error.
- **A question that was asked before a "yes" or a send was taken back is still wrong.** If
  someone answers it later and shares the reason, `take_back` did not see that one. An app
  that keeps questions has to work them out again before it writes a shared reason.
- **`Reader.decisions` gives a reason once** to a person who can see both. It gives the
  last ones first, so the one about the send is written after the shared one, and names
  it. `records`, `get` and `about` give both.
- **Each of the two has its own labels.** If someone labels the reason about the send
  `restricted` later, the shared one does not get this label. Other words for a reason get
  the labels that it has then.
- **A filtered export can have a shared reason without the send,** if its filter leaves out
  the Event of the send or one of its recipients, and keeps the file and the Person who
  stated the reason. Before, it had no reason then. A filter should leave out the label
  `x-shared-reason`, unless those who get the export may read these reasons.
- **The label `x-shared-as` says that a reason was shared.** Someone who can read the
  message and not open the file sees the label, and the `id` of a Decision that they cannot
  get. So does the reader of an export that leaves out the shared one.
- **What colleagues learn:** that the file, or one like it, was sent outside, at what time,
  and that another version was sent before. They also see the name, the address and the
  `id` of the Person who said so. The `id` is worked out from the account of the mailbox,
  so someone who guesses the account can confirm it.
- If a colleague sends the same file, they get their own question. A shared reason is
  about the file, and only one about the send ends a question.
