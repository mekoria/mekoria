---
status: accepted
date: 2026-12-24
---

# A sent file is named by its message and its bytes, and an export hides whom it hides

To say which version was sent, a cell has to know what left the company. Most files
leave by mail. The connector `mekoria.sdk.mail` reads the sent mail of one mailbox over
IMAP. Each file in a message that its owner sent to someone outside is a Document with
one Version, and with a `sent_external` Event that names the recipients outside.

A record is never deleted, and its id is made from what the source says. So if a later
version of the connector reads one byte of a name differently, every cell gets the same
file or the same person a second time. These rules therefore stay as they are:

| | Made from |
|---|---|
| Source | the kind `imap`, and the address of the mailbox in small letters |
| Document | the Message-ID with its `<` and `>`, `/attachment/`, and the digest of the file |
| Version | the digest of the file |
| Event | the action `sent_external`, and the key `sent` |
| Person | the scheme `email`, and the address as the message has it |

- **Message-ID:** the first text in `<` `>` that is not in a comment, as it is written.
  A message without one is left out, and so is one whose Message-ID header has over 998
  bytes.
- **Address:** as it is written, without comments and without spaces around the `@`. It
  keeps its capital letters, and is never decoded. If one address of a header cannot be
  read, the whole message is left out: a list of recipients that lacks one is wrong. It
  is left out too if it says that someone is not named: with an empty Bcc, or with a
  group without addresses, such as `undisclosed-recipients:;`, and no Bcc. With a Bcc,
  the group stands for those whom the Bcc names. Thunderbird and Roundcube write such a
  message if all the recipients are in Bcc.
- **Bytes of a file:** those after the transfer encoding is undone. In base64, each byte
  that is not in the alphabet is ignored. A file with data after the end of its base64
  is left out.
- **Damaged headers:** the package `email` ends a header at the first line that cannot
  belong in one, such as the second line of a subject without a space before it. A mail
  server can read on. What stands after that line can be a recipient, or how the bytes
  of a file are encoded. So no file is recorded of a part with such a header, and
  nothing of the message if it is its own. If a header has a CR without an LF, the
  connector does not know which part it belongs to, and records no file of any part.

Other rules decide what a record says. They do not change an id, but a record that is
written cannot change either:

- **Date:** the `Date:` line. If it has no zone, or one that RFC 5322 does not know,
  such as `JST`, the time when the server got the message counts.
- **Names of files and people:** an encoded word is decoded only if its charset is in a
  fixed table and all its bytes are text in it. Otherwise it stays as it is written.
  The bytes of adjacent words in one charset are joined first.
  Japanese is read as Windows writes it, so `①` and `㈱` are read in Shift_JIS,
  ISO-2022-JP and EUC-JP.

None of this uses a function of Python whose result changed between two versions. The
package `email` only splits a message into its parts and headers.

What counts as a file, as sent and as outside can change. The rules for it have a
number, which is in the cursor. With another number, the next run reads the old mail
again, and adds what is missing.

**A filtered export holds an Event with `recipients` only if its series holds each of
these Persons.** The id of a Person is made from the address with no secret, so it
confirms a guess (spec [6.4](../../spec/spec.md#64-the-record-tree-in-an-export)). A
filter that leaves out a Person would otherwise still show who got the file. A
`relabeled` or an `embedded` Event stays with a target that the series holds, as the
spec requires. The rule does not look at the actor: in sent mail, the Source and the
access list show the address of the owner anyway. The spec allows a filter to leave out
an Event for this reason, so neither the spec nor the validator changes.

## Considered options

**The number of the part in place of the digest.** IMAP names each part of a message by
a number. A move of the mailbox to another server can change these numbers, because the
new server can store a message with other parts around the same files. Each file would
then be recorded again under the name of another one. With the digest, two files with
the same bytes in one message are one Document, which has the filename of the first.

**Microsoft Exchange, with a warning.** Exchange 2003 to 2019 leaves the recipients in
Bcc out of a message that it gives over IMAP
([MS-OXCMAIL](https://learn.microsoft.com/en-us/openspecs/exchange_server_protocols/ms-oxcmail/9617e6c1-9267-41f6-98c9-3276d0e547cd),
note 10). Microsoft does not say whether Exchange Online does the same. Some sends would
be missing, and others would lack a recipient for ever. So the connector refuses a
server whose greeting says that it is Exchange. The Graph API gives these recipients.

**The API of each provider.** It needs a registered app and a connector for each one.
IMAP reaches Gmail and most hosted servers with one. A later connector for an API is
another Source, and records each send again.

**Every message.** Mail inside the company, and messages without a file, say nothing
about which file left. The names and addresses in them would stay in the cell for ever.
Each of them can be added later for new messages, and none can be taken back.

**All recipients.** The Event names those outside only, for the same reason. Who inside
got a copy is not known from the cell.

**The whole history.** The caller gives the first day. Before the first run, `survey`
shows what a run would record. A domain of the company that is missing in the settings
would otherwise turn colleagues into recipients outside, and these records would stay.

**The package `email` for addresses, names and base64.** Many programs use it. But it
became stricter about addresses in patch releases, also in those of Python 3.11. Since
Python 3.13, it gives other bytes for base64 with data after its end. And the codecs of
Python for `shift_jis` and `iso-2022-jp` refuse characters such as `①`, which Windows
writes.

**Lower-case addresses.** `Yamada@example.com` and `yamada@example.com` are most often
one person. The spec makes the id from the text of the source, and only the server that
gets the mail knows whether the two are one. A cell can say so later, and it could not
take two people apart again.

**An id of a Person with a secret.** A reader could then not test a guess. But two cells
would give one person two ids, a restored cell would need the secret, and the spec would
need a new version. The filter protects the address without any of this.

**A new Event without the hidden recipient.** An export holds a record as it is or not
at all, because its hash is in the record tree.

## Consequences

- One recipient who is left out hides the whole send from the reader of the export. A
  filter that leaves out every Person hides every send, and the export is still valid.
  Its `description` has to say so.
- The recipients in Bcc are in the cell, and in every export without a filter.
- In the store, only the owner of the mailbox sees its files
  ([0006](0006-access-lists.md)).
- If two mailboxes have a message, such as that of a person and a shared one, each
  records the send of its own owner.
- A copy in the folder does not prove that the message left. A gateway can hold it, or
  it can come back. A person can take back the Event with the label `withdrawn`. In the
  store, `take_back` does it, because a shared reason is wrong then too
  ([0013](0013-shared-reasons.md)).
- The connector does not find a link to a file, a file in an archive, one that is
  written into the text with uuencode, a photo that the text shows, or mail that was not
  copied to the folder.
- A copy that has lost its Bcc looks like one that never had any, so nothing tells of
  it. If it names someone outside in To or Cc, the Event lacks the recipients in Bcc for
  ever. If it names only colleagues there, the message counts as mail inside the
  company, and is neither recorded nor listed. Two reports to Mozilla from
  [2010](https://bugzilla.mozilla.org/show_bug.cgi?id=589303) and
  [2011](https://bugzilla.mozilla.org/show_bug.cgi?id=693495) say that Gmail keeps such
  a copy of what another mail program sends through it. On 2026-12-27, a personal Gmail
  account kept the header in both messages of a test: one from its web page, and one
  from Apple Mail 16.0 on macOS 27.3.1. The copies were the same on the web page and in
  Apple Mail, which reads them over IMAP. In the second one, the Bcc is above the lines
  that the servers of Gmail add, so Gmail seems to write it, and not the program. We
  have not tested Google Workspace or another program, such as Thunderbird. So the
  connector does not refuse Gmail, and the README says how to check a mailbox before the
  first run.
- If the folder has two copies of a message, the first one that is read gives the Event.
  Only one of them can have the recipients in Bcc. A later copy with another recipient
  is listed if the same run read both, and otherwise nothing tells of it.
- A program that writes an empty Bcc into every message makes the connector leave out
  every message. `survey` shows this before the first run.
- Each message that can have taken a file outside and is not recorded in full is listed
  after the run. The next run does not read it again, so someone has to read the list.
