# core

The store of one Mekoria cell. It keeps the cell's records in PostgreSQL and the
content of files in an encrypted directory. It writes both as exports, as version
0.2 of the [spec](../spec/) describes them.

**Status:** the store works on one computer with Linux or macOS, with the content on
a local disk. This version does not open the tables of an older one, and cannot change
them. To move a cell, stop all programs that write to it, export it with the older
version, and [restore](#restore-a-cell) it here with its directories `content` and
`keys`. This works if the older version writes exports of spec 0.2, and if `content`, in
a cell that has it, has the file `records.jsonl`. The connector for a folder does not
read who can open a file. A reader sees the files by the lists that you
[give for each folder](../python/#write-a-connector). Of the triage, the store finds the
[file behind a sent copy](#the-file-behind-a-sent-copy), works out the
[questions to a person](#questions-about-what-was-sent), and shows the
[answers](#links-reasons-and-people) to those who may see them. There is no app yet. The
policy checks and the verification of update signatures are not implemented.

## Use

Three roles of PostgreSQL take part. The owner owns the database and the tables, and
is used only to make them. The app adds and reads records. A reader reads them as
one person may see them, and is needed only for that. Make the roles and the database
first, such as with these statements:

```sql
CREATE ROLE owner LOGIN;
CREATE ROLE app LOGIN;
CREATE ROLE reader LOGIN;
CREATE DATABASE mekoria OWNER owner TEMPLATE template0 ENCODING 'UTF8' LOCALE 'C';
REVOKE CONNECT ON DATABASE mekoria FROM PUBLIC;
GRANT CONNECT ON DATABASE mekoria TO app, reader;
```

Connect to PostgreSQL directly. The store keeps its settings and its locks in the
connection, so do not put a pooler in between that gives the connection to another
program after each transaction, such as PgBouncer in the mode `transaction`.

`create_store` then makes the tables, once:

```python
from mekoria.sdk.fs import FsConnector
from mekoria_core import Store, create_store

create_store("dbname=mekoria user=owner", app_role="app", reader_role="reader")

with Store("dbname=mekoria user=app") as store:
    result = store.run(FsConnector("path/to/folder", account="sales-share"))
    print(result.written, result.skipped)
    for record in store.records():
        print(record.seq, record.type, record.id)
    export = store.export("path/to/exports")
    print(export.path if export else "nothing is new")
```

- `run` takes any connector that is written with the SDK of the
  [`mekoria` package](../python/). It writes only what the cell does not have. A
  Source has one run at a time: a second one raises `RuntimeError`, after a wait of two
  seconds if the first one is that of another store. The connection to the database
  holds the lock. If a program is killed during a run, and it made another process with
  fork that still runs, the Source has no other run until that process ends too. If a
  computer dies during a run, it has none until the server ends the connection.
- `append` writes records that do not come from a connector, such as a Decision.
  It takes a `Draft` for each one, and gives the record its `seq`, its `salt` and
  its `recorded_at`. To take back a reason, a `yes` or a send, append what
  [`take_back`](#taking-an-answer-back) returns. For another wrong claim, such as an Edge
  that a rule wrote by mistake, append a `relabeled` Event that sets the label `withdrawn`
  on it.
- `events` gives what people did with the bytes of a Version: the Events about it, and
  about every other Version with the same digest, of any Source. It leaves out those
  that are withdrawn. It checks no access list, so do not show a person what it gives:
  an Event can be about a Document that the person may not see. A
  [`Reader`](#readers) shows each person the Events that they may see.
- `export` writes what is new into a new directory under the one that you give. The
  first export there is a full one. Each later one has the records since the one
  before, so keep all of them there. If some are gone, give another directory: a new
  series starts there, with all the records. Check the exports with
  `mekoria validate`.
- `export` with a `filter`, a `RecordFilter` of the `mekoria` package, leaves out the
  records that the filter does not keep, such as those labelled `restricted`. Give
  the same filter to each export of the directory. A record that one export left out
  stays out of the series, also if its labels change later. Each Tombstone and each
  `relabeled` or `embedded` Event about a record of the series is in the series too,
  also if the filter does not keep it (spec [6.3](../spec/spec.md#63-scope)). Four
  kinds of records are left out, also if the filter keeps them: an Event with
  `recipients` if one of them is not in the series
  ([0008](../docs/decisions/0008-sent-mail.md)), an Edge or a Decision if one of the
  records that it names is not there, and a `relabeled` Event or a Tombstone if its
  target is not ([0009](../docs/decisions/0009-equal-text.md)). An export can still
  [name a Source or a Person](../python/README.md#leave-records-out) that it leaves out.
  If the filter leaves out a send, or one of its recipients, the reason about it is left
  out too, but not the one that a person [shared](#sharing-a-reason).
  If the next export would hold the content of a Version, and the filter leaves out the
  Version, its Document or its Source by then, `export` refuses: start a new series in
  another directory. A Version does not get the labels of its Document (spec
  [3.4](../spec/spec.md#34-labels)). So if a Document of the series is restricted
  later, the series still gets the record of each new Version of it, if the store does
  not keep the content. To leave that out too, relabel the Version before the next
  export.
- If one of these calls ends with `KeyboardInterrupt`, as after Ctrl-C in a notebook,
  it has closed the store, so open a new one. The call can have done its work before
  that. Make `run` and `export` again as before. If `export` then says that another run
  works on the directory, and none does, call it once more: Python can keep the lock
  of the first call as long as it keeps its error. Give `append` the same drafts
  again, and it leaves out those that the cell has. Do not make them again with new
  ids, as `uuid7()` gives: each would be another record.
- To stop a call after a timeout, close the store: from another thread, or in a
  handler of a signal such as `SIGALRM`. The call ends with
  `psycopg.OperationalError` when it next needs the database, or it has done its
  work. Make it again as after Ctrl-C. Closing the store does not end two other waits:
  for the source of a connector or of a content, which needs a timeout of its own, and
  in a store with content, for another store to finish its work. Do not raise an error
  like `TimeoutError` in the handler, because the store can then keep a lock.

### Content

The store in the example above keeps the digest of each file, and not the file. To
keep the content of some files too, give the store two directories, and tell `run`
which versions to copy:

```python
with Store(
    "dbname=mekoria user=app", content="path/to/content", keys="path/to/keys"
) as store:
    connector = FsConnector("path/to/folder", account="sales-share")
    store.run(connector, keeps=lambda found: found.filename.endswith(".pdf"))
    store.export("path/to/exports-with-content")
```

- `content` is the directory of the encrypted files, and `keys` is that of the
  master key. The store makes both the first time. From then on, every store that
  writes to the cell needs them.
- Keep `content`, `keys`, the exports and every copy of them out of the folders that a
  connector reads. Otherwise a run reads those files as new ones, the master key too.
  If `content`, `keys` or a directory in one of them is in the folder of an
  `FsConnector`, `run` raises a `ValueError`. It also does so if one of these is a link
  into the folder, or if the folder has one by a second mount of the same disk.
- `run` does not notice these in the folder:
  - an export, because the store does not know where you keep the exports;
  - the `content` or `keys` of another store, because the store knows only its own;
  - a copy of `content` or `keys`, such as a backup;
  - a network share of them, because the computer sees a share as another disk;
  - what a link to a file in them, or a link deeper in them, points to.
- `embed` copies the content of a Version later, if the source still has the same
  bytes.
- `read_content` returns the bytes of a content.
- `destroy` destroys the content of Versions, and writes their Tombstones. It takes
  the Person who asked for it, and a `Policy`: a deletion request, or the retention
  policy that a label of the Version names. It refuses a Version with a hold, and one
  whose Document has a hold. With a retention policy, it also refuses a Version whose
  retention is not over. A deletion request does not wait for that. The `occurred_at`
  of each Tombstone is the time when `destroy` checked the holds and the retention,
  and its `recorded_at` is the time when the Tombstone was written. `destroy`
  destroys all the contents that you name, or none. If it says that one of them was
  destroyed before, the others can still be there: call it again without that
  Version. Do this too when you make a call again that Ctrl-C stopped.
- An export of a store with content has the files as they were, not encrypted. All
  the exports in one directory have the content, or none has. With `content=False`,
  `export` writes only the records.
- `exports_with` returns the ids of the exports that can have the content of the
  Versions that you name. The directory of an export has its id as the name.

### Readers

`Reader` reads the records and the content as one person may see them in the sources.
It connects as the reader role, and PostgreSQL decides with row-level security what
it sees, so a query that leaves out a condition shows nothing more.

```python
from mekoria import ids
from mekoria_core import Principal, Reader

with Reader(
    "dbname=mekoria user=reader", content="path/to/content", keys="path/to/keys"
) as reader:
    share = ids.source_id(reader.cell_id, "fs", "sales-share")
    alice = [
        Principal(share, "user", "alice@example.com"),
        Principal(share, "group", "sales@example.com"),
    ]
    for record in reader.records(alice):
        print(record.seq, record.type, record.id)
```

- A person sees a Document, its Versions, and the Events and Tombstones about them,
  also an Event about such an Event, if the access list of the Document names one of
  the person's principals, or `anyone`. Of the other records, they see only the
  [links and reasons](#links-reasons-and-people) of people, and the Events about these.
- The app gives the principals with each call: the person, their groups and their
  domain, as each source names them. They are compared character for character.
  PostgreSQL cannot check them. Row-level security stops a query that forgets the
  access lists, and not an app that gives the wrong principals.
- `run` keeps the access list of each Document: the one of the last version of the
  Document that the connector gave in the run, new or not, also if it is not the
  newest one. A version with no `access` leaves the Document with no list, and
  nobody sees it. The list is written in one transaction with a new Version, and with
  a new Event about a Version, so nobody sees either by a list from before the run. If
  the connector gives the Document again after that, the later list counts once the run
  writes another new Version of it or Event about one, or else when the run ends. A run
  that fails changes only the lists of the Documents whose Versions or Events it wrote,
  and the next run that reads all replaces them. A principal with the character U+0000
  or with more than 2,000 bytes is left out of the list.
- `append` changes no list, also if a Version has `access`. A person who can see the
  Document also sees a Version that was appended.
- At the end of a run, the store asks the connector's `lists_of` for the list of each
  Document that the cell has of the Source. A list from there replaces the one of the
  last version. An `FsConnector` gives those of all its files there, also of files that
  did not change. They come from its argument `access`, and without it nobody sees the
  files. It hides each file that is gone from its path. The connector for sent mail
  gives none there, because its lists do not change.
- A run that has read all that the connector gave makes the lists of its Source
  current as of its start, also if it skipped a content. So a connector that gives
  access lists must give a version again when the list of its Document changes, or
  return the list of each Document in `lists_of`.
- If no run of a Source has read all for longer than `access_max_age` of
  `create_store`, 24 hours by default, nobody sees its Documents. So a run must take
  less time than that. Only the owner can change it:
  `UPDATE mekoria.cell SET access_max_age_ns = …`. The clock of the database decides.
  If it was ahead during a run and is right again, nobody sees the Documents of the
  Source until the next run that reads all, or until the clock reaches the time that
  it showed then. In the second case, the lists count as new from that moment, and a
  person who lost access since can see a Document until they are too old.
- A Document that the connector no longer gives, in `sync` or in `lists_of`, keeps the
  list that it gave last, also if the file was deleted in the source or the account
  can no longer reach it.
- The current lists are no records, and no export has them. The `access` of a
  Version says who could read it when the record was written.
- `read_content` returns the bytes of a Version that the person may see. The reader
  role reads the key of a content only with its Version. The program that reads has
  the master key and the directory of the content, and with them it can read every
  content: row-level security limits the role, not the program.
- `visible` tells which of some ids are those of records that the person may see.
- `records` gives the whole history, also what was withdrawn. `get` returns the records
  with some ids, and `about` those about some others: the Versions of a Document, the
  Events and Tombstones about a record, the Edges of a Version, and the Decisions about a
  Version, a Document or an Event. These two leave out what is withdrawn.
- **To show an Edge, a Decision or an Event, take it from `get`, `about` or `decisions`.**
  They read it and the Events that withdraw it at once. `records` reads 1,000 records at
  a time. If an access list changes between two reads, a withdrawn record can come
  without the later Event that withdraws it, and look valid.

#### Links, reasons and people

A person can say which file a sent copy was made from, and why it was sent (see
[the questions](#questions-about-what-was-sent)). The first is an Edge, and the second a
Decision. This example shows the reasons that `tanaka` may see, the last one first.
`tanaka` has the principals of one person, as `alice` above:

```python
for decision in reader.decisions(tanaka):
    for person in reader.people(tanaka, [decision.id]).values():
        print(person.display_name, "wrote:", decision.reason.text)
    for one in reader.get(tanaka, [decision.subject_id]).values():
        if "x-shared-reason" in decision.labels.custom and one.type == "version":
            # Someone shared the reason, and tanaka cannot see the message.
            print("about", one.location, one.filename)
            print("which was sent, or a file like it,", decision.occurred_at)
        if one.type != "event" or one.action != "sent_external":
            continue  # the reason is about something else, such as a Document
        for copy in reader.get(tanaka, [one.target_id]).values():
            if copy.type == "version":
                print("about", copy.filename, "that was sent", one.occurred_at)
        people = reader.people(tanaka, [one.id])
        for id in one.recipients or ():
            if id in people:
                print("to", people[id].display_name)
```

- **A person sees an Edge or a Decision only if they see everything that it names:** both
  Versions of the Edge, the subject of the Decision, and each record in the evidence. So
  a colleague who can open the folder, and not the mailbox, sees the files and not the
  reason, unless the person [shared it](#sharing-a-reason). If the mailbox is shared,
  everyone who can read it sees the reasons.
- **An Edge that a rule wrote is shown to nobody,** and neither is a reason that software
  worked out. Both are made from all the files of the cell, so also a missing one would
  tell of a hidden file. `report` says which files a sent copy is known to be.
- `people` takes the ids of records, and gives the name and the identifiers of each Person
  whom they name. For a send, these are the one who sent it and all recipients, also those
  in Bcc. The record of a Person is shown to nobody, because it has the time of the first
  item that named them, which can be a hidden one. The name and the identifiers are those
  of that item too.
- **A reason that answers a question is about a send. If it is shared, a second Decision
  with the same words is about the file.** `decisions` gives a person who can see both only
  the one about the send, so each reason comes once. `records`, `get` and `about` give
  both.
- An app of yours can write a Decision about a Version, a Document or another Event too,
  with `append`. So the example looks at the type and the label first.
- `decisions` reads 100 at a time, so to show the last ones, stop when you have enough.
  `recorded_at` says when a reason was written. The `occurred_at` of an answer is the time
  of the send.
- **An access list can change between two calls.** Then a later call leaves out something
  that an earlier one named. So the example has a loop for each record, and no index.
- **A reason can have no send.** If someone [takes back](#taking-an-answer-back) a send,
  because the message never left, the reason stays, and `get` leaves out the send. `about`
  with the id of the send gives the Event that says who withdrew it. Show such a reason as
  one for a send that was taken back. If `about` gives no such Event, the person can no
  longer see the send, nor the reason: the access list has changed since you read the
  reason, or is too old.
- **If a file is moved, its Edges are gone.** They name the file at its old path, and nobody
  can read that one any more. The reason stays. `report` finds the file at its new path if
  its bytes are the same, for the sends of the last 14 days, and `timeline` also for older
  ones.
- **For the sends of a file with their reasons, use
  [`timeline`](#the-timeline-of-a-file).**

[Decision 0012](../docs/decisions/0012-claims-in-the-reader.md) has the reasons, and says
what a person can still notice of what they cannot see.

### The file behind a sent copy

A file that was sent often has other bytes than the file in the folder: someone saved it
again, changed a cell, or made a PDF of it. `Texts` finds the file that it was made from.
It needs a store with [content](#content), and reads only the files that the store keeps.

In this example, `store` and `reader` are open, and both have the content. `files` is the
connector for a folder with its [access lists](../python/README.md#write-a-connector), and
`mail` the one for [sent mail](../python/README.md#read-sent-mail):

```python
from mekoria import ids
from mekoria_core import Principal, Texts

for connector in (files, mail):
    store.run(connector, keeps=lambda one: one.filename.endswith((".xlsx", ".docx")))

texts = Texts(store)
reading = texts.update()
print(len(reading.written), reading.skipped)

share = ids.source_id(store.cell_id, "fs", "sales-share")
mailbox = ids.source_id(store.cell_id, "imap", "tanaka@example.co.jp")
tanaka = [
    Principal(share, "group", "sales"),
    Principal(mailbox, "user", "tanaka@example.co.jp"),
]
sent = [
    record.id
    for record in reader.records(tanaka)
    if record.type == "event" and record.action == "sent_external"
]
sends = reader.get(tanaka, sent).values()  # without those that were taken back
for id, candidate in texts.candidates(reader, tanaka, sends).items():
    print(id, candidate.version_id, candidate.rule, candidate.similarity)
```

- `update` reads the text of each `.xlsx` and `.docx` that is new, and forgets what was
  destroyed. Call it after each run. A **sent copy** is a Version in a mailbox. If it has
  the same text as a Version elsewhere, `update` writes a `near_duplicate_of` Edge
  between the two, with the rule `equal-text`. It writes one for each sent copy, and none
  if a Version elsewhere has the same bytes. If someone withdraws the Edge, it does not
  write it again. If two programs call `update` at the same time, a sent copy can get two
  Edges, with two files that both have its text.
- **Two texts are the same** if each cell with a value has the same sheet, place and
  value, or if the paragraphs are the same, in the same order and in the same cells of
  the tables. Struck-out words, the answers in form controls and form fields, and the
  text in each text box or other shape have to be the same too. `5` and `5.0` are one
  value.
- **A content control of Word can show data from another part of the file.** If a
  document has such a control, three more things have to be the same: which data each
  control shows and the choices of its lists, all such data, and the properties of the
  file, such as its title. So two files that look the same can differ here.
- Not compared: a formula that has a saved value, merged cells and hidden rows or sheets
  of a workbook, charts and the text boxes in them, images, comments, headers, footers,
  footnotes and endnotes, where a page begins, list numbers, the readings over Japanese
  text, and what Word marks as deleted. Also not where a shape is: **if a circle is drawn
  around one of two answers, both answers give the same text.** An empty shape only
  counts if one with a text comes right after it. Also no format but struck-out words:
  `10²` with a raised `2` is `102`. Excel 2007 saves form controls in an older form, so
  their answers do not count. The module `mekoria_core.office` has the whole list.
- `candidates` writes nothing. For each sent copy, it returns the file that is most likely
  the right one. A person has to say whether it is. It also answers for a send that needs
  no question, because a file has the same bytes or an Edge says what the file is.
  - `equal-text` is a file with the same text. If there are several, it is the last one
    that was saved before the send.
  - `near-text` compares the values or the paragraphs, but not the text in shapes, if no
    file has the same text. What nearly all of the 20 nearest files have is their
    template, and counts little or nothing. If the person can read no other file that has
    a fifth of the values of the copy, the two texts have to be nearer to each other. If
    all of the nearest files have everything that the copy shares with any of them, there
    is no candidate.
  - `same-name` is for a copy with no text that the store can read, such as a PDF, or
    with text only in shapes. It looks for an `.xlsx`, `.xls`, `.docx` or `.doc` with the
    same filename without the ending. If two of these differ, there is no candidate.
  - `similarity` is the share of the different values or paragraphs that both files have.
  - For `near-text`, the nearest Document comes first, and then its version from before
    the send. `was_saved_before` is False if none of its versions from before is near
    enough. For `equal-text`, it is False if no file with the same text was saved before
    the send. An earlier version can still be nearly the same. The candidate is a later
    one in both cases.
- **A candidate is worked out only from the files that the person can read.** So neither a
  candidate nor a missing one tells of another file. An Edge of `equal-text` comes from
  all files of the cell, so `Reader` shows it to nobody. Do not show one that you read
  with `Store`.
- **If the right file is not there, the candidate can be a wrong one,** such as the
  invoice of the next month to the same customer. If the person can read only a few
  files, it can also be one that has only the template of the copy.
- **The right file can be there and still be missed:**
  - A list that grows and is saved under a new name each week. All of the nearest files
    have what the copy has, if no value such as a date tells them apart.
  - A copy that is only a small part of its file, such as one sheet of many.
  - A file whose values are all in a second file too, such as a large workbook, if the
    person can read few or no others that are near.
  - A file with thousands of values that many others have too, and only a few of its
    own. The nearest files are found by a sample of 512 values.
- `skipped` has the files that could not be read, with the reason. Only a new `Texts`
  tries to read them again.
  - `damaged`: the file is not as Excel or Word writes it, or its content in the store is
    damaged or gone.
  - `too large`: a file can have 100 MB, 64 MB of XML, 1,000,000 cells with a value or
    paragraphs, and 20,000,000 characters in them. The module `mekoria_core.office` has
    the other limits. They are far above what a normal file has.
  - `unsupported`: a file with an ActiveX control, or a document of Word that has another
    file as a part of its text.
  - `unreadable`: the system refused to read the content, such as for a missing
    permission.
- A text with over 100,000 different values, or over 2,000,000 characters in them, is
  compared only for equality. If no file has the same text, `candidates` goes by the name,
  as for a PDF.
- The text of a `.xls`, a `.doc`, a PDF, a scan, a file in an archive or a file with a
  password is not read, and `skipped` does not list these.
- The texts are only in memory, so the first `update` after a start reads every file that
  the cell keeps. On a laptop, this takes about 18 ms for each workbook with 5,000 cells,
  which is 3 minutes for 10,000 of them. If there are 1,500, `candidates` then takes about
  0.5 seconds for one sent copy. For 20, it takes 3 seconds if they are near the same
  files, and about 8 if not. If there are 10,000 files, each call takes up to a second
  longer.

[Decision 0009](../docs/decisions/0009-equal-text.md) has the reasons.

### Questions about what was sent

Two things are in no file: which file a sent copy was made from, if none has the same
text, and why another version was sent than before. That can be a version of the same
file, or [a file of its own](#versions-that-are-files-of-their-own), such as
`見積書_v3.xlsx` after `見積書_v2.xlsx`. `questions` works out what to ask a person about
the files that were sent outside in the last 14 days. An answer becomes a record. This
goes on with the example above, after `texts.update()`:

```python
from mekoria_core import questions, report

person = ids.person_id(mailbox, "email", "tanaka@example.co.jp")
skip = set()  # keep it for the next call, such as in a table of the app
SHARE = """Share this reason with everyone who can open the file, now or later? Also who
can open another file with the same content, or a later file with the same name in this
folder, can see it then. They learn that the file was sent outside, when and why, that
another version was sent before, and your name and address. They do not see to whom it was
sent, unless your words say it. You cannot stop sharing it, and your words stay in the
records. yes or no: """


def is_right(one):
    """Say whether a question about a reason still has this send and this file."""
    now = [sent.reason for sent in report(texts, reader, tanaka).sent if sent.reason]
    return (one.event.id, one.file.id) in [(new.event.id, new.file.id) for new in now]


for _ in range(5):  # people stop answering if there are many
    found = questions(texts, reader, tanaka, skip=skip)
    if not found:
        break
    one, drafts, answer = found[0], [], "yes"
    print("You sent", one.version.filename, one.event.occurred_at)
    if one.kind == "file":
        print("Was it made from this file?", one.file.filename, one.file.occurred_at)
        answer = input("yes, no, or nothing if you do not know: ")
        if answer == "yes":
            drafts = one.yes(person)
        elif answer == "no":
            drafts = one.no(person)
    else:
        other = one.earlier_file
        print(
            "Sent before it:", other.location, other.filename, one.earlier.occurred_at
        )
        print("The file of this one:", one.file.location, one.file.filename)
        if one.is_other_file:
            print("Are these two versions of one file?")
            answer = input("yes, no, or nothing if you do not know: ")
        if answer == "no":
            drafts = one.different_files(person)
        elif answer == "yes":
            reason = input("Why did you send this one after that one? ")
            if reason.strip():
                is_shared = input(SHARE) == "yes"
                if is_shared and not is_right(one):
                    print("This question has changed. Your reason was not saved.")
                    continue
                drafts = one.because(reason, person, is_shared=is_shared)
    if drafts:
        store.append(drafts)
    else:
        skip.add(one.key)
```

- **Call `questions` again after each answer,** because an answer can end other questions,
  or bring one. So the example takes only the first one of each call. It ends after five,
  because each call can return five others.
- **"Was it made from this file?"** comes if the person can read no file that is known
  to be the right one, and there is a [candidate](#the-file-behind-a-sent-copy).
  - A file is known if it has the same bytes or the same text as the sent copy, or if a
    person said that it is the file. If only the text was the same, and the content of
    one of the two is destroyed, the file is no longer known. Then a question about
    another file can come, and one about a reason can go away.
  - **The candidate can be a wrong file,** such as the invoice of the next month. So do
    not write "You sent this file". Show both files, or at least their names and dates,
    and let the person say that they do not know.
  - `yes` returns a `derived_from` Edge from the sent copy to the file. If the file was
    only saved after the copy was first sent, it is a `near_duplicate_of` Edge.
  - `no` returns the Edge of the rule that found the candidate, and an Event that
    withdraws it. Nobody is asked again about this sent copy and this Document, or a
    file with the same bytes. If a file of another Document is nearer later, there is a
    question about that one.
  - If a file was moved after the answer, so that nobody can read it at its old path, the
    answer counts for every Document that has a version with its bytes.
- **"Why did you send this one after that one?"** comes if the file is known, another
  version of it was sent before, and no Decision has a reason that a person stated. If
  versions of several Documents were sent before, the last send counts. `because` returns
  this Decision. Its subject is the Event of the send. If the person
  [shares the reason](#sharing-a-reason), there is a second one about the file.
  - Several Documents can have the same bytes, as after a copy of a file. If one of them
    has the filename of the sent copy without its ending, only that one counts. If both
    versions were sent under the same filename, all of them count: a folder can have a
    copy of each version that was sent.
  - Two PDFs that were made from the same version bring no question.
- At most five questions come at a time: first those about a file, and of each kind the
  last send first. The 14 days count from the date of the message, so the first run over
  an old mailbox brings no questions about old mail. A date in the future counts as the
  time when the cell learned of the send.
- Several sends of the same bytes or the same text are one question, about the last one.
  A question about a reason is about the last one that came after another version.
- **Everything comes from what the person can read.** If they cannot read the right file,
  they can get a question that the cell could answer from a hidden one. If several people
  can read a sent copy, a reason that one of them states ends the question for all of
  them. A `yes` or a `no` does so for each of them who can read the file in the answer, or
  another one with the same bytes.
- **An answer stays in the cell.** That is who answered, the reason in their words, and
  how many values or paragraphs the two files have in common. To destroy the content of
  the files does not remove it.
- **Tell the person three things before they write a reason:**
  - It stays in the cell, as above.
  - Everyone who can read the message will see it, also people who get access later. So it
    should not name a file that these people cannot open.
  - It tells them that another version was sent before, also if that was from a mailbox
    that they cannot read. The question comes only if there was one.
- **To take back a reason or a `yes`, use `take_back`,** as
  [below](#taking-an-answer-back).
- **To take back a `no`, answer the question with `yes`:** `report` still has it, in the
  field `question` of the sent file. It is there for the 14 days, and as long as no file
  of another Document is nearer. After the 14 days, the [timeline](#the-timeline-of-a-file)
  has it. Do not remove the label from the Edge of the `no`. Then the cell would say that
  the copy was made from the file, as if the rule had decided it.
- **The app says who answered.** The store does not check that the Person belongs to the
  one who logged in.
- **Keep the object of a question until its answer comes,** in memory or with `pickle`. A
  second call can return another version of the file or a later send under the same `key`,
  and the answer would be about something that the person never saw. If you look a question
  up again by its `key`, compare `event.id` and `file.id` with what you showed, and for a
  question about a reason also `earlier_file.id` and `is_closed`.
- **Before you write a shared reason, get the question again,** as `is_right` does in the
  example. Somebody can have taken back the `yes` or the send while it waited, or given the
  file a new name. Then no sent file in `report` has this question in its field `reason`,
  or its `event.id` or `file.id` is another one. Do not share the reason in that case:
  colleagues would read it at a wrong file, or for a send that never happened, and
  `take_back` did not see it. Do this before you call `because`, and not again after a lost
  connection: the question is also gone if your own answer was written.
- One question takes one answer. If the connection was lost, give the drafts of the
  answer to `append` again: they keep their ids, so the answer is written once. Another
  answer to the same object raises `ValueError`. If `append` refuses the drafts with a
  `ValueError`, such as for the id of an unknown Person, call `questions` again.
- `report` says what became of each file that was sent in these 14 days, and so why there
  is no question about one. Its `state` is `known`, `open`, `answered`, `no candidate` or
  `not compared`, and `why` has the reason for the last one. For `open` and `answered`,
  `question` has the question about the candidate. `reason` has the question about the
  reason, if there is one. If `documents` is 0, the person can read no Office file, and
  gets no question about a file.
  - `files` has the known files, one version of each Document. The versions from before the
    send come first, then those with the name of what was sent, then the nearest one.
  - `events` has every send of the same bytes or the same text that the person can see, the
    last one last. `report` has one line for all of them. The first ones can be from before
    the 14 days. A reason is about one of them, so look for it with all their ids.
- In a cell with 1,400 workbooks and 140 files that were sent in the 14 days,
  `questions` took 0.1 to 0.3 seconds on a laptop, and `report` 0.3 to 1.1 seconds.

[Decision 0010](../docs/decisions/0010-questions.md) has the reasons.

#### Sharing a reason

Only those who can read the message see a reason. With `is_shared=True`, everyone who can
open the file sees it too. `because` then returns one more Decision with the same words,
and its subject is `file`, the Version in the question.

- **Let the person choose it for each reason, and do not choose it for them.** They can
  share a reason only with the answer, not later.
- **Show the name and the folder of the file each time.** The folder decides who will see
  the reason. If the person has the same file in a folder of their own and in one of the
  team, the question can be about their own. Then nobody else sees the reason.
- **Tell the person before they share:**
  - Everyone who can open this file will see the reason, now or later. Also who can open
    another file with the same content, or a later file with the same name in this folder.
  - These people learn that this version, or a file that was made from it, was sent
    outside, when, and why. They learn who said so, with name and address, and that
    another version was sent before.
  - They do not see to whom it was sent, unless the words say it.
  - Sharing cannot be stopped, and the words stay in the cell. The person can only take
    back a reason that is wrong.
- `Reader` does not show a shared reason to those who can open only another file with the
  same content. The person is told of them, because `timeline` can show it to them after
  the file was moved.
- **If the file is moved, its readers no longer see the shared reason with `Reader`.** It
  names the file at its old path. If the file is saved again at the same path, they still
  see it. `timeline` finds it after a move to a folder directly below, such as `旧/`.
- The Decision about the file has the label `x-shared-reason`, and the one about the send
  has `x-shared-as` with the `id` of the first one. So a program can tell a reason that a
  person shared from a Decision about a file that another program wrote.
- **An export can have a shared reason without the send.** This is so if its filter leaves
  out the send, or one of its recipients, and keeps the file and the Person who stated the
  reason. The person was not told of those who get exports. So let the filter leave out
  each Decision with the label `x-shared-reason`, unless they may read it. If the export
  has the reason about the send, its label `x-shared-as` still says that there was a
  shared one.
- **Another label counts for one of the two Decisions.** If you label a reason
  `restricted` later, label the shared one too.

[Decision 0013](../docs/decisions/0013-shared-reasons.md) has the reasons.

#### Taking an answer back

`take_back` returns the Events that withdraw an answer or a send. Give it a Decision, the
Edge of a `yes`, or the Event of a send, as `Reader` returns it:

```python
from mekoria_core import take_back


def withdraw(claim, words=""):
    """Take back a wrong claim. A reason can get other words in its place."""
    drafts = take_back(store, claim, person, instead=words.strip() or None)
    # If the connection is lost here, append the same drafts again.
    store.append(drafts)
```

| What was wrong | What `take_back` withdraws |
|---|---|
| a reason | the Decision, and the shared one if there is one |
| a `yes`, because it named a wrong file | the Edge, and the shared reasons about this file, or one with the same bytes, that belong to a send of the same copy. If another Edge says that the file is the right one, these reasons stay. |
| a send, because the message never left | the Event, and the shared reasons about it |

- **Do not write these Events yourself.** Those who can open the file would still see the
  shared reason, and could not notice that it is wrong. The person who takes back a claim
  often cannot see it either, such as after the file was moved, or if a colleague shared
  it. So `take_back` looks for it with the rights of the app. Show nobody the drafts: they
  can name records that this person cannot see.
- **The app decides who may take back a claim.** The store does not check it. Offer it only
  to the person who wrote the claim, and to those who can read the message. Someone who
  can only open the file gets the shared reason, and `take_back` accepts it too. Then both
  are withdrawn, also for those who can read the message. So the person who wrote a reason
  can take it back after they lost their access to the mailbox.
- **With `instead`, there is a new reason about the same send,** stated by the person who
  corrects it. It is not shared. It has the labels of the old one, such as `restricted`.
  This works at any time. Do not wait for the question to come back: it does not if the 14
  days have passed, if one of the two files is gone, or if somebody else has answered it
  too.
- **If the reason was taken back already, `instead` raises a `ValueError`.** The screen of
  the person was old, so load the reasons again. If the shared one is still there, another
  program withdrew only the one about the send. Then call `take_back` without `instead`.
  Two people who correct a reason at the same moment can still write two.
- **After a `yes` or a send was taken back, the reasons about the sends stay.** Those who
  read them can see the send, or that it was taken back.
- **Tell the person what cannot be undone.** If they take back a `yes` by mistake and say
  yes again, the shared reasons do not come back, also not those of colleagues. And
  everyone who saw such a reason can see who withdrew it, with name and address.
- **One message in two mailboxes is two sends.** A shared reason belongs to one of them. If
  the message never left, take back both Events.
- **`take_back` does not compare texts.** A `yes` also counts for a copy with the same text
  and other bytes.
  - If someone shared a reason about a send of that copy, it stays after the `yes` is
    taken back. The person who stated it can take it back, with the same words as
    `instead`. Then only the reason about the send is left. Nobody else should do this:
    the words would then be stated by them.
  - If the right `yes` is for that copy, and a wrong one for this copy is taken back, a
    reason that is right can be withdrawn too.
- **It is not for a person who wants to stop sharing a true reason.** The label `withdrawn`
  says that a claim is wrong. And `records` still gives the words to those who can open
  the file.
- If two files are no versions of one file, take back the Edge between them. It stays if
  only the reason is taken back.
- Those who could see a claim can see who took it back, and when.

#### Versions that are files of their own

If a file is sent after another one whose name differs only in the version, the question
about the reason is about these two: `is_other_file` is `True`, `earlier_file` is the one
that was sent before, and `different_files` is one more answer.

- **Ask: "Are these two versions of one file, and why did you send this one after that
  one?"**
  - Show both names and both folders. After "different files", the next question can be
    about a file with the same name in another folder.
  - Show "different files" as a choice of its own. Do not read it out of the text of the
    reason: every text is a reason, also a "no".
  - Do not ask whether the second one is a new version. If v2 is sent again after v3, a
    person would say no, and end the questions about both.
- **Two files are asked about** if their names are the same without the version, and not
  the same with it. Spaces, hyphens, dots and the like count as equal. Both have to be
  workbooks (`.xlsx`, `.xlsm`, `.xls`), or both documents (`.docx`, `.docm`, `.doc`). Both
  are in one folder, or one folder is directly in the other, such as `旧/`.
- **A version is a number** such as `v2`, `Ver.2.1`, `rev 3`, `第2版` or `初版`. A number
  alone is none, because it can also count the sheets, the branches or the months.
  `Texts(names=…)` takes other rules, and with `names=()` there are no such questions:

  ```python
  from mekoria_core import full_date, version_number


  def newest(name):
      """Find a word that your company uses for a version."""
      at = name.find("最新版")
      return None if at < 0 else (at, at + 3)


  texts = Texts(store, names=(version_number, full_date, newest))
  ```

  - `full_date` finds dates such as `20260901` and `2026年9月1日`. If the cell uses it, each
    weekly report is a version of the last one, and a person is asked about each.
  - A rule gets a name without its ending, with letters in lower case and of normal width,
    and returns the start and the end of one mark, or `None`. It is called again without
    this mark until no rule finds one.
  - If a rule raises an error, or returns something that is no mark, there are no such
    questions about this file. The result of `update` has it in `unnamed`, once, with
    the error. An error can have the filename in it, so do not show it to everybody.
- **`because` returns the Decision,** and in most cases a `derived_from` Edge between the
  two files. The Edge is left out if the times of the files do not say that the earlier
  one is older, or if the versions in their names say the opposite.
- **`different_files` returns the Edge of the rule `version-name`,** and an Event that
  withdraws it. If both files are in one folder, nobody is asked about this name in the
  folder again. If not, the answer is only about files of these two folders together.
  Then the version that was sent can still bring a question about a file in its own
  folder, and none about other folders, also if the same text is sent again. In both cases,
  there can still be a question about an older version of the same file.
- An answer counts for each person who can read both files, or both sends that the
  question was about. So it stays for the person who gave it first, also if one of the
  files is moved or deleted.
- **To correct `different_files`,** use `reason` in `report`. If `is_closed` is `True`, an
  answer closed the question, and `questions` does not return it. Ask for it: "Was this
  one made from that one, and why did you send it?" `because` then opens the series in both
  folders. Other pairs that someone called different stay closed. Get the report again
  after each answer, because one can change the others. The question is there for the 14
  days, and only if no other question about the same send takes its place. If a person said
  "different files" twice about one send, `report` has only the question about the file in
  the same folder, because that answer closed the whole folder. The other answer cannot be
  corrected there. So show both names and both folders here too.
- **To take back a reason about two files,** use [`take_back`](#taking-an-answer-back) for
  the Decision, and once more for the Edge. With only the Decision withdrawn, the cell
  still says that one was made from the other.
- With 3,000 files that all have one name without their versions, `questions` took 0.8 to
  2.6 seconds on a laptop, and `report` 2.3 to 3.7 seconds.

[Decision 0011](../docs/decisions/0011-version-names.md) has the reasons, and says what
other people can notice of an answer.

### The timeline of a file

`timeline` says what a person may know of the history of one file: which versions were
saved, which of them were sent, when, to whom and why. It also has the sends from before
the last 14 days. This goes on with the examples above. `version_id` is the id of any
version of the file, or of a sent copy:

```python
from mekoria_core import timeline

line = timeline(texts, reader, tanaka, version_id)
for one in line.entries:
    version = f"version {one.number}" if one.number else "version not known"
    if one.file:
        print(one.at, one.kind, one.file.location, one.file.filename, version)
    else:
        print(one.at, one.kind, one.copy.filename, "(its file is not known)")
    if one.known_by == "name":
        print("  is in this list only because of its name")
    to = one.event.recipients if one.event else None
    names = [line.people[id].display_name for id in to or () if id in line.people]
    if names:
        print("  to", ", ".join(names))
    for reason in one.reasons:
        print("  why:", reason.reason.text)
    if one.question and one.file and not one.is_denied:
        print("  Was", one.copy.filename, "made from", one.question.file.filename, "?")
        print("  It was saved", one.question.file.occurred_at)
if not any(one.kind in ("sent", "maybe sent", "reason") for one in line.entries):
    print("No send is known.")
if line.has_more:
    print("There are other sent files with this name.")
for other in line.others:
    print("Not in this list:", other.location, other.filename)
```

- **Write "No send is known", and not "This was never sent".** The copy can be in a mailbox
  that the person cannot read, or have another name and another text.
- **`known_by` says why a file is in the timeline.** For `path`, it is the file that you
  asked for. For `person`, somebody connected it with that file, or with another one that
  somebody connected with it. **For `name`, it is a guess:** only the version in the name
  differs, or somebody connected it with such a file.
  For `content`, the file itself is not in the timeline, and one that is had the same
  content as the copy.
- `others` has the files with such a name that are left out. Somebody called them
  different files, or connected them with a different one. Or they are in several folders
  directly below, or only the folder differs.
- **`maybe sent` is a guess too.** The copy has the name of the file, and the file is its
  [candidate](#the-file-behind-a-sent-copy). If many files have one name, such as
  `invoice.xlsx`, it is often the wrong one. This also comes for a PDF that was saved
  beside its workbook. `question` has `yes` and `no`, as
  [above](#questions-about-what-was-sent), and works also long after the send.
  - At most ten of these come, the last ones, and at most ten to which someone said `no`.
    These have `is_denied`. If the `no` was a mistake, answer the question with `yes`.
  - `number` is a guess here: the version that the copy was most likely made from. It is
    `None` if the file was saved only after the send, if the content of the copy or of an
    earlier version was destroyed, or if the cell has the PDF as a file and the workbook
    was saved again between the PDF and the send.
  - A `yes` names the version `question.file`, so show when that one was saved.
- `number` counts the contents of the files. The same number is the same content, also if
  the file was saved again without a change, or got an old content back.
- A person who can open the file, and not the mailbox, gets a [shared
  reason](#sharing-a-reason) as an entry of the kind `reason`. If the file was moved after
  it was shared, `is_moved` is `True`. `Reader` gives such a reason to nobody. `timeline`
  finds it with the rights of the app, and only after a move to a folder directly below.
  Do not show it to anybody else.
- `people` has the names for the events and for the reasons. For a reason with `is_moved`,
  `Reader.people` gives none.
- **After a move, the older versions are gone.** The cell has one Document for each path.
  The version that was moved keeps its sends. A send of an older one is missing, or comes
  as `maybe sent`, mostly without a number.
- Two files with the same bytes and the same name cannot be told apart. If both were there
  before the send, both timelines have it.
- `timeline` raises `ValueError` if the person may not read the version. It does not say
  whether the cell has one with this id.
- In a cell with 1,400 workbooks and 2,080 sent copies, a timeline took up to 0.1 seconds
  on a laptop, and 0.1 to 0.4 seconds with entries `maybe sent`. With 200 sent copies of
  one name, it took 0.4 seconds.

[Decision 0014](../docs/decisions/0014-the-timeline.md) has the reasons, and says what a
person can notice of what they cannot see.

### The directories and their backup

Nobody can read the content without the master key, also not we. It is a file of 32
bytes in the directory `keys`. `destroy` makes a new master key and destroys the
old one, because older backups of the database still have the key of the destroyed
content. [Decision 0005](../docs/decisions/0005-content-keys.md) has the reasons.

- **Leave `keys` out of every backup that keeps old files.** Whoever has an old
  master key and an old backup of the database can read what was destroyed since.
  On a Mac, `tmutil addexclusion path/to/keys` leaves it out of the backups of Time
  Machine.
- **Leave `keys` out of every snapshot of a disk too.** A snapshot has all the files
  of a volume, also those that a backup leaves out. Time Machine makes one about
  every hour and [keeps it for 24 hours](https://support.apple.com/102154), and the
  one of the last backup for longer. ZFS, btrfs and virtual machines have snapshots
  too. So put `keys` on a volume of its own that has none. On a Mac, exclude that
  whole volume from Time Machine with `sudo tmutil addexclusion -v /Volumes/name`, in
  a terminal that has Full Disk Access. Otherwise an old master key can be read until
  the last snapshot with it is gone.
- **Keep a copy of the master key in another place,** such as a password manager. Its
  name is `keys/<id of the cell>/<id of the key>.key`. No backup and no snapshot may
  keep an older one there either. The directory of the cell has one file. If it has
  more, a program was killed during a `destroy` or while it opened the cell with `keys`
  for the first time, or the cell was restored and has written nothing since. The first
  line of `content/wrapped-keys.jsonl` names the one that a copy of `content` needs.
  After a restore, or if a content was destroyed, the next write removes the others.
  Otherwise the next `destroy` does.
- **Keep both directories on an encrypted disk,** such as with FileVault or LUKS. A
  disk can still have the bytes of a file that was removed.
- **An export with content is the only copy that needs no key.** Protect it like the
  files themselves. A copy that is kept for this reason also keeps what you destroy.
- **After a `destroy`, remove the exports that still have the file.** The store does
  not change them. `exports_with` names those that it knows of. A series needs all of
  its exports, so write a new one into another directory first: it has all the records,
  and only the content that is left. Then remove the whole old directory. An export
  that was killed leaves files in a hidden directory there, with a name such as
  `.mekoria-bbxuxoqp`.
- **Do not open a copy of the cell with the same `keys`.** A `destroy` in the copy
  would destroy the master key of the cell.

`content/ocfl` is an OCFL storage root whose digests are those of the encrypted
files. Any OCFL tool that knows its layout can check it for damage without the key.
Every file there is named `content`, so the names that the sources gave are not in
the clear. The `message` of each OCFL version is the id of its Version. The
directory of each object is named by the id of its Document. That id is made from
the id of the cell, which `cell.json` has, the account, and the id of the file in
its source, such as its path. So someone who can read `content` and guesses the
account and the path can see whether the cell keeps that file.

Two more files are there for a restore. `content/wrapped-keys.jsonl` has a copy of the
encrypted key of each content. `content/records.jsonl` is a log of every record of the
cell, encrypted too. The store writes to both before the database commits.

### Back up a cell

A backup is a series of exports with no filter. If the cell has a directory `content`,
it is also a copy of that directory and of its master key. This holds even if the cell
has kept no file yet, because the log there has the records that no export has. Make the
backup on another computer, in this order:

1. Call `export` with `content=False` on the directory of the series.
2. While no program writes to the cell, copy `content` to a new directory. Keep the
   last copy until step 5.
3. Copy the master key that the first line of the new `wrapped-keys.jsonl` names, if
   you do not have it yet. If `keys` does not have it, a content was destroyed after
   step 2: begin again at step 1.
4. Copy the exports, up to the one of step 1.
5. Remove the older copies of `content` and of the master key.

If the cell is lost before step 3 is done, restore it from the last backup. After
step 3, use the new copy of `content`, with the exports that you have: those of the last
backup will do. A restore needs an export, so your first backup is of use only after
step 4.

- **What the cell wrote after the last copy of `content` is lost** with the cell. If it
  has no `content`, that is what it wrote after the last export. A connector finds its
  Documents and Versions in the source again. A Decision is gone, and so is a hold.
- **Do not use a series with content for this.** Its exports have the files in the
  clear, and the series needs all of them. So after each `destroy`, you would have to
  begin a new series and remove every copy of the old one.
- **Make a backup at once after each `destroy`.** Until then, the last backup still has
  the content and its key, and a restore from it brings the content back, with no
  Tombstone. Once its master key is gone, nobody can read any content of the old copy.
- **If the master key or `content` is lost, a cell that kept a file cannot be
  restored,** also not its records alone. The exports still have the records, and any
  program that knows the spec can read them.
- **A backup of the database is of use only if it has everything.** After you put it
  back, open the store and call `export` on the directory of each series, before
  anything else. If one of these raises an error, the backup is too old: do not use it,
  and restore the cell. If you write to it instead, its records get positions that the
  exports have already used. If the cell has `content`, each write compares the database
  with the log there, and is refused if the log has more. There is one exception. If a
  program was killed, the disk was full or the computer lost power right after a
  transaction, and nothing was written since, a database without this transaction looks
  as if it had undone it. The next write then removes its records from the log, and can
  remove its files.

### Restore a cell

`restore_store` makes the store again in an empty database, from a series of exports
and the directory `content`:

```python
from mekoria_core import restore_store

restored = restore_store(
    "dbname=restored user=owner",
    "path/to/exports",
    app_role="app",
    reader_role="reader",
    content="path/to/content",
    keys="path/to/keys",
)
print(restored.records, restored.from_log, restored.unreadable)
```

Before you call it:

- **If only the database is lost, use the directories `content` and `keys` of the
  cell.** They have everything that it wrote, and a backup can be older.
- **Do not give it your only backup.** The new store goes on in the directories that you
  give. So copy `content` and the exports from the backup, and put the master key at the
  place that is described above. Let only the user of the program read `keys`: set the
  permissions to 700 for the directories and 600 for the file.
- **If the cell wrote several series, give the one whose last export is the newest,**
  also if someone else got it. A record that neither this series nor `content` has is
  lost, and its position gets another record. `mekoria validate` then says `invalid` for
  the new exports together with those that have the lost record.
- Give the whole series, with no filter. If the cell had a directory `content`, give it
  too, also if it kept no file. If it had none, leave out `content` and `keys`.
- Make the database as in the first example. If your `access_max_age` was not 24 hours,
  give it again: neither the exports nor `content` have it.
- **Only one store can go on with a cell.** The restore cannot see whether the old one
  still writes. If both do, they use the same positions for different records, and their
  exports do not fit each other.

What it does:

- The records get their old positions, so the store goes on with the same series. Those
  from after the last export come from the log in `content`. `from_log` is their number.
- It reads every content once. `unreadable` has the ids of the Versions whose content is
  damaged or gone. The store works without them, with three limits:
  - An export that would have the content of one of them raises an error, until you have
    destroyed it.
  - If keys are damaged, `destroy` refuses until one call names all the Versions with a
    damaged key. A call with all of `unreadable` does that.
  - If the files of a whole Document are gone, the cell cannot keep the content of its
    later Versions. A `run` that would keep one raises `RuntimeError`, and saves nothing
    more of its Source until `keeps` leaves out this Document. If all contents of the
    Document had been destroyed, `unreadable` does not have it, and only the `run` shows
    that its files are gone.
- It refuses a `content` if `cell.json`, the log, `wrapped-keys.jsonl` or an inventory
  is missing or damaged. It also refuses one with a damaged `changing`, the file that a
  killed program leaves. Use another copy then. Two kinds of damage are no reason to
  refuse: a line of the log whose records the exports have, and a line of
  `wrapped-keys.jsonl` after the first. That line is the key of one content, and the
  Version is in `unreadable` then.
- It refuses a `content` that lacks a file of the exports, because it is older. If you
  have no newer copy, remove the last export from a copy of the series, and try again.
  What only that export has is then lost.
- It cannot see that the end of the log is missing. That looks like an older copy. So
  compare `records` with the number that you expect.
- If it raises an error, the database is as it was, and you can call it again. If you
  interrupt it at the very end, the cell can be complete. A second call then raises
  `DuplicateSchema`, and you can open the store.

After it:

- **Write an export, and make a new backup.** The first write removes every other master
  key of the cell from `keys`. If `content` still had the key of a content that was
  destroyed, the restore has made a new master key. Your old copies of `content` and of
  the master key can still open what was destroyed. So remove them when the new backup
  is complete.
- Remove `keys` from the old computer.
- The store knows only the exports of the series that you gave. For another series,
  start in a new directory. `exports_with` does not name the exports of the other
  series, so look for them yourself after a `destroy`.
- The next run of each connector reads its whole source, and writes what the cell does
  not have. Give the connector exactly the same `account` as before. With another one,
  the cell gets every record of the source a second time, and cannot remove them. A
  reader sees no Document of a Source before that run is complete.

[Decision 0007](../docs/decisions/0007-restore.md) has the reasons. On a laptop
that did other work too, a restore of 20,005 records took 4 to 12 seconds, and one of
10,006 records with 5,000 small contents 6 to 7 seconds. With 8,000 transactions of one
record each after the last export, it took 1 to 2 seconds.

## What the store guarantees

- **Records stay as they are.** The role of the app can add a record, and has no
  permission to change or remove one. The same goes for the list of exports.
  `Store` does not open with a role that could: a superuser, the owner of the
  tables or of the database, a role that can create roles or reach the files or
  programs of the server, one with such a permission, or a member of one of these.
- **The order has no gap.** Records get the positions 0, 1, 2 and so on, also when
  several programs write at the same time or when a write fails. The database
  itself refuses a position whose predecessor is not there.
- **A record is written once.** A draft with an id that the cell has is left out,
  so reading a source again adds nothing.
- **A record follows the spec.** The store refuses a record that names one that
  does not come before it, or one of the wrong type. It also refuses a `relabeled`
  Event that gives a record a label which that record cannot have, such as a hold on
  a Person or `withdrawn` on a Version.
- **An export has every record that the cell had when it began.** A record that
  another program writes while the files are written is in the next export. The
  store continues only a series whose last export it wrote itself, or was restored
  from. So after a backup of the database is put back, it refuses a directory whose
  last export is newer than the backup.
- **Times are those of the clock.** A record and an export get the time of the
  computer's clock, also if it went back. `mekoria validate` then gives the note
  `time-order`, and the export is still valid. Several computers that write to one
  cell need clocks that agree, or the note appears for this reason too.
- **A content is there before its record.** The encrypted file is on the disk before
  the database commits the record. If a program is killed in between, the next one
  that writes removes the file.
- **Nobody can read a destroyed content from the store again,** also not with an
  older backup of the database, if no copy of the old master key is left. An export
  that was written before still has the content. If a program is killed while
  it destroys a content, either nothing was destroyed, or the next program that
  writes finishes the work and writes the Tombstone.
- **A destruction is refused if another key is damaged.** `destroy` encrypts the keys
  of all the other contents again, and cannot do that with a damaged one. Put this
  key back from `content/wrapped-keys.jsonl`, or destroy its content in the same call.
- **A reader sees a Document only by the access list that its source gave last,** by
  the principals that the app gives. That list is as old as the start of the last
  run that read all of the Source, at most, by the clock of the database. A Document
  is hidden if its source gave no access list, and if the lists of its Source are
  older than the maximum age.
- **`Reader` refuses these roles, which could see more or change what it sees:** a
  superuser, one exempt from row-level security, one that can replicate, one to which
  another policy applies, as to the app, or one that may read another table of the
  cell or change any of them. It also refuses the owner of the schema, of an object in
  it or of the database, one that may create objects in the schema, one that can
  create roles, a member of `pg_read_server_files`, `pg_write_server_files` or
  `pg_execute_server_program`, and a member of one of these roles. It goes by the role
  that logs in. And it refuses tables whose row-level security is off.
- **`Reader` does not find every way around the policies.** Give the reader role
  nothing but what `create_store` gives it. A view or a function that the owner made
  can read the tables with the rights of the owner, and a function of the server,
  such as `pg_read_binary_file`, can read their files.
- **An export of a filtered series adds no content that a new series would leave
  out.** `export` refuses if the filter leaves out the Version, its Document or its
  Source by then. What an earlier export gave out stays there.

The store checks a record before it adds it, and the database checks only the
position and the id. So let no other software use the role of the app. A row that
other software adds cannot be removed, and it can stop every later write. Let no
software but `Reader` use the reader role, and no other role connect to the database:
it could hold the lock that a store takes to write, or that of a run.

The owner of the tables can change a record. `export` refuses a new record that
does not have the hash that was saved with it. It does not notice a change if the
hash was changed too, or if the record is in an earlier export of the series.

One database holds one cell.

## Develop

The tests need the programs of PostgreSQL, such as `initdb`. They start a server
of their own in a temporary directory, with no network port, and do not touch
another one. One test checks the stored files with
[rocfl](https://github.com/pwinckles/rocfl), and is skipped if it is not installed.

```sh
cd core
uv sync
uv run ruff check
uv run ruff format --check
uv run ty check
uv run pytest
```
