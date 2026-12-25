"""Questions to a person about the files that they sent, and the records of the answers.

    for one in questions(texts, reader, principals):
        ...                                     # show it, and get the answer
        store.append(one.yes(person_id))

There are two questions, because two things are in no file: which file of the cell a
sent copy was made from, if no file has the same text, and why another version was sent
than before. `questions` stores nothing. It works the questions out from the records
each time, and an answer is a record.

Everything here is worked out from what the person may read. So neither a question nor a
missing one tells them of another file.

Sections named here are those of the spec, in `spec/spec.md`.
"""

import json
import time
from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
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
from mekoria_core.reader import Principal, Reader
from mekoria_core.store import Store, _closing
from mekoria_core.texts import (
    Candidate,
    Texts,
    _Column,
    _File,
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
    _ids: tuple[str, str] = field(
        init=False, repr=False, default_factory=lambda: (ids.uuid7(), ids.uuid7())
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
        claim: dict[str, Any] = {"relation": "derived_from"}
        if not self.candidate.was_saved_before:
            claim["relation"] = "near_duplicate_of"
            claim["similarity"] = self.candidate.similarity
        claim["decided_by"] = {"kind": "person", "person_id": person_id}
        return [self._edge(self._ids[0], claim)]

    def no(self, person_id: str) -> list[Draft]:
        """Return what says that the sent copy was not made from the file: the Edge
        `derived_from` of the rule that found it, and the Event with which the person
        withdraws it. Write both in one call of `Store.append`.

        Then nobody who can read this sent copy is asked again about it and the Document
        of the file, or a file with the same bytes. Do not take the label off again. The
        Edge would say that the copy was made from the file, and nobody decided that. If
        the person was wrong, answer the question in `SentFile.question` with `yes`.

        person_id is the id of a Person of the cell. Raises ValueError if this question
        has another answer.
        """
        self._take("no", person_id)
        rule = self.candidate.rule
        ends = "derived_from", self.version.id, self.file.id
        id = ids.edge_id(self.event.cell_id, *ends, rule)
        decided_by = {"kind": "rule", "rule": rule, "rule_version": "1"}
        withdrawal = {
            "action": "relabeled",
            "actor_id": person_id,
            "target_id": id,
            "changes": {"set": {"withdrawn": True}},
        }
        return [
            self._edge(id, {"relation": "derived_from", "decided_by": decided_by}),
            Draft(Event, self._ids[1], withdrawal),
        ]

    def _edge(self, id: str, claim: dict[str, Any]) -> Draft:
        ends = self.version, self.file
        fields = {
            "subject_id": self.version.id,
            "object_id": self.file.id,
            "evidence": [
                {"record_id": self.event.id},
                {"description": self._evidence()},
            ],
            # As section 3 says for an Edge.
            "occurred_at": max((one.occurred_at for one in ends), key=instant),
        }
        return Draft(Edge, id, fields | claim)

    def _evidence(self) -> str:
        one = self.candidate
        if one.common is None:
            return "Both files have the same name without the ending."
        share = f"{one.common} of their {one.different} different {self._unit}"
        return f"Both files have {share}."


@dataclass(frozen=True, eq=False, kw_only=True)
class ReasonQuestion(_Question):
    """You sent this version after another one of the same file. Why?"""

    kind: ClassVar[Literal["reason"]] = "reason"
    file: Version
    """The version of the file that was sent."""
    earlier: Event
    """The last Event before that sent another version of the file."""
    earlier_file: Version
    """That version of the file."""

    def because(self, reason: str, person_id: str) -> list[Draft]:
        """Return the Decision with the reason that the person stated.

        reason is in the words of the person, and stays in the cell also if the file is
        destroyed. person_id is the id of a Person of the cell. Raises ValueError if the
        reason is empty, or if this question has another answer.
        """
        if not reason.strip():
            raise ValueError("the reason is empty")
        self._take(reason, person_id)
        fields = {
            "subject_id": self.event.id,
            # It is always the same: a filename in it could name a file that a filtered
            # export leaves out.
            "statement": "This version was sent after another one.",
            "reason": {"kind": "stated", "text": reason, "stated_by": person_id},
            "occurred_at": self.event.occurred_at,
        }
        return [Draft(Decision, self._ids[0], fields)]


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
    question: FileQuestion | None = field(default=None, compare=False)
    """The question about the candidate, if the state is `open` or `answered`. A person
    who said no by mistake can answer it with `yes`, as long as it is about the same
    file. Two of these objects are equal also if their questions are about different
    files."""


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
      versions were sent under one name.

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
    or if there is none, the first one."""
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

    def name(self, event: Event) -> str:
        return _stem(self.content.versions[event.target_id].filename)

    def send(self, event: Event) -> _Send:
        name = self.name(event)
        [sent_at, _] = _time(event)
        files: dict[str, _File] = {}
        for one in self.files:
            if one.document_id not in files or instant(one.occurred_at) <= sent_at:
                files[one.document_id] = one
        named = {one.document_id for one in self.files if _stem(one.filename) == name}
        return _Send(event, self.content, name, files, named or set(files))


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

    def about_reasons(self, sent: Sequence[_Sent]) -> Iterator[ReasonQuestion]:
        decided = self._decided(event.id for one in sent for event in one.events)
        asked = [
            one
            for one in sent
            if one.content.files
            if not decided.intersection(event.id for event in one.events)
        ]
        # What else was sent of the same Documents: their Versions, and the sent copies
        # that an Edge connects with one of these, or with the same bytes. `contents`
        # looks at which of these Edges count.
        documents = {file.document_id for one in asked for file in one.files}
        versions = self._with("document_id", documents)
        linked = {
            id
            for one in self._all("digest", (one.digest for one in versions))
            for edge in self._edges.get(one.id, ())
            for id in _ends(edge)
        }
        files = [*versions, *self._with("id", linked)]
        sends: defaultdict[str, list[_Send]] = defaultdict(list)
        for other in self._sends(self.contents(files)):
            for event in other.events:
                send = other.send(event)
                for document in send.files:
                    sends[document].append(send)
        for one in asked:
            if not (found := self._earlier(one, sends)):
                continue
            send, earlier, document = found
            yield ReasonQuestion(
                event=send.event,
                version=self._store._version(send.event.target_id),
                _keys=one.keys("reason"),
                file=self._store._version(send.files[document].id),
                earlier=earlier.event,
                earlier_file=self._store._version(earlier.files[document].id),
            )

    def _earlier(
        self, one: _Sent, sends: Mapping[str, list[_Send]]
    ) -> tuple[_Send, _Send, str] | None:
        """Return the last send of a content that came after one of another version of
        the same Document, the last one of these, and the Document."""
        # Two sends with one name can be of the same Documents, and more was sent before
        # the later one.
        last = {one.name(event): event for event in one.events}
        for event in sorted(last.values(), key=_time, reverse=True):
            [sent_at, _] = _time(event)
            if sent_at < self._since:
                break
            send = one.send(event)
            earlier = [
                # Of several Documents, the one with the name is shown.
                (_time(other.event), document in send.named, other, document)
                for document in send.files
                for other in sends[document]
                if _time(other.event)[0] < sent_at
                if send.is_of(document, other)
                if _is_another(send, other, document)
            ]
            if earlier:
                [*_, other, document] = max(earlier, key=lambda each: each[:2])
                return send, other, document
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
        candidates = self._texts._of_document
        visible = self._reader.visible(self._principals, candidates)
        return Report(
            sent=tuple(
                self._state(one, found.get(one.last.id))
                for one in sent
                # The person can have lost the right to read a send during this call.
                if one.content.files or one.last.id in found
            ),
            documents=len(visible),
        )

    def _state(self, one: _Sent, question: FileQuestion | None) -> SentFile:
        sent = one.last, self._store._version(one.last.target_id)
        if one.content.files:
            return SentFile(*sent, "known")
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


def _ends(edge: dict[str, Any]) -> tuple[str, str]:
    return edge["subject_id"], edge["object_id"]


def _time(event: Event) -> tuple[int, int]:
    """Return what Events are sorted by: when something was sent, and then the order in
    which the cell learned of it."""
    return _sent_at(event.occurred_at, event.recorded_at), event.seq


def _is_another(one: _Send, earlier: _Send, document: str) -> bool:
    """Whether two sends of a Document sent different versions of it.

    If both contents have a text, the two texts differ. A PDF has none, so two PDFs, or
    a workbook and its PDF, can be of one version of the file.
    """
    if one.content.key == earlier.content.key:
        return False
    if one.content.has_text and earlier.content.has_text:
        return True
    file, earlier_file = one.files[document], earlier.files[document]
    if file.text and earlier_file.text:
        return file.text is not earlier_file.text
    return file.digest != earlier_file.digest


# What the questions ask the store


@_closing
def _claims(store: Store) -> list[dict[str, Any]]:
    """Return every Edge and every Decision of the cell. No column has what these are
    about. To read them takes 0.1 seconds in a cell with 400,000 records, of which
    20,000 are Edges."""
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
