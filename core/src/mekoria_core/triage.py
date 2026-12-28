"""Questions to a person about the files that they sent, and the records of the answers.

    for one in questions(texts, reader, principals):
        ...                                     # show it, and get the answer
        store.append(one.yes(person_id))

There are two questions, because two things are in no file: which file of the cell a
sent copy was made from, if no file has the same text, and why another version was sent
than before. The other version can be a file of its own, with a name that differs only
in the version. Then the second question also asks whether both are versions of one
file. `questions` stores nothing. It works the questions out from the records each time,
and an answer is a record.

Everything here is worked out from what the person may read. So neither a question nor a
missing one tells them of another file.

Sections named here are those of the spec, in `spec/spec.md`.
"""

import json
import time
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import chain, islice
from typing import Any, ClassVar, Literal
from uuid import UUID

from mekoria import ids
from mekoria.models import (
    Decision,
    Edge,
    Event,
    Record,
    StatedReason,
    Version,
    record_from_dict,
)
from mekoria.sdk import Draft
from mekoria.values import instant
from mekoria_core.names import is_older
from mekoria_core.reader import Principal, Reader
from mekoria_core.reasons import SHARED_AS, SHARED_REASON, withdrawal
from mekoria_core.store import Store, _closing
from mekoria_core.texts import (
    Candidate,
    Texts,
    _Column,
    _File,
    _Folder,
    _sent_at,
    _stem,
    _versions,
    _when,
    _Why,
)

_DAYS = 14
"""How long after a send there are questions about it."""
_MOST = 5
"""How many questions a person gets at a time."""
_VERSION_NAME = "version-name"
"""The name of the rule whose withdrawn Edge says that two files are no versions of one.
Every later version of this module has to read such an Edge like that."""
_SENT = "This version was sent for the stated reason."
"""The statement of each reason. It is always the same, and says nothing of the earlier
file: a filtered export can leave that one out."""
_FILE_SENT = (
    "This version, or a file that was made from it or is nearly the same, was sent "
    "outside for the stated reason."
)
"""The statement of each shared reason, which is about the file and not about the sent
copy. What was sent can be a PDF of it, or a copy with a changed cell. Or the file was
saved only after the send."""


@dataclass(frozen=True, eq=False, kw_only=True)
class _Question:
    """What the two questions have in common.

    A question has the ids of the records of its answer. So the drafts of one object can
    be given to `Store.append` twice, such as after a double click or if the connection
    was lost, and are written once. It takes one answer: the store would leave out a
    second one without an error. If `append` refuses the drafts with a ValueError, as
    for an unknown Person, get the question again.

    Keep the object until the answer comes. It can be pickled. Another object for the
    same question can have another file, and writes other records.
    """

    event: Event
    """The Event that says that the file was sent. If it was sent several times, this is
    the last one, and for a `ReasonQuestion` the last one that came after another
    version."""
    version: Version
    """The Version that was sent."""
    _keys: tuple[str, ...] = field(repr=False)
    """The names that the question can have had: one for each send, the first one
    first."""
    _ids: tuple[str, ...] = field(
        init=False,
        repr=False,
        default_factory=lambda: (ids.uuid7(), ids.uuid7(), ids.uuid7()),
    )
    _answer: list[tuple[str, ...]] = field(init=False, repr=False, default_factory=list)

    @property
    def key(self) -> str:
        """The name of the question, for `skip`. It has the first Event that sent the
        file, and the Document that a question about a file is about. So it stays the
        same if the file is sent again, or if another version of the Document is nearer.
        If the cell learns of an older send, the key changes, and `skip` still knows the
        old one. If someone withdraws the first send, a question that was skipped can
        come again. The key does not say which version the person saw."""
        return self._keys[0]

    def _take(self, *answer: str) -> None:
        if self._answer not in ([], [answer]):
            raise ValueError("this question has another answer already")
        self._answer[:] = [answer]

    def _denied(self, rule: str, edge: dict[str, Any], person_id: str) -> list[Draft]:
        """Return the Edge that a rule would write, and the Event with which a person
        withdraws it."""
        ends = edge["relation"], edge["subject_id"], edge["object_id"]
        id = ids.edge_id(self.event.cell_id, *ends, rule)
        decided_by = {"kind": "rule", "rule": rule, "rule_version": "1"}
        return [
            Draft(Edge, id, edge | {"decided_by": decided_by}),
            withdrawal(self._ids[1], id, person_id),
        ]


@dataclass(frozen=True, eq=False, kw_only=True)
class FileQuestion(_Question):
    """Is this the file that you sent?

    The file can be a wrong one. If the right one is not in the cell, it can be the
    invoice of another month. So show the person both files before they answer.
    """

    kind: ClassVar[Literal["file"]] = "file"
    file: Version
    """The file of the cell that the sent copy was most likely made from."""
    candidate: Candidate
    """How the file was found, and how much of the text both have."""
    _unit: str = field(repr=False)
    """What the texts have, for the evidence."""

    def yes(self, person_id: str) -> list[Draft]:
        """Return the Edge between the sent copy and the file, as the person decided it.

        If the file was saved before the copy was first sent, the copy is `derived_from`
        it. Otherwise the file had no such version yet, and the Edge is
        `near_duplicate_of`. person_id is the id of a Person of the cell. Raises
        ValueError if this question has another answer.
        """
        self._take("yes", person_id)
        edge = self._edge()
        if not self.candidate.was_saved_before:
            edge["relation"] = "near_duplicate_of"
            edge["similarity"] = self.candidate.similarity
        edge["decided_by"] = {"kind": "person", "person_id": person_id}
        return [Draft(Edge, self._ids[0], edge)]

    def no(self, person_id: str) -> list[Draft]:
        """Return what says that the sent copy was not made from the file: the Edge
        `derived_from` of the rule that found it, and the Event with which the person
        withdraws it. Write both in one call of `Store.append`.

        Then nobody who can read this sent copy is asked again about it and the Document
        of the file, or a file with the same bytes. Do not take the label off again. The
        Edge would say that the copy was made from the file, and nobody decided that. If
        the person was wrong, answer the question in `SentFile.question` with `yes`, or
        after the 14 days, the one in `TimelineEntry.question`.

        person_id is the id of a Person of the cell. Raises ValueError if this question
        has another answer.
        """
        self._take("no", person_id)
        return self._denied(self.candidate.rule, self._edge(), person_id)

    def _edge(self) -> dict[str, Any]:
        return _edge(self.version, self.file, [self.event], self._evidence())

    def _evidence(self) -> str:
        one = self.candidate
        if one.common is None:
            return "Both files have the same name without the ending."
        share = f"{one.common} of their {one.different} different {self._unit}"
        return f"Both files have {share}."


@dataclass(frozen=True, eq=False, kw_only=True)
class ReasonQuestion(_Question):
    """You sent this version after another one. Why?

    If `is_other_file`, the two are files of their own, and only their names say that
    they can be versions of one. Then ask two things at once: "Are these two versions of
    one file, and why did you send this one after that one?" Do not ask whether it is a
    new version. If the older file is sent again, the true answer is no, and that would
    end the questions about the whole series.

    If `is_closed`, somebody said that files of this series are different files. Then
    ask: "Was this one made from that one, and why did you send it?"
    """

    kind: ClassVar[Literal["reason"]] = "reason"
    file: Version
    """The version of the file that was sent."""
    earlier: Event
    """The last Event before that sent another version of the file."""
    earlier_file: Version
    """That version of the file. It can be one of another Document."""
    is_closed: bool = False
    """Whether an answer with `different_files`, about these two files or others of the
    series, ended this question. `questions` leaves it out, and `SentFile.reason` has
    it."""
    _is_derived: bool = field(repr=False)
    """Whether `because` says that the file was made from the earlier one."""

    @property
    def is_other_file(self) -> bool:
        """Whether the two versions are of two Documents."""
        return self.file.document_id != self.earlier_file.document_id

    def because(
        self, reason: str, person_id: str, *, is_shared: bool = False
    ) -> list[Draft]:
        """Return the Decision with the reason that the person stated. If the two are
        versions of two Documents, there can also be the Edge `derived_from` between
        them. Write all of them in one call of `Store.append`, in this order.

        The person said that both are versions of one file, and not which one was made
        from the other. So there is no Edge if the times or the names do not say that
        the earlier file is the older one. If `is_closed`, the person was asked just
        that, and there is always one. It opens the series again.

        reason is in the words of the person, and stays in the cell also if the file is
        destroyed. Everyone who can read the message sees it with `Reader`, also people
        who get access later. It can name what they cannot open. And there is a reason
        only if another version was sent before, so it tells them of that send, also if
        that one is in a mailbox that they cannot read. The app has to say both before
        the person writes.

        If is_shared, everyone who can open `file` sees the reason too, also if they
        cannot read the message. Then a second Decision with the same words comes first,
        about `file`. Show the name and the folder of `file` before the person chooses
        this, and tell them what the README lists. They cannot stop it later. If the
        reason is wrong, `take_back` withdraws both.

        person_id is the id of a Person of the cell. Raises ValueError if the reason is
        empty, or if this question has another answer. Whether the reason is shared is a
        part of the answer.
        """
        if not reason.strip():
            raise ValueError("the reason is empty")
        if is_shared and len(self._ids) < 3:
            # An older version of this module pickled it, with no id for the third one.
            raise ValueError("this question is too old to share a reason: get it again")
        self._take("because", reason, person_id, *(["shared"] if is_shared else []))
        decision = {
            "subject_id": self.event.id,
            "statement": _SENT,
            "reason": {"kind": "stated", "text": reason, "stated_by": person_id},
            "occurred_at": self.event.occurred_at,
        }
        drafts = []
        if is_shared:
            shared = decision | {
                "subject_id": self.file.id,
                "statement": _FILE_SENT,
                "labels": {SHARED_REASON: True},
            }
            drafts.append(Draft(Decision, self._ids[2], shared))
            decision["labels"] = {SHARED_AS: self._ids[2]}
        drafts.append(Draft(Decision, self._ids[0], decision))
        if self._is_derived:
            decided_by = {"kind": "person", "person_id": person_id}
            edge = self._edge() | {"decided_by": decided_by}
            drafts.append(Draft(Edge, self._ids[1], edge))
        return drafts

    def different_files(self, person_id: str) -> list[Draft]:
        """Return what says that the two are not versions of one file: an Edge
        `derived_from` of a rule, and the Event with which the person withdraws it.
        Write both in one call of `Store.append`.

        If both files are in one folder, nobody who can read them, or the two sends, is
        asked any more about files of this series there. If one folder is in the other,
        that holds only for a file of the one and a file of the other. Then the version
        that was sent can still bring a question about a file of its own folder, and
        none about other folders. So call `questions` again after this answer. Do not
        take the label off again: the Edge would say that one file was made from the
        other. If the person was wrong, answer the question in `SentFile.reason` with
        `because`.

        person_id is the id of a Person of the cell. Raises ValueError if both are
        versions of one Document, or if this question has another answer.
        """
        if not self.is_other_file:
            raise ValueError("both are versions of one Document")
        self._take("different files", person_id)
        return self._denied(_VERSION_NAME, self._edge(), person_id)

    def _edge(self) -> dict[str, Any]:
        # The names themselves could name a file that a filtered export leaves out.
        why = "Their names differ only in the version."
        return _edge(self.file, self.earlier_file, [self.event, self.earlier], why)


def _edge(
    subject: Version, object: Version, sends: Iterable[Event], why: str
) -> dict[str, Any]:
    """Return an Edge `derived_from`, without who decided it."""
    return {
        "relation": "derived_from",
        "subject_id": subject.id,
        "object_id": object.id,
        "evidence": [*({"record_id": one.id} for one in sends), {"description": why}],
        # As section 3 says for an Edge.
        "occurred_at": max(subject.occurred_at, object.occurred_at, key=instant),
    }


@dataclass(frozen=True)
class SentFile:
    """What the cell knows about one file that a person sent."""

    event: Event
    """The last Event that says that it was sent."""
    version: Version
    """The Version that was sent then."""
    state: Literal["known", "open", "answered", "no candidate", "not compared"]
    """- `known`: the person may read the file that it is or was made from.
    - `open`: there is a candidate, and nobody has said yes or no.
    - `answered`: someone said that the candidate is not the file.
    - `no candidate`: no file is near enough, or none has the name.
    - `not compared`: the text of the sent copy could not be compared, and no file has
      the name either. `why` has the reason."""
    why: _Why | Literal["not kept", "destroyed"] | None = None
    """Why the text was not compared: the cell never kept the content, someone destroyed
    it, or as `Reading.skipped` says."""
    files: tuple[Version, ...] = ()
    """The known files, if the state is `known`: one version of each Document that the
    person may read. The versions from before the send come first, then those with the
    name of what was sent, then the one nearest to the send."""
    events: tuple[Event, ...] = ()
    """Every Event that the person may see and that says that a file with these bytes or
    this text was sent, the last one last. The first ones can be from before the 14
    days. A reason is about one of them: `Reader.about` finds the reasons with all their
    ids."""
    question: FileQuestion | None = field(default=None, compare=False)
    """The question about the candidate, if the state is `open` or `answered`. A person
    who said no by mistake can answer it with `yes`, as long as it is about the same
    file. Two of these objects are equal also if their questions are about different
    files."""
    reason: ReasonQuestion | None = field(default=None, compare=False)
    """The question about the reason, if nobody has stated one. If it `is_closed`, a
    person who gave the answer `different_files` by mistake can answer it with
    `because`. If there were two such answers about this send, it is the question about
    the file in the same folder. Get the report again after each answer: another line
    can have the same two files."""


@dataclass(frozen=True)
class Report:
    """What became of the files that a person sent in the last 14 days."""

    sent: tuple[SentFile, ...]
    """One for each file, the last one first."""
    documents: int
    """How many workbooks and documents outside a mailbox the person may read. If there
    are none, they get no question about a file."""


def questions(
    texts: Texts,
    reader: Reader,
    principals: Iterable[Principal],
    *,
    skip: Collection[str] = (),
) -> list[FileQuestion | ReasonQuestion]:
    """Return the questions for a person, at most five.

    principals are those of the person, as for `Reader`. They get a question about each
    file that they may see was sent outside in the last 14 days:

    - a `FileQuestion` if they may read no file that is known to be the one, and there
      is a candidate. A file is known if it has the same bytes or the same text as the
      sent copy, or if a person said that it is the one.
    - a `ReasonQuestion` if the file is known, another version of it was sent before,
      and no Decision has a reason that a person stated. If one of several files with
      the same bytes has the name of what was sent, only that one counts, unless both
      versions were sent under one name. The other version can be a file of the same
      series: its name differs only in what the name rules of `Texts` find, and it is in
      the same folder, or one of the two folders is directly in the other.

    The questions about files come first, and of each kind the file that was sent last.
    Two sends of the same bytes or the same text are one file. An answer counts at once:
    call `Texts.update` after each run, and it need not be called after an answer.

    skip has the `key` of each question that the person could not answer. Keep them, or
    the same five come each time.

    Raises ValueError if reader is that of another cell.
    """
    person = _Person(texts, reader, principals)
    sent = person.sent()
    found = chain(person.about_files(sent), person.about_reasons(sent))
    skip = set(skip)
    return list(islice((one for one in found if skip.isdisjoint(one._keys)), _MOST))


def report(texts: Texts, reader: Reader, principals: Iterable[Principal]) -> Report:
    """Return what became of each file that a person may see was sent outside in the
    last 14 days. It says why there is no question about a file.

    Raises ValueError if reader is that of another cell.
    """
    return _Person(texts, reader, principals).report()


@dataclass(eq=False, slots=True)
class _Content:
    """Some bytes or a text, and the Versions that the person may read with it."""

    key: str
    has_text: bool
    versions: dict[str, _File] = field(default_factory=dict)
    files: dict[str, _File] = field(default_factory=dict)
    """The files that it is known to be, by their ids: those of `versions` that are no
    sent copy, and those that a person said it was made from."""
    refused: set[str] = field(default_factory=set)
    """What someone said it was not made from: ids of Documents, and digests of
    bytes."""

    def is_refused(self, file: Version) -> bool:
        return not self.refused.isdisjoint((file.document_id, file.content.digest))


@dataclass(eq=False, slots=True)
class _Send:
    """One Event that sent a content, and the files that it can have sent."""

    event: Event
    content: _Content
    name: str
    """The name of the sent copy without its ending."""
    files: dict[str, _File]
    """The version of each Document: the last one with the content from before the send,
    or if there is none, the first one. If the Document had several names with this
    content, those with the name of the sent copy come before the others. The Documents
    are in this order too, the best one first."""
    named: set[str]
    """The Documents that have this name too, or if there are none, all of them."""

    def is_of(self, document: str, other: _Send) -> bool:
        """Whether this send and another one, which both can be of a Document by their
        contents, can be of it by their names.

        A file often begins as a copy of another one, and then both have a version with
        the same bytes. If each was sent under its own name, they are two files. If the
        names are the same, it can be a file that has a copy of each sent version.
        """
        return self.name == other.name or document in self.named & other.named


@dataclass(eq=False, slots=True)
class _Sent:
    """A content that was sent, and the valid Events that say so, the last one last."""

    content: _Content
    files: list[_File]
    """The files of the content, the one that was saved last at the end."""
    events: list[Event]

    @property
    def last(self) -> Event:
        return self.events[-1]

    def keys(self, kind: str, *more: str) -> tuple[str, ...]:
        """Return the names of a question: one for each send."""
        return tuple(":".join((kind, one.id, *more)) for one in self.events)

    def ids(self) -> Iterator[str]:
        """Yield the ids of the sends and of the files."""
        yield from (one.id for one in self.events)
        yield from (one.id for one in self.files)

    def name(self, event: Event) -> str:
        return _stem(self.content.versions[event.target_id].filename)

    def send(self, event: Event) -> _Send:
        name = self.name(event)
        [sent_at, _] = _time(event)

        def fit(item: tuple[int, _File]) -> tuple[bool, bool, int]:
            [at, one] = item
            is_before = instant(one.occurred_at) <= sent_at
            # The nearest one to the send, on both sides of it.
            return is_before, _stem(one.filename) == name, at if is_before else -at

        files: dict[str, _File] = {}
        for _, one in sorted(enumerate(self.files), key=fit, reverse=True):
            files.setdefault(one.document_id, one)
        named = {one.document_id for one in self.files if _stem(one.filename) == name}
        return _Send(event, self.content, name, files, named or set(files))


@dataclass(eq=False, slots=True)
class _Pair:
    """A send of a file, and an earlier one of the same Document or the same series."""

    send: _Send
    earlier: _Send
    document: str
    before: str
    """The Document of the earlier file."""

    @property
    def file(self) -> _File:
        return self.send.files[self.document]

    @property
    def earlier_file(self) -> _File:
        return self.earlier.files[self.before]

    def has_two_versions(self) -> bool:
        """Whether two different versions were sent.

        If both contents have a text, the two texts differ. A PDF has none, so two PDFs,
        or a workbook and its PDF, can be of one version of the file.
        """
        one, earlier = self.send.content, self.earlier.content
        if one.key == earlier.key:
            return False
        if one.has_text and earlier.has_text:
            return True
        if self.file.text and self.earlier_file.text:
            return self.file.text is not self.earlier_file.text
        return self.file.digest != self.earlier_file.digest

    def order(self) -> tuple[Any, ...]:
        """Return what decides between several earlier sends: the last one counts. If
        two were at the same time, the file with the name of what was sent, the same
        Document, the same folder, and the file that was saved last come first. It never
        leaves two equal: another call has to name the same files."""
        file, earlier_file = self.file, self.earlier_file
        return (
            _time(self.earlier.event)[0],
            self.document in self.send.named,
            self.document == self.before,
            file.folder == earlier_file.folder,
            _when(earlier_file),
            self.earlier.event.seq,
            self.before,
            # Several copies of what was sent can be near the earlier file.
            _when(file),
        )


class _Person:
    """What one person may read about the files that were sent, for one call."""

    def __init__(
        self, texts: Texts, reader: Reader, principals: Iterable[Principal]
    ) -> None:
        if reader.cell_id != texts._store.cell_id:
            raise ValueError("the reader is that of another cell")
        self._texts = texts
        self._store = texts._store
        self._reader = reader
        self._principals = list(principals)
        self._since = time.time_ns() - _DAYS * 24 * 60 * 60 * 10**9
        self._visible: dict[str, bool] = {}
        """Whether the person may read each Document that was looked at."""
        self._edges: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
        """The Edges of each Version, by its id."""
        self._decisions: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
        """The Decisions about each record, by its id."""
        for one in _claims(self._store):
            if one["type"] == "decision":
                self._decisions[one["subject_id"]].append(one)
            else:
                for id in _ends(one):
                    self._edges[id].append(one)

    # What the person may read

    def _readable(self, files: Iterable[_File]) -> list[_File]:
        files = list(files)
        new = {one.document_id for one in files} - self._visible.keys()
        if new:
            visible = self._reader.visible(self._principals, new)
            self._visible.update({id: id in visible for id in new})
        return [one for one in files if self._visible[one.document_id]]

    def _all(self, column: _Column, values: Iterable[str]) -> list[_File]:
        """Return the Versions with one of some values, also those that the person may
        not read."""
        return list(map(self._texts._file, _versions(self._store, column, values)))

    def _with(self, column: _Column, values: Iterable[str]) -> list[_File]:
        """Return the Versions with one of some values that the person may read."""
        return self._readable(self._all(column, values))

    def contents(self, files: Iterable[_File]) -> list[_Content]:
        """Return the contents that some Versions have, which the person may read."""
        same = self._with("digest", (one.digest for one in files))
        # Those with the same text, and what has the same bytes as one of these. A
        # content that the cell does not keep has only its bytes.
        having = {one.text.number: one.text for one in same if one.text}
        equal = self._readable(
            file
            for text in having.values()
            for file in (*text.files.values(), *text.sent.values())
        )
        same += self._with("digest", (one.digest for one in equal))
        keys = {one.digest: one.text.digest.hex() for one in same if one.text}
        found: dict[str, _Content] = {}
        for one in same:
            key = keys.get(one.digest, one.digest)
            content = found.setdefault(key, _Content(key, one.digest in keys))
            content.versions[one.id] = one
            if not one.is_sent:
                content.files[one.id] = one
        self._follow_edges(found.values())
        return list(found.values())

    def _follow_edges(self, contents: Iterable[_Content]) -> None:
        """Add what people answered about the sent copies of some contents.

        An answer counts for the Document of the file that it names. If this person may
        not read that one, it counts for every Document that they may read and that has
        a version with the same bytes. Otherwise a file that is moved after the answer,
        such as into a folder for what was sent, would bring the question back: it is
        another Document, and nobody may read the old one. After a "no", nobody is asked
        about a copy with the same bytes either.

        The Edges of `Texts.update` do not count. Which file such an Edge names, and
        whether there is one, depends on all the files of the cell. As long as nothing
        is destroyed, the texts say the same without them.
        """
        copies = {
            id: content
            for content in contents
            for id, file in content.versions.items()
            if file.is_sent
        }
        bodies = {one["id"]: one for id in copies for one in self._edges.get(id, ())}
        ends = {id for one in bodies.values() for id in _ends(one)}
        named = {one.id: one for one in self._all("id", ends)}
        same: defaultdict[str, dict[str, _File]] = defaultdict(dict)
        for one in self._with("digest", (one.digest for one in named.values())):
            if not one.is_sent:
                same[one.digest][one.id] = one
        edges, withdrawn = self._read(bodies.values())
        for edge in edges:
            assert isinstance(edge, Edge)
            pair = edge.subject_id, edge.object_id
            for copy, other in (pair, pair[::-1]):
                if copy not in copies:
                    continue
                if edge.relation == "derived_from" and copy != edge.subject_id:
                    # The file was made from the copy.
                    continue
                content, file = copies[copy], named[other]
                files = same[file.digest]
                if other in files:
                    document = file.document_id
                    files = {
                        id: one
                        for id, one in files.items()
                        if one.document_id == document
                    }
                if edge.decided_by.kind == "person":
                    if edge.id not in withdrawn:
                        content.files.update(files)
                elif edge.relation == "derived_from" and edge.id in withdrawn:
                    content.refused.add(file.digest)
                    content.refused.update(one.document_id for one in files.values())

    def _read(
        self, bodies: Iterable[dict[str, Any]]
    ) -> tuple[list[Record], Collection[str]]:
        """Return some records, and the ids of those that are withdrawn."""
        records = [record_from_dict(one) for one in bodies]
        return records, _withdrawn(self._store, records)

    # What was sent

    def sent(self) -> list[_Sent]:
        """Return what was sent in the last 14 days, the last one first."""
        sent_at = self._texts._sent_at
        recent = [id for id, at in sent_at.items() if at >= self._since]
        found = self._sends(self.contents(self._with("id", recent)))
        # The last send can have been withdrawn.
        found = [one for one in found if _time(one.last)[0] >= self._since]
        return sorted(found, key=lambda one: _time(one.last), reverse=True)

    def _sends(self, contents: Iterable[_Content]) -> list[_Sent]:
        """Return those of some contents that were sent."""
        having = {id: content for content in contents for id in content.versions}
        found: dict[str, _Sent] = {}
        for event in sorted(_sends(self._store, having), key=_time):
            content = having[event.target_id]
            if content.key not in found:
                files = sorted(content.files.values(), key=_when)
                found[content.key] = _Sent(content, files, [])
            found[content.key].events.append(event)
        return list(found.values())

    # The questions

    def _unknown(
        self, sent: Iterable[_Sent]
    ) -> Iterator[tuple[_Sent, FileQuestion | None]]:
        """Yield each content whose file is not known, with the question about its
        candidate, also if someone said no to it."""
        unknown = {one.last.id: one for one in sent if not one.content.files}
        if not unknown:
            # Then nobody has to find out which files the person may read.
            return
        # The content was there at the first send. So it was not made from a file that
        # was saved after that.
        times = [(one.last, _time(one.events[0])[0]) for one in unknown.values()]
        for event, candidate in self._texts._candidates(
            self._reader, self._principals, times
        ):
            one = unknown[event.id]
            yield one, self._file_question(one, candidate) if candidate else None

    def _file_question(self, one: _Sent, candidate: Candidate) -> FileQuestion:
        file = self._store._version(candidate.version_id)
        copy = one.content.versions[one.last.target_id]
        both = copy, self._texts._of_document[file.document_id][file.id]
        kinds = {one.text.kind for one in both if one.text}
        units = {"values" if kind == "cells" else kind for kind in kinds}
        return FileQuestion(
            event=one.last,
            version=self._store._version(copy.id),
            _keys=one.keys("file", file.document_id),
            file=file,
            candidate=candidate,
            _unit=" or ".join(sorted(units, reverse=True)),
        )

    def about_files(self, sent: Iterable[_Sent]) -> Iterator[FileQuestion]:
        for one, question in self._unknown(sent):
            if question and not one.content.is_refused(question.file):
                yield question

    def about_reasons(
        self, sent: Sequence[_Sent], *, also_closed: bool = False
    ) -> Iterator[ReasonQuestion]:
        """Yield the questions about a reason that nobody has stated, and if
        also_closed, those that an answer about the series ended."""
        decided = self._decided(event.id for one in sent for event in one.events)
        asked = [
            one
            for one in sent
            if one.content.files
            if not decided.intersection(event.id for event in one.events)
        ]
        # What else was sent of the same Documents and their series: their Versions, and
        # the sent copies that an Edge connects with one of these, or with the same
        # bytes. `contents` looks at which of these Edges count.
        files = [file for one in asked for file in one.files]
        series = _Series(self, files)
        documents = {file.document_id for file in files} | series.documents
        versions = self._with("document_id", documents)
        linked = {
            id
            for one in self._all("digest", (one.digest for one in versions))
            for edge in self._edges.get(one.id, ())
            for id in _ends(edge)
        }
        others = [*versions, *self._with("id", linked)]
        sends: defaultdict[str, list[_Send]] = defaultdict(list)
        for other in self._sends(self.contents(others)):
            for event in other.events:
                send = other.send(event)
                for document in send.files:
                    sends[document].append(send)
        series.add(sends)
        for one in asked:
            if pair := self._pair(one, sends, series):
                yield self._reason_question(one, pair)
            elif also_closed and (
                pair := self._pair(one, sends, series, also_closed=True)
            ):
                yield self._reason_question(one, pair, is_closed=True)

    def _reason_question(
        self, one: _Sent, pair: _Pair, *, is_closed: bool = False
    ) -> ReasonQuestion:
        is_derived = pair.document != pair.before and (
            is_closed or self._is_newer(pair.file, pair.earlier_file)
        )
        return ReasonQuestion(
            event=pair.send.event,
            version=self._store._version(pair.send.event.target_id),
            _keys=one.keys("reason"),
            file=self._store._version(pair.file.id),
            earlier=pair.earlier.event,
            earlier_file=self._store._version(pair.earlier_file.id),
            is_closed=is_closed,
            _is_derived=is_derived,
        )

    def _is_newer(self, file: _File, other: _File) -> bool:
        """Whether a file has bytes of its own only since after another one was saved,
        and the names do not say the opposite.

        A run sees only the last state of a file. So an old version that was saved again
        before the first run looks like a new one, and only its name can tell.
        """
        own = [
            instant(one.occurred_at)
            for one in self._texts._of_document[file.document_id].values()
            if one.digest != other.digest
        ]
        if not own or min(own) <= instant(other.occurred_at):
            return False
        return not is_older(file.filename, other.filename)

    def _pair(
        self,
        one: _Sent,
        sends: Mapping[str, list[_Send]],
        series: _Series,
        *,
        also_closed: bool = False,
    ) -> _Pair | None:
        """Return the last send of a content that came after one of another version, and
        the last one of these. sends has those of each Document.

        If also_closed, one of a file in the same folder comes first. There can be two
        answers "different files" about one send, and that one ended the questions of
        the whole folder.
        """
        # Two sends with one name can be of the same Documents, and more was sent before
        # the later one.
        last = {one.name(event): event for event in one.events}
        for event in sorted(last.values(), key=_time, reverse=True):
            [sent_at, _] = _time(event)
            if sent_at < self._since:
                break
            send = one.send(event)
            pairs = [
                pair
                for document in send.files
                for other in sends[document]
                if _time(other.event)[0] < sent_at
                if send.is_of(document, other)
                if (pair := _Pair(send, other, document, document)).has_two_versions()
            ]
            for document in send.named & send.files.keys():
                pairs += series.before(one, send, document, also_closed=also_closed)
            if also_closed:
                own = [o for o in pairs if o.file.folder == o.earlier_file.folder]
                pairs = own or pairs
            if pairs:
                return max(pairs, key=_Pair.order)
        return None

    def _decided(self, event_ids: Iterable[str]) -> set[str]:
        """Return those of some Events that have a valid Decision with a reason that a
        person stated."""
        bodies = [one for id in event_ids for one in self._decisions.get(id, ())]
        decisions, withdrawn = self._read(bodies)
        return {
            one.subject_id
            for one in decisions
            if isinstance(one, Decision) and isinstance(one.reason, StatedReason)
            if one.id not in withdrawn
        }

    def report(self) -> Report:
        sent = self.sent()
        found = {one.last.id: question for one, question in self._unknown(sent)}
        reasons = {
            question.key: question
            for question in self.about_reasons(sent, also_closed=True)
        }
        candidates = self._texts._of_document
        visible = self._reader.visible(self._principals, candidates)
        return Report(
            sent=tuple(
                replace(
                    self._state(one, found.get(one.last.id)),
                    events=tuple(one.events),
                    reason=reasons.get(one.keys("reason")[0]),
                )
                for one in sent
                # The person can have lost the right to read a send during this call.
                if one.content.files or one.last.id in found
            ),
            documents=len(visible),
        )

    def _state(self, one: _Sent, question: FileQuestion | None) -> SentFile:
        sent = one.last, self._store._version(one.last.target_id)
        if one.content.files:
            best_first = one.send(one.last).files.values()
            files = tuple(self._store._version(file.id) for file in best_first)
            return SentFile(*sent, "known", files=files)
        if question:
            is_refused = one.content.is_refused(question.file)
            state = "answered" if is_refused else "open"
            return SentFile(*sent, state, question=question)
        copy = one.content.versions[one.last.target_id]
        if copy.text:
            why = None if copy.text.is_compared else "too large"
        else:
            why = copy.why or _why_no_text(self._store, copy.id)
        return SentFile(*sent, "not compared" if why else "no candidate", why)


type _Scope = tuple[str, frozenset[Any]]
"""What an answer closes: a series, and one folder, two folders, or two files by their
folders and names."""


class _Series:
    """The files whose names differ only in the version, for some files of a person.

    Two files of a series are near if they are in one folder, or if one of the folders
    is directly in the other. A file that was sent after a near one brings a question,
    if no answer closed it.

    The version that was sent says the name and the folder of a file here. An answer is
    about the names and the folders of its two versions, and about the version that was
    sent. It counts for whoever can read both files, or both sends in its evidence. The
    person who gave it first can read these also after a file is gone.
    """

    def __init__(self, person: _Person, files: Iterable[_File]) -> None:
        """files are those that are asked about."""
        of_series = person._texts._of_series
        series = {file.name.series for file in files if file.name}
        known = [one for key in series for one in of_series.get(key, {}).values()]
        self.documents = {file.document_id for file in person._readable(known)}
        """Those that have a version in one of these series."""
        self._closed: set[_Scope] = set()
        self._ended: defaultdict[str | None, set[_Scope]] = defaultdict(set)
        """The sends and the Versions that a "different files" was about, with the two
        files. As long as these are closed, the version brings no question about a file
        of another folder. Otherwise it can bring one for each folder below it, such as
        one for each customer. If the two were in one folder, it brings none at all."""
        self._read_answers(person, {one.id: one for one in known})
        self._sends: defaultdict[tuple[str, _Folder], list[tuple[int, str, _Send]]]
        self._sends = defaultdict(list)
        """What was sent of each series in a folder, with the time and the Document, the
        last send last."""
        self._below: defaultdict[tuple[str, _Folder], set[_Folder]] = defaultdict(set)
        """The folders directly in a folder from which a file of a series was sent."""

    def _read_answers(self, person: _Person, files: Mapping[str, _File]) -> None:
        """Find out what the answers about some files closed, in their order."""
        bodies = {
            edge["id"]: edge
            for id in files
            for edge in person._edges.get(id, ())
            if edge["relation"] == "derived_from" and files.keys() >= set(_ends(edge))
        }
        if not bodies:
            return
        edges, withdrawn = person._read(bodies.values())
        withdrawn_at = _withdrawn_at(person._store, withdrawn)
        answers: list[tuple[int, bool, Edge]] = []
        for edge in edges:
            assert isinstance(edge, Edge)
            by = edge.decided_by
            if by.kind == "person" and edge.id not in withdrawn:
                answers.append((edge.seq, True, edge))
            elif by.kind == "rule" and by.rule == _VERSION_NAME:
                if edge.id in withdrawn:
                    answers.append((withdrawn_at[edge.id], False, edge))
        ends = {files[id] for id in chain.from_iterable(map(_ends, bodies.values()))}
        readable = {one.id for one in person._readable(ends)}
        named = {id for *_, edge in answers for id in _named(edge)}
        sends = person._reader.visible(person._principals, named) if named else set()
        for _, is_yes, edge in sorted(answers, key=lambda one: one[0]):
            pair, named = {edge.subject_id, edge.object_id}, _named(edge)
            if pair <= readable or (len(set(named)) == 2 and set(named) <= sends):
                one, other = files[edge.subject_id], files[edge.object_id]
                self._take(is_yes, one, other, next(iter(named), None))

    def _take(self, is_yes: bool, one: _File, other: _File, send: str | None) -> None:
        """Open or close what an answer about two files is about. send is the id of the
        Event that the question was about, if the answer names it."""
        assert one.name and other.name
        key = one.name.series
        if key != other.name.series or one.document_id == other.document_id:
            # It answers no question about a series.
            return
        folders = {one.folder, other.folder}
        pair: _Scope = (key, _names(one, other))
        scopes = {(key, frozenset(folders)), pair}
        if is_yes:
            # The two belong together, so the files beside each of them can too. But it
            # says nothing of two others that someone called different files.
            self._closed -= scopes | {(key, frozenset([each])) for each in folders}
        else:
            self._closed |= scopes
            # The Version is for the sends of other people, and the send for a file that
            # is moved.
            self._ended[one.id].add(pair)
            self._ended[send].add(pair)

    def are_different(self, one: _File, other: _File) -> bool:
        """Whether the last answer about two files says that they are different ones."""
        if not one.name or not other.name or one.name.series != other.name.series:
            return False
        return (one.name.series, _names(one, other)) in self._closed

    def is_closed(self, one: _File, other: _File) -> bool:
        """Whether an answer about two files of a series, or about others in their
        folders, says that such files are different ones."""
        assert one.name
        scopes = _folders(one.name.series, one.folder, other.folder)
        return self.are_different(one, other) or not self._closed.isdisjoint(scopes)

    def add(self, sends: Mapping[str, list[_Send]]) -> None:
        """Add what was sent of each Document."""
        for document in self.documents:
            for send in sends.get(document, ()):
                file = send.files[document]
                if file.name and document in send.named:
                    key, folder = file.name.series, file.folder
                    one = (_time(send.event)[0], document, send)
                    self._sends[key, folder].append(one)
                    self._below[key, _parent(folder)].add(folder)
        for each in self._sends.values():
            each.sort(key=lambda one: one[0])

    def before(
        self, one: _Sent, send: _Send, document: str, *, also_closed: bool
    ) -> Iterator[_Pair]:
        """Yield a send of a content and a Document with the last earlier one of a file
        that has another name, for each folder. There are several for a folder if they
        were at the same time."""
        file = send.files[document]
        closed = set() if also_closed else self._closed
        if not file.name:
            return
        key, here = file.name.series, file.folder
        near = {here, _parent(here), *self._below.get((key, here), ())}
        # All sends of a content are one question, so an answer about one is for all.
        ended = {pair for id in one.ids() for pair in self._ended.get(id, ())}
        for [series, pair] in closed & ended:
            if series == key:
                near &= set() if len({folder for folder, _ in pair}) == 1 else {here}
        [sent_at, _] = _time(send.event)
        for there in near:
            if not closed.isdisjoint(_folders(key, here, there)):
                continue
            sends = self._sends.get((key, there), [])
            last = None
            end = bisect_left(sends, sent_at, key=lambda one: one[0])
            for at in range(end - 1, -1, -1):
                [time, before, earlier] = sends[at]
                if last is not None and time < last:
                    break
                other = earlier.files[before]
                # The names are the same if neither has a mark, or in a copy.
                if other.name and other.name.whole == file.name.whole:
                    continue
                if (key, _names(file, other)) in closed:
                    continue
                pair = _Pair(send, earlier, document, before)
                if pair.has_two_versions():
                    last = time
                    yield pair


def _folders(key: str, here: _Folder, there: _Folder) -> set[_Scope]:
    """Return what closes a series for all the files in two folders."""
    return {(key, frozenset(one)) for one in ((here,), (there,), (here, there))}


def _names(one: _File, other: _File) -> frozenset[Any]:
    """Return the folders and the names of two files."""
    return frozenset((file.folder, file.name) for file in (one, other))


def _named(edge: Edge) -> list[str]:
    """Return the ids of the records in the evidence of an Edge. The first one of an
    answer is the send that the question was about."""
    return [one.record_id for one in edge.evidence if one.record_id]


def _ends(edge: dict[str, Any]) -> tuple[str, str]:
    return edge["subject_id"], edge["object_id"]


def _time(event: Event) -> tuple[int, int]:
    """Return what Events are sorted by: when something was sent, and then the order in
    which the cell learned of it."""
    return _sent_at(event.occurred_at, event.recorded_at), event.seq


def _parent(folder: _Folder) -> _Folder:
    """Return the folder that has a folder. The top one is its own."""
    source, path = folder
    return source, path.rpartition("/")[0]


# What the questions ask the store


@_closing
def _claims(store: Store) -> list[dict[str, Any]]:
    """Return every Edge and every Decision of the cell. To read them takes 0.1 seconds
    in a cell with 400,000 records, of which 20,000 are Edges."""
    rows = store._connection.execute(
        "SELECT body FROM mekoria.record WHERE type IN ('edge', 'decision')"
    )
    return [json.loads(body) for [body] in rows.fetchall()]


@_closing
def _withdrawn(store: Store, records: Iterable[Record]) -> set[str]:
    """Return the ids of those of some records that are withdrawn (section 3.4)."""
    records = list(records)
    relabels = store._relabels(one.id for one in records)
    return {one.id for one in records if relabels.labels(one).withdrawn}


@_closing
def _withdrawn_at(store: Store, ids: Iterable[str]) -> dict[str, int]:
    """Return the `seq` of the last Event that withdrew each of some records. An Event
    that gave one another label does not count."""
    rows = store._connection.execute(
        """
        SELECT seq, body FROM mekoria.record
        WHERE type = 'event' AND target_id = ANY(%s) ORDER BY seq
        """,
        [list(map(UUID, ids))],
    )
    found = {}
    for seq, body in rows.fetchall():
        event = json.loads(body)
        if event.get("changes", {}).get("set", {}).get("withdrawn"):
            found[event["target_id"]] = seq
    return found


@_closing
def _sends(store: Store, version_ids: Iterable[str]) -> list[Event]:
    """Return the Events that say that one of some Versions was sent outside, without
    those that are withdrawn."""
    rows = store._connection.execute(
        """
        SELECT body FROM mekoria.record
        WHERE type = 'event' AND target_id = ANY(%s) ORDER BY seq
        """,
        [list(map(UUID, version_ids))],
    )
    bodies = [json.loads(body) for [body] in rows.fetchall()]
    events = [
        record_from_dict(one) for one in bodies if one["action"] == "sent_external"
    ]
    withdrawn = _withdrawn(store, events)
    return [one for one in events if isinstance(one, Event) and one.id not in withdrawn]


@_closing
def _why_no_text(
    store: Store, version_id: str
) -> Literal["not kept", "destroyed"] | None:
    """Return why the texts have none of a Version. None means that the cell has the
    content, and that it is no file of Office or has no text."""
    kept = store._kept_content().find(version_id)
    if kept is None:
        return "not kept"
    return "destroyed" if kept.is_destroyed else None
