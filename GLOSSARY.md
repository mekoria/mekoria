# Mekoria

The words for finding out which version was sent, and why. The words of the format, such
as cell, record, Document and Version, are in the
[spec](spec/spec.md#11-terms), and are not repeated here.

## Language

**Triage**:
The work of connecting what was sent with the files of the cell: by a rule where it
cannot be wrong, and by a question to a person for the rest.
_Avoid_: matching, reconciliation

**Send**:
An Event that says that a file went to someone outside the company. A file can have
several.
_Avoid_: delivery, share

**Sent copy**:
A Version in a mailbox: the file as it was attached to a message.
_Avoid_: attachment, outgoing file

**Equal text**:
Two files have equal text if everything that the cell reads of them is the same, in the
same places. Their bytes can differ.
_Avoid_: duplicate, identical file

**Candidate**:
The file that a sent copy was most likely made from, as a rule found it. It can be a
wrong one, and it is no record.
_Avoid_: match, suggestion

**Template**:
What nearly all of the files that are nearest to a sent copy have in common. It counts
little or nothing when a candidate is chosen.
_Avoid_: boilerplate

**Known file**:
A file that has the same bytes as a sent copy or equal text, or of which a person said
that it is the right one.
_Avoid_: original, source file

**Link**:
An Edge that a person decided: one file was made from the other, or has nearly the same
text. The Edge of a rule is no link.
_Avoid_: relation, connection

**Version mark**:
The part of a filename that says which version it is, such as `v2`, `第3版` or a date.
_Avoid_: suffix, tag

**Name rule**:
A rule that finds a version mark in a filename. A rule pack can add some.
_Avoid_: pattern, parser

**Series**:
Files near each other whose names are the same without their version marks. They can be
versions of one file, and only a person can say so.
_Avoid_: group, family, version history

**Question**:
What the cell asks a person because no file says it. There are two: which file a sent
copy was made from, and why another version was sent than before. It is no record.
_Avoid_: task, prompt, notification

**Closed question**:
A question about two files of a series that is not asked, because someone called these two,
or two others of the series, different files. A person can still answer it to correct
that.
_Avoid_: dismissed, resolved

**Answer**:
What a person says to a question. It stays in the records and cannot be deleted. A yes
or a reason can be withdrawn. A wrong no is corrected by a yes, and a wrong "different
files" by a reason.
_Avoid_: feedback, response

**Reason**:
Why a version was sent, in the words of a person. Those who can read the message see it.
The spec also has reasons that software worked out, and these answer no question.
_Avoid_: comment, note

**Shared reason**:
A reason that a person also shows to everyone who can open the file. The person chooses
this with the answer, and cannot stop it later.
_Avoid_: public reason, published reason

**Timeline**:
What one person may know of the history of a file, in the order of time: the versions that
were saved, the sends and the reasons. It marks what is a guess, and it is no record.
_Avoid_: version history, audit log
