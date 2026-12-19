---
status: accepted
date: 2026-12-19
---

# An Event records that a Version's bytes were copied later

A cell does not copy the bytes of every file it sees. For many Versions it keeps
a digest, or a reference to a system that the customer controls. Some of those
Versions matter later, for example because someone sends the file outside or a
Decision names it. The cell then copies the bytes, while the source still has
them.

A record is never rewritten, and a Version's content pointer is a field of the
Version. The first draft of the spec could therefore not say that the cell has
the bytes now.

The cell now writes an Event with the action `embedded`. It targets the Version
and carries the new pointer, with the same digest as the Version's own. The
pointer that counts is the Version's *effective pointer*: that of the Event if
there is one, and otherwise the Version's own.
[Section 4.3 of the spec](../../spec/spec.md#43-version) defines it, and
[section 4.5](../../spec/spec.md#45-event) has the rules for the Event.

A label that changes works in the same way. A `relabeled` Event targets a record
and carries the change, and the record keeps the labels it was written with.

## Considered options

**A new pointer in the same Version.** This changes the record, and with it its
leaf hash and the root of the record tree. A reader with an older checkpoint
would see the change as tampering.

**A second Version record with an `embedded` pointer, and a `duplicate_of`
Edge.** This needs no change to the format. One version of a file would be two
records, though, with two `id`s. Earlier Events, Edges and Decisions name the
first one, which still has no bytes, so every reader would have to follow the
Edge. The `id` of a Version comes from its `native_id`, so the second record
would also need a `native_id` that the source did not give.

**A ninth record type for a copy.** It would have only the fields that it needs,
and no `actor_id`. It also needs a schema, a model, a file in every export, a
count in every manifest and a class in the vocabulary. An Event already has a
target and the person who is responsible.

**The content pointer outside the Version, always in a record of its own.** Each
Version would have one form. A cell that embeds a file at once, which is the
usual case, would write two records for it, and a reader would need both to know
the digest of a Version.

**An action of the Event.** It changes one schema: a new value of `action`, and
the field `content`, which only this action has. The field `changes` is the same
for `relabeled`. This is what we chose.

## Consequences

- A reader needs the Events to know whether the cell has the bytes of a Version,
  and a reader of a series needs those of the later exports too. The bytes are
  in the export that holds the Event, which can be a later one than that of the
  Version.
- A filtered export holds the Event exactly when it holds the Version or an
  earlier export of the series does. The Event has the digest, and often the
  file name, of the Version.
- `actor_id` is required, as for every Event. When a rule of the cell copies the
  bytes, it names the person who is responsible for the rule, as in a Tombstone.
- The numbers of the versions in an OCFL object follow the order in which the
  cell copied the bytes. `v2` can hold an older version of the file than `v1`.
- A Version gets at most one such Event, and none after a Tombstone. A cell that
  gives up its copy destroys the content and writes a Tombstone.
