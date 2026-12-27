---
status: accepted
date: 2026-12-24
---

# A rule connects two files by itself only if their text is equal

A sent file often has other bytes than the file in the folder that it was made from.
Someone opened the file and saved it again, or changed a cell in the message, or made a
PDF of it. To say which version was sent, the cell has to know this file. An Edge says
it, and a record is never deleted. So a rule may write one by itself only if it cannot
be wrong in a way that matters.

**The rule `equal-text` writes an Edge if both files have the same text.** For a
workbook, each sheet has the same name, and each cell has the same place and the same
value. For a document, the paragraphs are the same, in the same order and in the same
cells of the tables. In both, the answers in form controls or form fields are the same,
and the same words are struck out, because a form can ask for that as the answer. The
text in each text box or other shape is the same too, because a form can have the name
and the address of the applicant there, or a box for each digit of a number. A file with
an ActiveX control is not read, because only Office can read each of its answers. A
content control of Word can show data from another part of the file in place of the text
that was saved in it, so two letters to two customers can have the same paragraphs. If a
document has such a control, the data has to be the same too, and which of it each
control shows. No text is normalized for this. Two numbers are the same if they have the
same value, because another program saves `5` as `5.0`. The Edge is `near_duplicate_of`
with a `similarity` of 1. It does not say which file came first.

**For everything else, the cell finds a candidate and writes nothing.** A person says
whether it is the file. Three rules find candidates:

- `equal-text` finds a file with the same text. The Edge names one such file, and the
  person who asks may not see that one, or there is a version nearer to the send.
- `near-text` compares the text of the sent file with those of the other files, if none
  has the same text. What nearly all of the 20 nearest files have is their template, and
  counts little or nothing.
- `same-name` compares the filenames without their endings, if the sent file has no text
  that the cell can read, such as a PDF. If two files with this name differ, there is no
  candidate.

**A candidate is worked out only from the files that the person who asks may read.** The
other files change nothing: not which file is the nearest one, and not what counts as
the template. Otherwise a question, or a missing one, would tell of a hidden file. The
price is that a person can be asked about a file when the cell could know the answer from
a file that they may not see.

**A filtered export holds an Edge or a Decision only if its series holds each record
that it names.** An Edge says that two files have the same text, and so it says something
about a file that the filter left out. A `relabeled` Event and a Tombstone are left out
with the record that they are about. A later export cannot know which type the target of
a `relabeled` Event had, so this holds for every type. The spec allows a filter to leave
out these records, so neither the spec nor the validator changes.

## Considered options

**An Edge from a score.** Monthly invoices to one customer have most of their cells in
common, and look like versions of each other. In a test with synthetic files, 385 of 566
pairs of such invoices had a score of 0.3 or more. Real next versions of a quote had
0.32 to 0.91. So no threshold separates the two.

**The digest of the normalized text.** Two delivery dates that change places give the
same set of values, and with NFKC `10²` and `102` are one value. The exact text has the
place of each value, and no text in it is normalized.

**openpyxl and python-docx.** They read the whole file into memory, and a file from
outside can be made to need gigabytes. The store reads the parts as a stream with the
parser of the standard library, and stops at fixed limits. In a test with 1,878
synthetic files, it gave the same values and paragraphs as the two packages.

**The text of a PDF.** It has no cells, and the order of its text is that of the program
that made it. That needs a package, and other rules. A PDF of a quote mostly has the
filename of the workbook.

**One index in the database.** It would have to be encrypted with the key of each
content, and destroyed with it. In memory, the index of 10,000 files takes 41 MB, and
60 MB with what Python needs to build it. Nothing is left on the disk.

## Consequences

- The cell compares only files whose content it keeps. Reading them again after each
  start takes time: see [core](../../core/README.md#the-file-behind-a-sent-copy).
- A formula counts by its saved value. Two files whose formulas differ and whose values
  are equal have the same text. So do two that differ only in a comment, a chart, a
  header, a number format, a raised character, a circle that is drawn around one of two
  answers, or in whether a sheet is hidden. The evidence of the Edge says how many values
  or paragraphs were compared, and the module `mekoria_core.office` has the list of what
  was not.
- Two programs that read the files at the same time can write two Edges for one sent
  file, with two files that both have its text. Both Edges are true.
- If the right file is not in the cell, the candidate can be another file from the same
  template, such as the invoice of another month. It is a question, and not a record.
- If someone withdraws an Edge of `equal-text`, the rule does not write it again.
- If the rule compares something else one day, it needs a new name, because the id of
  each Edge has the name.
- An Edge of the rule is made from all the files of the cell. So `Reader` shows it to
  nobody: also a missing one would tell of a file that the person cannot open
  ([0012](0012-claims-in-the-reader.md)).
