---
status: accepted
date: 2026-12-28
---

# The timeline of a file is worked out for each person, and says what is a guess

`report` says what became of the files that were sent in the last 14 days
([0010](0010-questions.md)). Someone who opens a quote a year later asks more: which
version of this file did we send, to whom, and why? The function `timeline` answers this
for one file, in the order of time. An app shows it ([0001](0001-open-core.md)).

**It is worked out for each call, from what the person can read at that moment.** Nothing
is stored, for the reasons of 0010. The format, the tables and the policy of the database
stay as they are.

**These files belong together, and each entry says how it is known:**

- all versions at the path of the file
- the files that a person connected with it, if the reader can see that link
  ([0012](0012-claims-in-the-reader.md))
- the files whose names differ only in the version, by the rules of
  [0011](0011-version-names.md)

A name is a guess, so the timeline marks it, and writes nothing. A file that a person
connected with one of these is marked too, because the guess is still between the two.
Files of the series in folders below count only if they are all in one folder, such as
`旧/`. If they are in several, each customer can have one. "Different files" closes the
series in a folder, as for the questions, and the later one of two answers counts. It
also counts for what a person connected with the other file: if `v2` and `v3` are
different files, and `v4` was made from `v3`, then the timeline of `v2` has neither. But
if a person says that one file was made from both, it connects the two, and they are in
one timeline. The timeline lists the files with such a name that it left out.

**A copy counts as the file only if the file had the content before the send.** Otherwise
a template that is copied for the next customer would have the sends of the last one.
Among the files that had it, the one with the name of the sent copy comes first. If no
file had it, those that got it later count: a move can change the time of a file.

**If nobody knows the file of a sent copy, the timeline says "maybe sent".** The copy has
to have the name of the file, and the file has to be its candidate
([0009](0009-equal-text.md)). The entry has the question of 0010, which a person can
answer here also after the 14 days. This is so for a PDF that was saved beside its
workbook too. The cell knows that one as the PDF, and not which workbook it shows. If
someone named another file for the copy, and the reader can open that one, no question is
left, and the copy does not come. At most ten such copies come, and at most ten with a
"no". The timeline says if it did not look at all of them.

**It never says that a file was not sent.** The copy can be in a mailbox that the person
cannot read, or have another name and another text.

**A shared reason follows its file to a folder directly below, and nowhere else.** A
moved file is another Document, so `Reader` no longer shows the reason
([0013](0013-shared-reasons.md)). People who file old versions in `旧/` would lose it each
time. So the timeline looks for it with the rights of the app. It shows the reason at
another path if all of these are true:

- The file there has the same bytes and the same name.
- It is in a folder directly below the old one.
- Nobody can read the old file any more, and its last content is the one that the reason
  is about. Or this person can read it, and it has another content now.
- No other file with these bytes and this name is in a folder directly below. Files that
  the person cannot open count too.
- The cell got it after the reason was shared.
- After the reason, no run found these bytes in a file with another name in the old
  folder. That one can be the moved file.

## Considered options

**The reason follows the bytes to every place.** The file for BETA often begins as a copy
of the one for ACME. If the one for ACME is archived, the readers of BETA would see "ACME
gets 10 % off".

**Also to a folder above.** The cell cannot tell a file that was moved from one in a
folder that nobody lists any more: nobody can read either of them. So if someone closed
the folder `ACME/`, everyone who can open the folder above would read its reasons.

**If there is a file with a new name in the old folder too, the one that came first.** The
cell does not know which one that was. One run finds several changes, and a run can fail
to open a file. Someone can also give the file a new name, and then copy it to BETA under
the old one.

**Also after the old file was changed and is gone.** More reasons would stay in `旧/`. But
the file there can be a copy for BETA from before the change. The prices of the next month
are saved over the old ones, and later that file gets another name. The readers of BETA
would then see "ACME gets 10 % off".

**A time for each access list, to tell a move from a closed folder.** It needs new tables
and a new question to each connector. It can be added later, and more moves would keep the
reason then.

**The sends of the old path too.** The older versions of a file that was moved are gone
for everyone ([0006](0006-access-lists.md)). An entry about them would tell of a path that
nobody can open.

**A stored timeline.** It would have to follow each new record, each access list and each
destruction, and would differ for each person.

**Only what is certain.** Then a quote that was sent as a PDF has no send in its timeline
if nobody answered within 14 days. This is the most common case.

## Consequences

- **In most moves, a shared reason is lost.** It is if the file gets another name or a
  date, is changed before the next run, is moved twice, or goes to a folder beside. And
  also if its folder gets another name. In 3 of 9 common moves it stays: to `旧/`, to
  `旧/` with a new version at the old path, and to `旧/` and back. But it can be lost
  there too:
  - The new version at the old path goes away as well: it is deleted, or gets another name
    or folder. The reason comes back when there is a new version again. So if `q.xlsx`
    goes to `旧/` each month, the reasons about the older ones are missing after each move,
    until someone saves the next `q.xlsx`.
  - The next version, such as `q_v2.xlsx`, begins as a copy, and a run finds this copy
    after the reason and before someone changes it.
  - A backup in the old folder has the same bytes, and is saved again without a change.
- **A copy can get a reason that was meant for another file.** Someone shares a reason,
  and then copies the file into a folder below. Later the first file goes away, and no run
  found another content in it: it is deleted, or moved elsewhere, or nobody lists its
  folder any more. The person was told that people with the same content can see it.
- **A new name for the first file is such a case too, unless the cell notices it.** It
  does not in the cases that we know of:
  - Someone changed the file, and no run found the change before the new name. There was
    no run in between, or it could not open the file or its folder. Or the file got back
    an older content with the old time.
  - No run can open the file under its new name yet.
  - The file had this name already before the reason, with the same time and size. So a
    run finds nothing new.
  - The app asked before the new name, and wrote the reason after a run had found it. So
    an app has to get the question again right before it writes
    ([README](../../core/README.md#questions-about-what-was-sent)).
- **What a person learns of hidden files.** The Decision after a move has the `id` of the
  old file, so whoever guesses its path can confirm it. If someone saves a file that the
  person cannot open, such a reason can disappear: at the old path, as a second copy
  below, or under another name in the old folder.
- **What a person learns of hidden mail is what 0011 and 0012 accept:** an answer about a
  file or a send that they cannot read can change what they see. For the questions this
  ends after 14 days, and here it does not.
- **"Maybe sent" is often wrong if many files have one name.** If the right invoice is
  not in the cell, the one of last month can be its candidate.
- **It depends on the file that was opened.** From `letter_v2` of a customer, a person sees
  `letter_v1` in the folder above. The other way they do not, if several customers have
  one. And if `v2` and `v3` are different files, the timeline of a `v5` that nobody
  connected with either can have both, each one marked as a guess.
- **Two equal files with one name cannot be told apart.** If both had the bytes when one
  of them was sent, both timelines say "sent". The recipients can show which one it was.
- **One path can have had two files.** If `quote.xlsx` was for one customer and is now for
  another, both are in one timeline. The cell has one Document for each path.
- **"The same" means the same text,** as 0009 compares it. A formula can differ.
- One message in two mailboxes is two sends ([0008](0008-sent-mail.md)).
- After "different files", a move of both files makes the cell forget the answer, as in
  0011.
- An older send is missing if more than 30 copies with the name were sent and nobody
  answered. So is one from before a move that changed the time of the file, if another
  file, such as a backup, had the content before the send.
