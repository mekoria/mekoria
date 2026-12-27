---
status: accepted
date: 2026-12-21
---

# A reader sees a Document by the access list that its source gave last

Nobody may see a document in Mekoria that they cannot see in its source
([SECURITY.md](../../SECURITY.md)). A Version has an `access` list, but it is the
list of the moment when the record was written. A source can change who can read a
file without a new version, and the spec cannot record that change
([open question 2](../../spec/spec.md#open-questions)). A person who lost access in
the source would still be on the list of the record.

So the store keeps the list that the source gave last for each Document as working
state, in tables that the app may change. It is no record. A run that writes a new
Version, or a new Event about a Version, replaces the list of the Document in the same
transaction. A run that reads all that the connector gives replaces the lists of the
Documents that the connector gives, and notes when the lists of the Source were last
complete: the start of that run. A Source has one run at a time.

The database decides what a reader sees, with row-level security on the records, the
contents and their keys. A reader role sees a Document, its Versions, and the Events
and Tombstones about them, also an Event about such an Event, if one of the person's
principals, or `anyone`, is on the list of the Document, and if the lists of its
Source are not older than a maximum age, 24 hours by default. The app gives the
principals of the person at the start of each transaction. Of the other records, the
reader role sees only some Edges and Decisions, and the Events about these, as
[0012](0012-claims-in-the-reader.md) says.

## Considered options

**The `access` of the Version.** It needs no new table. But it keeps showing a
document to a person who lost access in the source, until the source makes a new
version.

**An Event for each change of a list.** The history would be in the records and in
the exports, and a filtered export by permission could show which list it used. It
needs a new version of the spec. The current list is still needed to answer quickly,
so the tables would come too.

**A filter in the app only.** One query that forgets the condition shows every
document to everyone.

**One database role for each person.** PostgreSQL itself would know who reads, so a
compromised app could not read as another person. Every person in Entra ID would need
a role, made and removed as people come and go.

**A time for each list.** An incremental connector gives only what changed, so the
list of a file that did not change would grow old, and the file would be hidden. The
time is therefore that of the Source, and a connector gives a version again when the
list of its Document changes.

**Runs of one Source that overlap.** The store could compare when the runs began, and
keep the lists of the later one. But a person can then keep a Document that they lost
in the source: if the later run fails or skips a content after it has replaced a list,
or if the earlier one writes a new Version. The gain is small, because the runs share
one cursor and mostly read the same.

## Consequences

- A connector that gives access lists must give a version again when the list of its
  Document changes, or give the lists of all Documents of the Source at the end of
  each run, with `lists_of`. A run that has read all that the connector gave is taken
  as a check of every list of the Source.
- A list is as old as the start of the last such run, at most. A run that takes
  longer than the maximum age hides its Source when it ends.
- A Document that the connector no longer gives keeps its list, also if the file was
  deleted in the source or the account can no longer reach it, unless the connector
  gives it another one in `lists_of`, or none. The store asks for all lists after each
  run, because the cursor cannot tell which lists are old: it is not saved if a version
  was skipped, so one file that can never be read would keep the lists of deleted files
  in force.
- The connector for a folder gives no list for a file that is gone from its path. If it
  went by the path alone, a file that was moved out of a folder would be shown to
  everyone who can open that folder later. So after a move, a reader sees the file only
  under its new path, and not the versions from before the move.
- A list counts for the whole Document. If a list gets wider, the new people also see
  the versions from before. In a folder they could never open those, and one can be of
  an earlier file with the same path. The README of the package says so. A list for each
  version would hide the history from everyone who is added to a list later, and needs
  other tables.
- A second run of a Source raises an error while the first one goes on. The lock
  belongs to the connection to the database. If a computer dies during a run, no other
  run of the Source can begin until the server ends that connection. If only the
  program is killed, a process that it made with fork can keep the connection.
- `append` changes no list. A Version that an app appends is seen by the list that its
  Document has.
- If a connector gives several versions of a Document in different batches, a person
  can see the Document by the list of an earlier one until the run ends. If the run
  fails, this lasts until the next one that reads all.
- Each run compares the lists of all the Documents that its connector gave with those
  in the tables, and writes what differs. No other store can write meanwhile. With
  40,000 Documents and no change, this took 0.2 seconds on a laptop.
- The clock of the database says how old a list is. If it was ahead during a run and
  is right again, the time of the lists is in the future, and nobody sees the
  Documents of the Source until the next complete run, or until the clock reaches that
  time. In the second case, the lists count as new from that moment, for the maximum
  age. If the clock goes back by less than the age of the lists, they count as younger
  by that much.
- If the connector of a Source stops running, nobody sees its Documents after the
  maximum age.
- The database cannot check the principals that the app gives. Row-level security
  stops a query that leaves out the condition, and not an app that gives the wrong
  principals. The app must give each principal as the source names it, because they
  are compared character for character.
- A reader sees no Source and no record of a Person. Who sees an Edge or a Decision, and
  the names of the Persons, is a rule of its own: [0012](0012-claims-in-the-reader.md).
- The current lists are not in the exports. An export cannot show who can read a
  Document now.
- PostgreSQL refuses `COPY FROM` into a table with row-level security, so a
  destruction writes the keys again with `INSERT`. With 1,000,000 keys, both took 10
  to 15 seconds on a laptop.
- PostgreSQL cannot store a principal with the character U+0000, and its index refuses
  one of about 2,700 bytes that it cannot compress. A principal with that character or
  with more than 2,000 bytes is left out of the list, which can hide a Document and
  cannot show one. Otherwise it would stop every run of its Source.
