"""The timeline of a file: which versions were saved, which were sent, and why.

    line = timeline(texts, reader, principals, version_id)
    for one in line.entries:
        ...

It is worked out from the records for each call, and nothing is stored. Everything comes
from what the person may read, but for one thing: a reason that someone shared is found
again after its file was moved. Decision 0014 has the reasons, and says what a person
can notice of what they cannot see.
"""

from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import chain
from typing import Literal
from uuid import UUID

from mekoria.models import Decision, Edge, Event, StatedReason, Version
from mekoria.values import instant
from mekoria_core.reader import NamedPerson, Principal, Reader, _named_person
from mekoria_core.reasons import SHARED_AS, SHARED_REASON
from mekoria_core.store import Store, _closing
from mekoria_core.texts import Texts, _File, _Folder, _sent_at, _stem, _when
from mekoria_core.triage import (
    FileQuestion,
    _Content,
    _ends,
    _parent,
    _Person,
    _Send,
    _Sent,
    _Series,
    _time,
    _why_no_text,
)

_SHOWN = 10
"""How many sent copies whose file is not known a timeline has, and how many of those to
which someone said no."""
_LOOKED = 30
"""How many it looks at to find them. The candidate of one can take 20 milliseconds."""

type _Known = Literal["path", "person", "name", "content"]
type _Order = tuple[int, int, int]


@dataclass(frozen=True, kw_only=True)
class TimelineEntry:
    """One thing that happened to a file."""

    kind: str
    """- `saved`: the file had a new content. There is no entry if it was saved again
      without a change.
    - `sent`: it was sent outside.
    - `maybe sent`: a copy with its name was sent, and nobody has said that it is this
      file. See `question`.
    - `reason`: why it was sent, for a person who cannot see the send.
    - Or the `action` of another Event, such as `approved`."""
    at: str
    """When, as the record says: the time of the file, of the message or of the
    Event."""
    file: Version | None
    """The version of the file. None if this is the timeline of a sent copy and nobody
    knows its file."""
    number: int | None
    """The number of the content that the file had. The first one is 1, and the same
    number is the same content. For `maybe sent`, it is that of the version which the
    copy was most likely made from. None if nobody can say which version it was, or if
    the entry is about the whole file."""
    known_by: _Known | None
    """Why this file is in the timeline:

    - `path`: it is the file that was asked for, or its sent copy was.
    - `person`: a person connected it with that file, or with another one that a person
      connected with it.
    - `name`: this is a guess. Its name differs from that of the file only in the
      version, or a person connected it with such a file.
    - `content`: it is not in the timeline. One of the files had the same content when
      it was sent, and this one has the name of what was sent. The number is that of
      this content.

    None if the file is not known."""
    also_at: tuple[Version, ...] = ()
    """For `saved`, the other files that have or had this content: one version of each
    Document that is not in the timeline."""
    event: Event | None = None
    """The Event that says so. Its `recipients` are the ids of Persons."""
    copy: Version | None = None
    """What was sent."""
    is_same: bool | None = None
    """Whether the copy has the same bytes or the same text as `file`. None if the two
    cannot be compared, as for a PDF, or if there is no copy."""
    reasons: tuple[Decision, ...] = ()
    """The reasons that people stated for it."""
    is_moved: bool = False
    """Whether the reason is about a file at another path, from before a move. `Reader`
    may not give it to this person."""
    question: FileQuestion | None = field(default=None, compare=False)
    """The question whether the copy is this file, also long after the send. Its `file`
    is the version that a `yes` names. Show the person when that one was saved."""
    is_denied: bool = False
    """Whether someone answered the question with `no`. If it was a mistake, answer it
    with `yes`."""


@dataclass(frozen=True)
class Timeline:
    """What a person may know of the history of a file."""

    entries: tuple[TimelineEntry, ...]
    """The first thing that happened comes first. If the date of a message is later than
    the moment when the cell learned of it, that moment counts for the order."""
    others: tuple[Version, ...]
    """The files with a similar name that are left out, the last version of each. A
    person said that such files are different ones, or connected them with a different
    one. Or they are in several folders directly below, or only their folder differs."""
    has_more: bool
    """Whether there are sent copies with the name of the file that this did not look
    at. They can be of any file with this name."""
    people: dict[str, NamedPerson]
    """The Persons whom the Events and the reasons name, by their ids."""


def timeline(
    texts: Texts, reader: Reader, principals: Iterable[Principal], version_id: str
) -> Timeline:
    """Return the timeline of a file, or of what was sent.

    version_id is the id of any version of it. principals are those of the person, as
    for `Reader`. The timeline has all versions at the path of the file, the files that
    a person connected with it, and those whose names differ only in the version, if
    they are in the same folder or in one directly above or below, as for `questions`.

    It never says that a file was not sent. A copy can be in a mailbox that the person
    cannot read, or have another name and another text.

    Call `Texts.update` after each run. Raises ValueError if the person may see no
    Version with this id, whether the cell has it or not, or if reader is that of
    another cell.
    """
    person = _Person(texts, reader, principals)
    found = person._with("id", [version_id])
    if not found:
        raise ValueError(f"the person may see no Version {version_id}")
    [first] = found
    if not first.is_sent:
        return _Line(person, {first.document_id}).timeline()
    [content] = person.contents(found)
    sent = person._sends([content])
    begin = set(_said(content))
    for one in sent:
        for event in one.events:
            begin |= _fitting(one.send(event))
    # Without a valid send, any file with the content can be the one.
    begin = begin or {file.document_id for file in content.files.values()}
    line = _Line(person, begin)
    if not begin:
        line.add_unknown(sent)
    return line.timeline()


def _said(content: _Content) -> Iterator[str]:
    """Yield the Documents of which a person said that a content was made from them."""
    for id, file in content.files.items():
        if id not in content.versions:
            yield file.document_id


def _fitting(send: _Send) -> set[str]:
    """Return the Documents that a send can be of by itself: those that had the content
    before it, and of these the ones with the name of what was sent. A file that got the
    content only later, such as a copy for the next customer, was not sent. If none had
    it before, the file was moved and has a new time, or the cell got it late."""
    [sent_at, _] = _time(send.event)
    had = {id for id, one in send.files.items() if instant(one.occurred_at) <= sent_at}
    return had & send.named or had or send.named


class _Line:
    """A timeline while it is worked out."""

    def __init__(self, person: _Person, begin: set[str]) -> None:
        """begin has the Documents that it is about."""
        self._person = person
        self._store: Store = person._store
        [by_name, self._others] = _near(person, person._with("document_id", begin))
        links = _links(person, begin | by_name)
        by_person = _connected(links, begin)
        guessed, different = _guessed(person, links, by_name - by_person, by_person)
        self._others |= different
        known_by: dict[str, _Known] = dict.fromkeys(guessed, "name")
        known_by.update(dict.fromkeys(by_person, "person"))
        known_by.update(dict.fromkeys(begin, "path"))
        self._known_by = known_by
        """The Documents in the timeline, and how each one is known."""
        files = sorted(person._with("document_id", known_by), key=_when)
        self._files = {file.id: file for file in files}
        """Their versions, the one that was saved last at the end."""
        self._of_document: defaultdict[str, list[_File]] = defaultdict(list)
        for file in files:
            self._of_document[file.document_id].append(file)
        # And the sent copies of which a person said that they are of one of these, or
        # of a file with the same bytes. `contents` looks at which answers count.
        same = person._all("digest", (file.digest for file in files))
        linked = {
            id
            for one in same
            for edge in person._edges.get(one.id, ())
            for id in _ends(edge)
        }
        copies = [one for one in person._with("id", linked) if one.is_sent]
        self._contents = [
            one
            for one in person.contents([*files, *copies])
            if any(file.document_id in known_by for file in one.files.values())
        ]
        self._content_of = {id: one for one in self._contents for id in one.versions}
        """The content of each Version."""
        self._numbers: dict[str, int] = {}
        """The number of each content that one of the files had, by its key."""
        for file in files:
            key = self._content_of[file.id].key
            self._numbers.setdefault(key, len(self._numbers) + 1)
        self._entries: list[tuple[_Order, TimelineEntry]] = []
        self._events: dict[str, tuple[_Order, TimelineEntry]] = {}
        """The entries of the Events, by the id of the Event."""
        self._has_more = False
        self._destroyed: dict[str, bool] = {}

    def timeline(self) -> Timeline:
        self._add_saved()
        self._add_sent()
        self._add_maybe_sent()
        self._add_reasons()
        found = sorted([*self._entries, *self._events.values()], key=lambda one: one[0])
        entries = tuple(one for _, one in found)
        files = self._person._with("document_id", self._others - self._known_by.keys())
        last = {file.document_id: file for file in sorted(files, key=_when)}
        others = sorted(last.values(), key=_when)
        return Timeline(
            entries=entries,
            others=tuple(self._store._version(one.id) for one in others),
            has_more=self._has_more,
            people=self._people(entries),
        )

    def _people(self, entries: Iterable[TimelineEntry]) -> dict[str, NamedPerson]:
        entries = list(entries)
        named = [one.event.id for one in entries if one.event]
        named += [reason.id for one in entries for reason in one.reasons]
        person = self._person
        people = person._reader.people(person._principals, named) if named else {}
        # The reader gives no name for a reason whose file was moved.
        moved = {
            reason.reason.stated_by
            for one in entries
            if one.is_moved
            for reason in one.reasons
            if isinstance(reason.reason, StatedReason)
        }
        missing = moved - people.keys()
        return people | _named(self._store, missing) if missing else people

    # What was saved

    def _add_saved(self) -> None:
        for document, files in self._of_document.items():
            last = None
            for file in files:
                content = self._content_of[file.id]
                if content is not last:
                    others = {
                        one.document_id: one.id
                        for one in sorted(content.versions.values(), key=_when)
                        if not one.is_sent and one.document_id not in self._known_by
                    }
                    entry = TimelineEntry(
                        kind="saved",
                        at=file.occurred_at,
                        file=self._store._version(file.id),
                        number=self._numbers[content.key],
                        known_by=self._known_by[document],
                        also_at=tuple(map(self._store._version, others.values())),
                    )
                    order = (instant(file.occurred_at), 0, file.seq)
                    self._entries.append((order, entry))
                last = content

    # What was sent

    def add_unknown(self, sent: Iterable[_Sent]) -> None:
        """Add the sends of a copy whose file is not known."""
        for one, question in self._person._unknown(sent):
            for event in one.events:
                self._add_send("sent", one.content, event, None, None, question)

    def _add_sent(self) -> None:
        for one in self._person._sends(self._contents):
            said = set(_said(one.content))
            for event in one.events:
                send = one.send(event)
                fitting = _fitting(send)
                # The best one comes first. A file that a person named counts also if
                # another one has the name of the copy.
                files = [
                    file
                    for id, file in send.files.items()
                    if id in self._known_by and (id in fitting or id in said)
                ]
                if files:
                    how = self._known_by[files[0].document_id]
                    self._add_send("sent", one.content, event, files[0], how)
                elif any(
                    id in self._known_by and _was_there(file, event)
                    for id, file in send.files.items()
                ):
                    file = next(f for id, f in send.files.items() if id in fitting)
                    self._add_send("sent", one.content, event, file, "content")

    def _add_maybe_sent(self) -> None:
        """Add the sent copies with the name of one of the files that were most likely
        made from it."""
        if not self._files:
            return
        person, texts = self._person, self._person._texts
        names = {_stem(file.filename) for file in self._files.values()}
        copies = [
            id
            for id in texts._sent_at
            if id not in self._content_of
            and (copy := texts._files.get(id))
            and _stem(copy.filename) in names
        ]
        folders = {file.folder for file in self._files.values()}
        unknown = [
            one
            for one in person._sends(person.contents(person._with("id", copies)))
            if self._events.keys().isdisjoint(event.id for event in one.events)
            # A person named another file.
            and not any(_said(one.content))
            # A PDF that was saved beside the workbook is known, but only as itself.
            and all(
                any(_is_near(file.folder, here) for here in folders)
                for file in one.files
            )
        ]
        unknown.sort(key=lambda one: _time(one.last), reverse=True)
        said_no = {*self._known_by, *(file.digest for file in self._files.values())}
        still_open = [one for one in unknown if one.content.refused.isdisjoint(said_no)]
        denied = [one for one in unknown if not one.content.refused.isdisjoint(said_no)]
        # An answer has to make place for the next copy.
        looked = self._look_at(still_open[:_LOOKED]) + self._look_at(denied[:_SHOWN])
        self._has_more = looked < len(unknown)

    def _look_at(self, sent: Sequence[_Sent]) -> int:
        """Add those of some copies whose candidate is one of the files, until there are
        enough. Return how many copies this looked at."""
        if not sent:
            return 0
        person = self._person
        of_event = {one.last.id: one for one in sent}
        # The time of the first send counts, as for the questions.
        times = [(one.last, _time(one.events[0])[0]) for one in sent]
        looked = shown = 0
        for event, candidate in person._texts._candidates(
            person._reader, person._principals, times
        ):
            looked += 1
            file = self._files.get(candidate.version_id) if candidate else None
            if candidate is None or file is None:
                continue
            one = of_event[event.id]
            question = person._file_question(one, candidate)
            how = self._known_by[file.document_id]
            for each in one.events:
                self._add_send("maybe sent", one.content, each, file, how, question)
            shown += 1
            if shown == _SHOWN:
                break
        return looked

    def _add_send(
        self,
        kind: str,
        content: _Content,
        event: Event,
        file: _File | None,
        known_by: _Known | None,
        question: FileQuestion | None = None,
    ) -> None:
        copy = content.versions[event.target_id]
        is_same = number = None
        if file and file.id in content.versions:
            is_same = True
        elif file and copy.text and file.text:
            is_same = False
        if is_same or known_by == "content":
            number = self._numbers.get(content.key)
        elif file and _was_there(file, event):
            if question is None or self._has_number(content, event, file):
                number = self._numbers[self._content_of[file.id].key]
        entry = TimelineEntry(
            kind=kind,
            at=event.occurred_at,
            file=self._store._version(file.id) if file else None,
            number=number,
            known_by=known_by,
            event=event,
            copy=self._store._version(copy.id),
            is_same=is_same,
            question=question,
            is_denied=bool(question and content.is_refused(question.file)),
        )
        [sent_at, seq] = _time(event)
        self._events[event.id] = (sent_at, 1, seq), entry

    def _has_number(self, content: _Content, event: Event, file: _File) -> bool:
        """Whether to say which version of its candidate a copy was most likely made
        from. Not if another version is as likely for all that the cell can know."""
        before = [
            one for one in self._of_document[file.document_id] if _was_there(one, event)
        ]
        # What was destroyed can be the one that was sent, and nobody can compare it.
        if any(map(self._is_destroyed, [event.target_id, *(one.id for one in before)])):
            return False
        # A PDF from before the last change can be of either version.
        pdfs = [one for one in content.files.values() if _was_there(one, event)]
        made = min((instant(one.occurred_at) for one in pdfs), default=None)
        return made is None or all(instant(one.occurred_at) <= made for one in before)

    def _is_destroyed(self, version_id: str) -> bool:
        if version_id not in self._destroyed:
            why = _why_no_text(self._store, version_id)
            self._destroyed[version_id] = why == "destroyed"
        return self._destroyed[version_id]

    # Why, and what else happened

    def _add_reasons(self) -> None:
        person = self._person
        ids = [*self._events, *self._files, *self._of_document]
        about = person._reader.about(person._principals, ids)
        others = {
            one.id: (one, file)
            for one in about
            if isinstance(one, Event) and one.action not in _NOT_SHOWN
            if (file := self._file_of(one.target_id))
        }
        for event, file in others.values():
            entry = TimelineEntry(
                kind=event.action,
                at=event.occurred_at,
                file=self._store._version(file.id),
                number=self._number_of(event.target_id),
                known_by=self._known_by[file.document_id],
                event=event,
            )
            [at, seq] = _time(event)
            self._events[event.id] = (at, 2, seq), entry
        if others:
            about += person._reader.about(person._principals, others)
        stated = {
            one.id: one
            for one in about
            if isinstance(one, Decision) and isinstance(one.reason, StatedReason)
        }
        of_event: defaultdict[str, list[Decision]] = defaultdict(list)
        done = set()
        for one in stated.values():
            if one.subject_id in self._events:
                of_event[one.subject_id].append(one)
                # Another program can give the label any value.
                if isinstance(id := one.labels.custom.get(SHARED_AS), str):
                    done.add(id)
        for id, reasons in of_event.items():
            [order, entry] = self._events[id]
            self._events[id] = order, replace(entry, reasons=tuple(reasons))
        for one in stated.values():
            if one.id not in done and (file := self._file_of(one.subject_id)):
                done.add(one.id)
                self._add_reason(one, file, self._number_of(one.subject_id))
        for one, file in self._moved(done):
            self._add_reason(one, file, self._number_of(file.id), is_moved=True)

    def _add_reason(
        self, one: Decision, file: _File, number: int | None, *, is_moved: bool = False
    ) -> None:
        entry = TimelineEntry(
            kind="reason",
            at=one.occurred_at,
            file=self._store._version(file.id),
            number=number,
            known_by=self._known_by[file.document_id],
            reasons=(one,),
            is_moved=is_moved,
        )
        order = (_sent_at(one.occurred_at, one.recorded_at), 3, one.seq)
        self._entries.append((order, entry))

    def _file_of(self, id: str) -> _File | None:
        """Return the file with the id of a Version, or for the id of a Document, its
        last version."""
        if file := self._files.get(id):
            return file
        versions = self._of_document.get(id)
        return versions[-1] if versions else None

    def _number_of(self, id: str) -> int | None:
        """Return the number of a Version, and None for the id of a Document."""
        if id not in self._files:
            return None
        return self._numbers[self._content_of[id].key]

    def _moved(self, done: Collection[str]) -> Iterator[tuple[Decision, _File]]:
        """Yield the shared reasons about files that were moved to where one of these
        is. done has the ids of those that are in the timeline already.

        Nobody can read the old file any more, and its last content is the one that the
        reason is about. Or this person can read it, and it has another content now. If
        the file changed and then nobody can read it, the file below can be a copy from
        before the change: see decision 0014. This works with the role of the app,
        because `Reader` gives such a reason to nobody.
        """
        person = self._person
        digests = {file.digest for file in self._files.values()}
        old = [
            one
            for one in person._all("digest", digests)
            if person._decisions.get(one.id) and one.document_id not in self._known_by
        ]
        if not old:
            return
        # The lists come before the copies. Otherwise a run in between could add a
        # second copy and close the old file, and the first one would look like the only
        # one.
        closed = _without_a_list(self._store, {one.document_id for one in old})
        readable = {one.id for one in person._readable(old)}
        copies = person._all("digest", digests)
        for one in old:
            is_closed = one.document_id in closed
            if not is_closed and one.id not in readable:
                continue
            [*_, last] = person._all("document_id", [one.document_id])
            if is_closed != (last.digest == one.digest):
                continue
            decisions, withdrawn = person._read(person._decisions[one.id])
            for reason in decisions:
                assert isinstance(reason, Decision)
                if (
                    SHARED_REASON in reason.labels.custom
                    and isinstance(reason.reason, StatedReason)
                    and reason.id not in withdrawn
                    and reason.id not in done
                    and (place := _new_place(one, reason, copies))
                    and (file := self._files.get(place.id))
                ):
                    yield reason, file


_NOT_SHOWN = {"relabeled", "embedded", "sent_external"}
"""The actions that are no entry of their own."""


def _new_place(old: _File, reason: Decision, copies: Iterable[_File]) -> _File | None:
    """Return where a file is that was moved after someone shared a reason about it, or
    None if this is not sure. copies are all files with these bytes, also hidden ones,
    in the order of `seq`.

    It is the only file with the same name in a folder directly below the old one, such
    as `旧/`, and the cell got these bytes for it only after the reason. Its first
    version with them counts, because a new time makes another one.

    If a run found these bytes after the reason in a file with another name in the old
    folder, that one can be the moved file. It does not matter which of the two the cell
    got first: one run finds several changes, and someone can copy a file after they
    renamed it.
    """
    same = [
        one
        for one in copies
        if one.digest == old.digest and one.document_id != old.document_id
    ]
    first: dict[str, _File] = {}
    below: dict[str, _File] = {}
    for one in same:
        first.setdefault(one.document_id, one)
        if one.filename == old.filename and _is_below(one.folder, old.folder):
            below.setdefault(one.document_id, one)
    if len(below) != 1:
        return None
    [place] = below.values()
    if first[place.document_id].seq < reason.seq:
        return None
    if any(one.folder == old.folder and one.seq > reason.seq for one in same):
        return None
    return place


def _was_there(file: _File, event: Event) -> bool:
    """Whether a version was saved before a send."""
    return instant(file.occurred_at) <= _time(event)[0]


def _is_below(folder: _Folder, other: _Folder) -> bool:
    """Whether a folder is directly in another one. The top one is its own parent."""
    return folder != other and _parent(folder) == other


def _is_near(here: _Folder, there: _Folder) -> bool:
    return here == there or _is_below(here, there) or _is_below(there, here)


def _near(person: _Person, files: Sequence[_File]) -> tuple[set[str], set[str]]:
    """Return the Documents of the same series near some files, and those that are left
    out."""
    series = _Series(person, files)
    found: set[str] = set()
    out: set[str] = set()
    below: defaultdict[_Folder, set[str]] = defaultdict(set)
    others = _distinct(person._with("document_id", series.documents))
    for file in _distinct(files):
        for other in others:
            if (
                other.document_id == file.document_id
                or not file.name
                or not other.name
                or other.name.series != file.name.series
                or not _is_near(file.folder, other.folder)
            ):
                continue
            is_copy = other.name.whole == file.name.whole
            if is_copy or series.is_closed(file, other):
                out.add(other.document_id)
            elif _is_below(other.folder, file.folder):
                # Each customer can have a folder there.
                below[other.folder].add(other.document_id)
            else:
                found.add(other.document_id)
    for documents in below.values():
        (found if len(below) == 1 else out).update(documents)
    return found, out - found


def _distinct(files: Iterable[_File]) -> list[_File]:
    """Return one version for each name and each folder that a Document had. A file can
    have hundreds of versions, and an answer is about its name."""
    found = {(one.document_id, one.folder, one.name): one for one in files}
    return list(found.values())


type _Links = Mapping[str, set[str]]
"""With which other Documents a person connected each one."""


def _links(person: _Person, documents: Iterable[str]) -> _Links:
    """Return the links of some Documents, and those of each one that they lead to. Only
    the Edges count that this person may see: another one would tell them of the sends
    in its evidence."""
    links: defaultdict[str, set[str]] = defaultdict(set)
    found = set(documents)
    new = set(found)
    while new:
        files = person._with("document_id", new)
        wanted = [
            edge["id"]
            for file in files
            for edge in person._edges.get(file.id, ())
            if edge["relation"] == "derived_from"
            and edge["decided_by"]["kind"] == "person"
        ]
        if not wanted:
            break
        edges = [
            one
            for one in person._reader.get(person._principals, wanted).values()
            if isinstance(one, Edge)
        ]
        ends = {id for one in edges for id in (one.subject_id, one.object_id)}
        named = {file.id: file for file in person._with("id", ends)}
        series = _Series(person, files)
        new = set()
        for edge in edges:
            [one, other] = named.get(edge.subject_id), named.get(edge.object_id)
            if one and other and not one.is_sent and not other.is_sent:
                # An answer "different files" can be a later one.
                if not series.are_different(one, other):
                    links[one.document_id].add(other.document_id)
                    links[other.document_id].add(one.document_id)
                    new |= {one.document_id, other.document_id}
        new -= found
        found |= new
    return links


def _connected(links: _Links, documents: Iterable[str]) -> set[str]:
    """Return some Documents, and all that their links lead to."""
    found = set(documents)
    new = list(found)
    while new:
        next_ones = links.get(new.pop(), set()) - found
        found |= next_ones
        new += next_ones
    return found


def _guessed(
    person: _Person, links: _Links, by_name: Collection[str], sure: Collection[str]
) -> tuple[set[str], set[str]]:
    """Return the Documents that belong to others only by their names, with those that
    their links lead to, and those that are left out.

    sure are the Documents that belong together without a guess. If a person said that
    a file is a different one from one of these, it is left out, and so are the files
    that a person connected with it.
    """
    found: set[str] = set()
    out: set[str] = set()
    known = person._with("document_id", {*sure, *by_name, *links}) if by_name else []
    series = _Series(person, known)
    of_document: defaultdict[str, list[_File]] = defaultdict(list)
    for file in _distinct(known):
        of_document[file.document_id].append(file)
    for one in by_name:
        if one in found or one in out:
            continue
        group = _connected(links, {one})
        is_different = any(
            series.are_different(file, other)
            for file in chain.from_iterable(of_document[id] for id in group)
            for other in chain.from_iterable(of_document[id] for id in sure)
        )
        if is_different:
            out |= group & set(by_name)
        else:
            found |= group
    return found, out


# What the timeline asks the store


@_closing
def _without_a_list(store: Store, document_ids: Iterable[str]) -> set[str]:
    """Return those of some Documents that nobody can read any more. The file is gone
    from its path, or its folder is not read any more: the cell cannot tell which."""
    wanted = set(document_ids)
    rows = store._connection.execute(
        """
        SELECT DISTINCT document_id FROM mekoria.access_entry
        WHERE document_id = ANY(%s)
        """,
        [list(map(UUID, wanted))],
    )
    return wanted - {str(id) for [id] in rows.fetchall()}


@_closing
def _named(store: Store, person_ids: Iterable[str]) -> dict[str, NamedPerson]:
    """Return what a reader sees of some Persons."""
    rows = store._connection.execute(
        "SELECT id, shown FROM mekoria.record WHERE type = 'person' AND id = ANY(%s)",
        [list(map(UUID, person_ids))],
    )
    return {str(id): _named_person(shown) for id, shown in rows.fetchall()}
