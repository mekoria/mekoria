"""Which file of a cell a sent copy was made from, by the text of the files.

    texts = Texts(store)
    texts.update()     # after each run

A sent copy is a Version in a mailbox, and a file is a Version in any other Source.
`update` writes an Edge between the two if they have the same text. For every other sent
copy, `candidates` finds the file that is most likely the right one. It writes nothing:
no score tells a next version of a quote from the invoice of the next month, so a person
has to say whether it is the file.

Sections named here are those of the spec, in `spec/spec.md`.
"""

import json
import math
import unicodedata
from array import array
from bisect import bisect_left
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from hashlib import blake2b
from itertools import batched
from sys import getsizeof
from typing import Any, Literal
from uuid import UUID

from mekoria import ids
from mekoria.models import Edge, Event, Record
from mekoria.sdk import Draft
from mekoria.tree import from_text
from mekoria.values import instant
from mekoria_core import sealing
from mekoria_core.names import Name, NameRule, is_office, read_name, version_number
from mekoria_core.office import (
    START,
    Damaged,
    OfficeText,
    TooLarge,
    Unreadable,
    Unsupported,
    read_office,
)
from mekoria_core.reader import Principal, Reader
from mekoria_core.store import _BATCH, _PAGE, Store, _closing

_MAILBOX = "imap"
"""The `kind` of a Source whose Versions are sent copies."""
_EQUAL_TEXT = "equal-text"
"""The name of the rule that writes the Edges. If `mekoria_core.office` compares other
things one day, the rule needs a new name: the ids of the Edges have it."""
_ENDINGS = (".xlsx", ".xls", ".docx", ".doc")
"""How the name of a file ends that people make a PDF from. The formats with macros are
left out: a tool beside the document would take its candidate away."""
_FILE_BYTES = 100 * 1024 * 1024
"""How large a file can be whose text is read. It is in memory as a whole."""
_SAMPLE = 512
"""How many pieces of a text the index has at most."""
_NEAR = 20
"""How many Documents are compared as a whole."""
_ENOUGH = 0.2
"""The score from which a file is a candidate, and the share of the pieces of the copy
from which a file that has them counts as one that is near."""
_ALONE = 0.7
"""The same if only one Document is near. Nothing shows what the template is then, and
two quotes from one template can have half of their pieces in common."""
_COMPARED = 100_000
"""How many pieces a text can have that is compared with others."""
_CHARACTERS = 2_000_000
"""How many characters these pieces can have together. About 25 such texts are in memory
at a time, and the largest take 20 MB each."""
_KEPT = 100 * 1024 * 1024
"""How many bytes of texts are kept for the next sent copy. It is less than the texts
that are compared with one copy can take, so this adds nothing to the most memory."""
_RUN = 2**18
"""How many pairs of the index are sorted at once."""

type _Why = Literal["damaged", "too large", "unsupported", "unreadable"]
type _Folder = tuple[str, str]
"""The id of a Source, and the path of a folder in it."""


@dataclass(frozen=True)
class Reading:
    """What `Texts.update` did since the last time that it returned one of these."""

    written: tuple[Record, ...]
    """The new Edges."""
    skipped: Mapping[str, _Why]
    """The Versions whose content the cell keeps and whose text could not be read, by
    their ids. `unsupported` is a file with an ActiveX control, or a document of Word
    that shows the text of another file, and `unreadable` a content that the system
    could not open or read."""
    unnamed: Mapping[str, str]
    """The Versions whose name a name rule could not read, by their ids, with the error.
    Nobody is asked whether they are versions of another file. An error can have the
    name of the file in it, and not everybody may read that."""


@dataclass(frozen=True)
class Candidate:
    """The file that a sent copy was most likely made from."""

    version_id: str
    rule: Literal["equal-text", "near-text", "same-name"]
    """`equal-text`: the file has the same text, as `Texts.update` compares it.
    `near-text`: no file that the person may read has, and this one has the nearest
    text. `same-name`: only the filenames without their endings were compared."""
    was_saved_before: bool
    """Whether this version was saved before the copy was sent. If not, then for
    `equal-text`, no file with the same text was. For `near-text`, no version of the
    same file from before the send is near enough. In both cases an earlier version can
    be nearly the same: of this file for the first one, and of another file for the
    second, because the nearest file is chosen first."""
    common: int | None = None
    """How many different values or paragraphs both files have. None for `same-name`."""
    different: int | None = None
    """How many different ones the two have together."""

    @property
    def similarity(self) -> float | None:
        """The share of the different values or paragraphs that both files have."""
        if self.common is None or not self.different:
            return None
        return self.common / self.different


@dataclass(eq=False, slots=True)
class _File:
    """What the texts need to know of a Version."""

    id: str
    document_id: str
    seq: int
    occurred_at: str
    filename: str
    digest: str
    """That of the bytes."""
    is_sent: bool
    folder: _Folder
    name: Name | None = None
    """What the name rules read, if it is no sent copy."""
    name_error: str | None = None
    """Why they could not read it."""
    text: _Text | None = None
    why: _Why | None = None
    """Why the text could not be read."""


@dataclass(eq=False, slots=True)
class _Text:
    """An exact text, which several files can have."""

    number: int
    kind: str
    count: int
    pieces: int
    """How many different pieces it has."""
    is_compared: bool
    """Whether it can be compared with a text that is not equal."""
    digest: bytes
    files: dict[str, _File] = field(default_factory=dict)
    sent: dict[str, _File] = field(default_factory=dict)
    """The files and the sent copies with this text, by their ids."""


class _Index:
    """Which texts have a piece.

    A piece is a number of 40 bits here, and a text one of 24 bits. Each pair of the two
    is one number of 64 bits, so 10,000 texts take 41 MB. The pairs are in arrays that
    are sorted each for itself: to sort all of them at once takes ten times the memory.
    """

    def __init__(self) -> None:
        self._runs: list[array[int]] = []
        self._last = array("Q")
        """The pairs that are not enough for one more array."""
        self._is_sorted = True

    def __len__(self) -> int:
        return sum(map(len, self._runs)) + len(self._last)

    def add(self, text: int, pieces: Iterable[int]) -> None:
        """Add a text. It can be added twice, such as after an error."""
        self._is_sorted = False
        self._last.extend([piece << 24 | text for piece in pieces])
        if len(self._last) >= _RUN:
            self._runs.append(array("Q", sorted(self._last)))
            self._last = array("Q")

    def remove(self, texts: Collection[int]) -> None:
        def kept(run: array[int]) -> array[int]:
            return array("Q", [pair for pair in run if pair & 0xFFFFFF not in texts])

        self._runs = [run for run in map(kept, self._runs) if run]
        self._last = kept(self._last)

    def having(self, piece: int) -> Iterator[int]:
        """Yield the texts that have a piece."""
        self._sort()
        for run in (*self._runs, self._last):
            start = bisect_left(run, piece << 24)
            end = bisect_left(run, (piece + 1) << 24, start)
            for pair in run[start:end]:
                yield pair & 0xFFFFFF

    def _sort(self) -> None:
        if not self._is_sorted:
            self._last = array("Q", sorted(self._last))
            self._is_sorted = True


def _sample(pieces: Iterable[str]) -> list[int]:
    """Return the pieces of a text that go into the index: those with the lowest hashes,
    so that two texts give the same ones of what they have in common."""
    hashes = [
        int.from_bytes(blake2b(piece.encode(), digest_size=5).digest())
        for piece in pieces
    ]
    return sorted(hashes)[:_SAMPLE]


def _stem(filename: str) -> str:
    """Return a filename without its ending, to compare it with others."""
    stem = filename.rpartition(".")[0] or filename
    return unicodedata.normalize("NFC", stem.casefold())


class Texts:
    """The texts of the Office files that a cell keeps.

    They are in memory only. The first `update` reads each kept file once, which takes
    about 3 minutes for 10,000 files with 5,000 cells. Use the texts in the thread of
    their store.
    """

    def __init__(
        self, store: Store, *, names: Iterable[NameRule] = (version_number,)
    ) -> None:
        """names are the rules that find the version marks in the names of files, for
        `questions`: see `mekoria_core.names`. Raises ValueError if the store was opened
        without the directories of the content."""
        store._kept_content()
        self._store = store
        self._names = tuple(names)
        self._next = 0
        """The first position of the record tree that `update` has not read."""
        self._kinds: dict[str, str] = {}
        """The kind of each Source."""
        self._files: dict[str, _File] = {}
        """The sent copies, and each file that has a text."""
        self._of_document: defaultdict[str, dict[str, _File]] = defaultdict(dict)
        self._of_stem: defaultdict[str, dict[str, _File]] = defaultdict(dict)
        self._of_series: defaultdict[str, dict[str, _File]] = defaultdict(dict)
        """The files that are no sent copies, by their ids. The first one has those with
        a text or the ending of a workbook or a document, `_of_stem` those with an
        ending of `_ENDINGS`, and `_of_series` those whose name was read."""
        self._texts: dict[bytes, _Text] = {}
        self._numbers = 0
        self._index = _Index()
        """It has the texts of files, and not those that only sent copies have."""
        self._settled: set[str] = set()
        """The sent copies that need no Edge any more."""
        self._sent_at: dict[str, int] = {}
        """When each Version was sent the last time, by its id, also if the Event was
        withdrawn."""
        self._written: list[Record] = []
        self._skipped: dict[str, _Why] = {}
        self._unnamed: dict[str, str] = {}
        """What the next `Reading` says. An error can end the call that did it."""

    def update(self) -> Reading:
        """Read the text of each file that the cell keeps since the last time, forget
        what was destroyed, and write an Edge for each sent copy that has the same text
        as a file.

        Two files have the same text if each cell has the same place and the same value,
        or if they have the same paragraphs in the same order: see
        `mekoria_core.office`. The Edge is `near_duplicate_of` with a `similarity` of 1,
        from the Version that the cell got later to the one that it got first. A sent
        copy gets one Edge, also if several files have its text, and none if a file has
        the same bytes. If someone withdraws the Edge, this does not write another one.
        If two programs call this at the same time, a copy can get two Edges with two
        files that both have its text.

        A file that cannot be read stops nothing: it is in `skipped` of the result once,
        and only another `Texts` tries to read it again. The same holds for a name that
        a name rule cannot read, and `unnamed`. This raises what `Store.append` raises.
        Call it again then: the next result also has what this call did.
        """
        stop = self._store.size()
        while self._next < stop:
            end = min(self._next + _PAGE, stop)
            self._read_page(_page(self._store, self._next, end))
            self._next = end
        for drafts in batched(self._drafts(), _BATCH, strict=False):
            self._written += self._store.append(drafts)
        reading = Reading(tuple(self._written), self._skipped, self._unnamed)
        self._written, self._skipped, self._unnamed = [], {}, {}
        return reading

    def _read_page(self, page: _Page) -> None:
        # An error, or Ctrl-C, can stop this between any two steps, and the next call
        # reads the page again. So each step can be done twice, and what tells that a
        # file is done comes last.
        for row in page.versions:
            file = self._file(row)
            text = None
            if file.id in page.kept and file.text is None:
                text = self._read(file)
            if not file.is_sent:
                if file.name_error and file.id not in self._of_document.get(
                    file.document_id, ()
                ):
                    self._unnamed[file.id] = file.name_error
                if text or is_office(file.filename):
                    self._of_document[file.document_id][file.id] = file
                if file.filename.lower().endswith(_ENDINGS):
                    self._of_stem[_stem(file.filename)][file.id] = file
                if file.name:
                    self._of_series[file.name.series][file.id] = file
            if text:
                self._add(file, text)
            if text or file.is_sent:
                self._files[file.id] = file
        self._forget(page.destroyed)
        self._settled.update(page.linked)
        for id, time in page.sends:
            self._sent_at[id] = max(time, self._sent_at.get(id, time))

    def _file(self, row: _Row) -> _File:
        """Return what the texts know of a Version, or if they know nothing, what its
        record says."""
        seq, version, document = row
        if known := self._files.get(version["id"]):
            return known
        source = document["source_id"]
        if source not in self._kinds:
            self._kinds[source] = _kind(self._store, source)
        file = _File(
            id=version["id"],
            document_id=document["id"],
            seq=seq,
            occurred_at=version["occurred_at"],
            filename=version.get("filename", ""),
            digest=version["content"]["digest"],
            is_sent=self._kinds[source] == _MAILBOX,
            folder=(source, version["location"].rstrip("/")),
        )
        if not file.is_sent:
            try:
                file.name = read_name(file.filename, self._names)
            except Exception as error:
                # A rule can come from anybody. Its error costs only the questions about
                # this file.
                file.name_error = repr(error)
        return file

    def _read(self, file: _File) -> OfficeText | None:
        try:
            text = _read_text(self._store, file.id)
        except Unreadable as error:
            self._skipped[file.id] = file.why = _why(error)
            return None
        return text if text and text.digest else None

    def _add(self, file: _File, found: OfficeText) -> None:
        assert found.digest
        text = self._texts.get(found.digest)
        if text is None:
            number = self._numbers
            self._numbers += 1
            pieces = len(found.pieces)
            size = sum(map(len, found.pieces))
            text = _Text(
                number=number,
                kind=found.kind,
                count=found.count,
                pieces=pieces,
                is_compared=pieces <= _COMPARED and size <= _CHARACTERS,
                digest=found.digest,
            )
            self._texts[found.digest] = text
        if file.is_sent:
            text.sent[file.id] = file
        else:
            if text.is_compared and not text.files:
                self._index.add(text.number, _sample(found.pieces))
            text.files[file.id] = file
        file.text = text

    def _forget(self, destroyed: Iterable[str]) -> None:
        """Forget the texts whose content was destroyed. An error can have stopped the
        call that read one before `_files` had it, so this looks at the texts."""
        ids = set(destroyed)
        if not ids:
            return
        # The index comes first: later, nothing would say what is still in it.
        texts = list(self._texts.values())
        self._index.remove({text.number for text in texts if text.files.keys() <= ids})
        for text in texts:
            for files in (text.files, text.sent):
                for id in ids & files.keys():
                    files[id].text = None
                    del files[id]
            if not text.files and not text.sent:
                del self._texts[text.digest]

    def _drafts(self) -> Iterator[Draft]:
        """Yield the Edges that the cell lacks. Once one is written, the next call of
        `update` reads it and settles the sent copy."""
        for text in self._texts.values():
            if not text.files:
                continue
            first = min(text.files.values(), key=lambda one: one.seq)
            for sent in text.sent.values():
                if sent.id in self._settled:
                    continue
                if _is_in_a_folder(self._store, sent.digest):
                    self._settled.add(sent.id)
                else:
                    yield self._edge(text, sent, first)

    def _edge(self, text: _Text, sent: _File, file: _File) -> Draft:
        first, later = sorted((sent, file), key=lambda one: one.seq)
        fields: dict[str, Any] = {
            "relation": "near_duplicate_of",
            "subject_id": later.id,
            "object_id": first.id,
            "similarity": 1.0,
            "evidence": [{"description": _evidence(text)}],
            "decided_by": {"kind": "rule", "rule": _EQUAL_TEXT, "rule_version": "1"},
            # As section 3 says for an Edge.
            "occurred_at": max(
                (sent.occurred_at, file.occurred_at), key=lambda time: instant(time)
            ),
        }
        ends = fields["relation"], later.id, first.id
        id = ids.edge_id(self._store.cell_id, *ends, _EQUAL_TEXT)
        return Draft(Edge, id, fields)

    def candidates(
        self, reader: Reader, principals: Iterable[Principal], sends: Iterable[Event]
    ) -> dict[str, Candidate]:
        """Return the file that each sent copy was most likely made from, by the id of
        the Event that says that it was sent. A copy without a candidate is left out.

        This gives a candidate for each Event that it gets, also if a file has the same
        bytes, if an Edge says already what the copy was made from, or if the Event was
        withdrawn. So leave out those that need no answer.

        Everything is worked out from the files that the person may read: which files
        are near, and also what is common to many of them. So neither a candidate nor a
        missing one tells the person of another file.

        If the sent copy has a text, a file with the same text comes first. If there is
        none, this compares the text with that of each file. What nearly all of the
        nearest files have is their template, and counts little or nothing. Without a
        text, as for a PDF, it looks for the workbook or the document with the same
        filename without the ending. If two of these differ, there is no candidate.

        Call `update` first. Raises ValueError if the person may not see one of the
        Events, or if reader is that of another cell.
        """
        times = [(one, _sent_at(one.occurred_at, one.recorded_at)) for one in sends]
        found = {
            send.id: one for send, one in self._candidates(reader, principals, times)
        }
        for send, _ in times:
            if send.id not in found:
                raise ValueError(f"the person may see no Event {send.id}")
        return {id: one for id, one in found.items() if one}

    def _candidates(
        self,
        reader: Reader,
        principals: Iterable[Principal],
        sends: Iterable[tuple[Event, int]],
    ) -> Iterator[tuple[Event, Candidate | None]]:
        """Yield each Event with its candidate. To find one takes time, so the caller
        can stop when it has enough of them.

        Each Event comes with the time of the send, as `Candidate.was_saved_before` uses
        it. An Event that the person may not see is left out.
        """
        if reader.cell_id != self._store.cell_id:
            raise ValueError("the reader is that of another cell")
        sends = list(sends)
        wanted = {send.id for send, _ in sends} | self._of_document.keys()
        visible = reader.visible(principals, wanted)
        view = _View(self._store, self._index, self._texts.values(), visible)
        for send, time in sends:
            if send.id not in visible:
                continue
            sent = self._files.get(send.target_id)
            if sent is None or not sent.is_sent:
                yield send, None
            elif sent.text and (equal := view.equal_text(sent.text, time)):
                yield send, equal
            elif sent.text and sent.text.is_compared:
                yield send, view.near_text(sent, time, self._of_document)
            else:
                files = self._of_stem.get(_stem(sent.filename), {})
                yield send, view.same_name(files.values(), time)


class _View:
    """The texts that one person may read, for one call of `candidates`."""

    def __init__(
        self,
        store: Store,
        index: _Index,
        texts: Iterable[_Text],
        visible: Collection[str],
    ) -> None:
        self._store = store
        self._index = index
        self._visible = visible
        firsts = []
        for text in texts:
            if files := self._readable(text):
                firsts.append((min(files, key=lambda one: one.seq), text.number))
        firsts.sort(key=lambda pair: pair[0].seq)
        self._first = [file for file, _ in firsts]
        """The first file with each text that the person may read. Copies of a file have
        one text, so they count once, for the Document of this one."""
        self._numbers = {number: new for new, (_, number) in enumerate(firsts)}
        """The number of each of these texts here, which is its place in `_first`. The
        numbers of the index depend on the hidden files too, so if they decided between
        two texts, the answer would tell of a hidden file."""
        self._total = len({one.document_id for one in self._first})
        self._having: dict[int, tuple[Collection[int], int]] = {}
        """What `_texts_with` returned for each piece."""
        self._kept: dict[str, frozenset[str]] = {}
        """The pieces of the last texts that were compared, by the id of the Version.
        Many sent copies are near the same files."""
        self._size = 0
        """How many bytes these take."""

    def _readable(self, text: _Text) -> list[_File]:
        files = text.files.values()
        return [one for one in files if one.document_id in self._visible]

    def _read_pieces(self, version_id: str) -> frozenset[str]:
        """Return the pieces of a text, or none if it cannot be read any more."""
        try:
            text = _read_text(self._store, version_id)
        except Unreadable:
            text = None
        return text.pieces if text else frozenset()

    def _pieces_of(self, version_id: str) -> frozenset[str]:
        """Return the same as `_read_pieces`, and keep it for the next sent copy."""
        pieces = self._kept.pop(version_id, None)
        if pieces is None:
            pieces = self._read_pieces(version_id)
            self._size += _size(pieces)
        # The last one of the dict is the one that was used last.
        self._kept[version_id] = pieces
        while self._size > _KEPT:
            first = next(iter(self._kept))
            self._size -= _size(self._kept.pop(first))
        return pieces

    def equal_text(self, text: _Text, time: int) -> Candidate | None:
        """Return the last file with a text that was saved before a time, or if there is
        none, the first one that was saved later."""
        files = [
            one
            for one in sorted(self._readable(text), key=_when)
            if not _is_destroyed(self._store, one.id)
        ]
        if not files:
            return None
        before = [one for one in files if instant(one.occurred_at) <= time]
        file = before[-1] if before else files[0]
        return Candidate(
            version_id=file.id,
            rule="equal-text",
            was_saved_before=bool(before),
            common=text.pieces,
            different=text.pieces,
        )

    def near_text(
        self, sent: _File, time: int, of_document: Mapping[str, Mapping[str, _File]]
    ) -> Candidate | None:
        """Return the file whose text is the nearest one, if it is near enough."""
        mine = self._read_pieces(sent.id)
        if not mine:
            return None
        nearness = self._nearness(mine)
        # A file that has little of the copy does not show what the template of the copy
        # is. How much else the file has says nothing about that.
        near = {
            file: theirs
            for file, theirs in self._nearest(nearness).items()
            if len(mine & theirs) >= _ENOUGH * len(mine)
        }
        if not near:
            return None
        score = _score(mine, near.values())
        best = max(near, key=lambda file: score(near[file]))
        enough = _ENOUGH if len(near) > 1 else _ALONE
        versions = {
            one: nearness[self._numbers[one.text.number]]
            for one in sorted(of_document[best.document_id].values(), key=_when)
            if one.text and one.text.is_compared
        }
        before = [one for one in versions if instant(one.occurred_at) <= time]
        # The one that was saved nearest to the time of the send comes first. It wins if
        # another one is equally good.
        for some, was_saved_before in (
            (before[::-1], True),
            (list(versions)[len(before) :], False),
        ):
            highest, found = 0.0, None
            nearest = sorted(some, key=versions.__getitem__, reverse=True)[:_NEAR]
            for file in some:
                if file not in nearest:
                    continue
                # Only what is compared now is in memory, because a file can have many
                # large versions.
                theirs = near.get(file) or self._read_pieces(file.id)
                if theirs and (one := score(theirs)) > highest:
                    highest = one
                    found = Candidate(
                        version_id=file.id,
                        rule="near-text",
                        was_saved_before=was_saved_before,
                        common=len(mine & theirs),
                        different=len(mine | theirs),
                    )
            if highest >= enough:
                return found
        return None

    def _nearness(self, mine: Iterable[str]) -> list[int]:
        """Return for each text how much it has in common with a sample of the pieces of
        another one. A piece counts more if fewer Documents have it."""
        found = [self._texts_with(piece) for piece in _sample(mine)]
        # If most texts have a piece, each one gets its number first, and those without
        # it lose it again. So a piece of a template takes no time.
        most = sum(-weight for _, weight in found if weight < 0)
        nearness = [most] * len(self._first)
        for texts, weight in found:
            for one in texts:
                nearness[one] += weight
        return nearness

    def _texts_with(self, piece: int) -> tuple[Collection[int], int]:
        """Return the texts that have a piece, and how much it counts. If most of them
        have it, return the others, and the number is below 0."""
        if piece not in self._having:
            numbers = self._numbers
            texts = {
                numbers[one] for one in self._index.having(piece) if one in numbers
            }
            if not texts:
                # Most of what a copy has of its own is not worth keeping.
                return (), 0
            count = len({self._first[one].document_id for one in texts})
            weight = _weight(self._total, count)
            if 2 * len(texts) > len(self._first):
                texts, weight = set(range(len(self._first))) - texts, -weight
            self._having[piece] = array("L", texts), weight
        return self._having[piece]

    def _nearest(self, nearness: Sequence[int]) -> dict[_File, frozenset[str]]:
        """Return the files with the nearest texts, one of each Document, and their
        pieces."""
        near: dict[_File, frozenset[str]] = {}
        documents = set()
        numbers = range(len(nearness))
        # Of two texts that are equally near, the one that the cell got first.
        for number in sorted(numbers, key=nearness.__getitem__, reverse=True):
            if not nearness[number] or len(near) == _NEAR:
                break
            file = self._first[number]
            if file.document_id not in documents and (
                pieces := self._pieces_of(file.id)
            ):
                near[file] = pieces
                documents.add(file.document_id)
        return near

    def same_name(self, files: Iterable[_File], time: int) -> Candidate | None:
        """Return the last version that was saved before a time, if only one Document
        has one, or if those of all Documents have the same bytes."""
        last: dict[str, _File] = {}
        for file in sorted(files, key=_when):
            if file.document_id in self._visible and instant(file.occurred_at) <= time:
                last[file.document_id] = file
        if len({file.digest for file in last.values()}) != 1:
            return None
        found = [
            file for file in last.values() if not _is_destroyed(self._store, file.id)
        ]
        if not found:
            return None
        first = min(found, key=lambda one: one.seq)
        return Candidate(first.id, "same-name", was_saved_before=True)


def _sent_at(occurred_at: str, recorded_at: str) -> int:
    """Return the time of a send, from the two times of its Event. The first one is that
    of the message, where it can have any year."""
    return min(instant(occurred_at), instant(recorded_at))


def _when(file: _File) -> tuple[int, int]:
    """Return what files are sorted by: when one was saved, and then the order in which
    the cell got them."""
    return instant(file.occurred_at), file.seq


def _size(pieces: frozenset[str]) -> int:
    """Return how many bytes of memory the pieces of a text take."""
    return sum(map(getsizeof, (pieces, *pieces)))


def _weight(total: int, count: int) -> int:
    """Return how much a piece counts that count of total files have.

    It is a whole number, so that equal sums are equal. The rounding of a decimal one
    would decide between two versions that are equally good.
    """
    return round(math.log((total + 1) / count) * 1_000_000)


def _score(mine: frozenset[str], near: Collection[frozenset[str]]) -> Any:
    """Return a function that says how near a text is to mine, from 0 to 1.

    It is the share of the pieces that both have. A piece counts more if fewer of the
    near texts have it, and not at all if all of them do: it is from their template.
    """
    have = Counter(piece for pieces in near for piece in pieces)

    def weight(piece: str) -> int:
        count = have[piece]
        if count == len(near) and count > 1:
            return 0
        return _weight(len(near), count or 1)

    def score(theirs: frozenset[str]) -> float:
        whole = sum(map(weight, mine | theirs))
        return sum(map(weight, mine & theirs)) / whole if whole else 0.0

    return score


def _why(error: Unreadable) -> _Why:
    match error:
        case TooLarge():
            return "too large"
        case Unsupported():
            return "unsupported"
        case Damaged():
            return "damaged"
    return "unreadable"


def _evidence(text: _Text) -> str:
    """Return what the Edge between two files with one text says."""
    if text.kind == "cells":
        # Those in form controls count too.
        what, how = "value", "each in the same place"
    else:
        what, how = "paragraph", "in the same order"
    if text.count > 1:
        return f"Both files have the same {text.count} {what}s, {how}."
    # The text in shapes does not count, so there can be more than this.
    return f"Both files have one {what}, and it is the same."


# What the texts ask the store

type _Row = tuple[int, dict[str, Any], dict[str, Any]]
"""The `seq` and the body of a Version, and the body of its Document."""
type _Column = Literal["id", "digest", "document_id"]


@dataclass(frozen=True)
class _Page:
    """What some of the records say that the texts need."""

    versions: list[_Row]
    """Each new Version, and each older one that the cell now keeps."""
    kept: set[str]
    """The Versions whose content the cell keeps by one of these records."""
    destroyed: list[str]
    linked: list[str]
    """The Versions that an Edge of the rule names."""
    sends: list[tuple[str, int]]
    """The target and the time of each Event that says that something was sent."""


@_closing
def _page(store: Store, start: int, stop: int) -> _Page:
    """Read the records from position start up to stop."""

    def rows(query: Any) -> list[Any]:
        return store._connection.execute(
            query, {"start": start, "stop": stop}
        ).fetchall()

    versions = rows(
        """
        SELECT v.seq, v.body, d.body FROM mekoria.record AS v
        JOIN mekoria.record AS d ON d.id = v.document_id
        WHERE v.type = 'version' AND v.seq >= %(start)s AND v.seq < %(stop)s
        UNION
        SELECT v.seq, v.body, d.body FROM mekoria.content AS c
        JOIN mekoria.record AS v ON v.id = c.version_id
        JOIN mekoria.record AS d ON d.id = c.document_id
        WHERE c.pointer_seq >= %(start)s AND c.pointer_seq < %(stop)s
        ORDER BY 1
        """
    )
    kept = rows(
        """
        SELECT version_id FROM mekoria.content
        WHERE pointer_seq >= %(start)s AND pointer_seq < %(stop)s
        """
    )
    others = rows(
        """
        SELECT type, body FROM mekoria.record
        WHERE seq >= %(start)s AND seq < %(stop)s
        AND type IN ('tombstone', 'edge', 'event')
        """
    )
    of_type = defaultdict(list)
    for type, body in others:
        of_type[type].append(json.loads(body))
    return _Page(
        versions=_parsed(versions),
        kept={str(id) for [id] in kept},
        destroyed=[one["target_id"] for one in of_type["tombstone"]],
        linked=[
            edge[end]
            for edge in of_type["edge"]
            if edge["decided_by"].get("rule") == _EQUAL_TEXT
            for end in ("subject_id", "object_id")
        ],
        sends=[
            (event["target_id"], _sent_at(event["occurred_at"], event["recorded_at"]))
            for event in of_type["event"]
            if event["action"] == "sent_external"
        ],
    )


def _parsed(rows: Iterable[tuple[int, str, str]]) -> list[_Row]:
    return [
        (seq, json.loads(version), json.loads(document))
        for seq, version, document in rows
    ]


@_closing
def _versions(store: Store, column: _Column, values: Iterable[str]) -> list[_Row]:
    """Return the Versions that have one of some values in a column, in the order of
    `seq`. The values are ids or digests, as the records have them."""
    of_text = from_text if column == "digest" else UUID
    query = f"""
        SELECT v.seq, v.body, d.body FROM mekoria.record AS v
        JOIN mekoria.record AS d ON d.id = v.document_id
        WHERE v.type = 'version' AND v.{column} = ANY(%s) ORDER BY v.seq
    """
    wanted = [of_text(one) for one in set(values)]
    rows = store._connection.execute(query.encode(), [wanted])
    return _parsed(rows.fetchall())


@_closing
def _kind(store: Store, source_id: str) -> str:
    """Return the kind of a Source."""
    [[body]] = store._connection.execute(
        "SELECT body FROM mekoria.record WHERE id = %s", [UUID(source_id)]
    )
    return json.loads(body)["kind"]


@_closing
def _is_in_a_folder(store: Store, digest: str) -> bool:
    """Tell whether a Version outside a mailbox has the bytes with a digest."""
    rows = store._connection.execute(
        """
        SELECT DISTINCT d.body FROM mekoria.record AS v
        JOIN mekoria.record AS d ON d.id = v.document_id
        WHERE v.digest = %s
        """,
        [from_text(digest)],
    ).fetchall()
    sources = {json.loads(body)["source_id"] for [body] in rows}
    return any(_kind(store, source) != _MAILBOX for source in sources)


@_closing
def _is_destroyed(store: Store, version_id: str) -> bool:
    """Tell whether the content of a Version was destroyed. The texts learn that only
    from the next `update`."""
    kept = store._kept_content().find(version_id)
    return kept is not None and kept.is_destroyed


@_closing
def _read_text(store: Store, version_id: str) -> OfficeText | None:
    """Return the text of a Version, or None if the cell does not have its content or if
    it is no file of Office. Raises Unreadable if the content cannot be read."""
    vault = store._kept_content()
    with vault.in_use():
        kept = vault.find(version_id)
        if kept is None or kept.is_destroyed:
            return None
        try:
            with vault.open(kept) as file:
                data = file.read(len(START))
                if data != START:
                    return None
                data += file.read(_FILE_BYTES + 1 - len(START))
        except (FileNotFoundError, sealing.Damaged) as error:
            raise Damaged(str(error)) from error
        except OSError as error:
            # Such as a file without the permission to read it, or a damaged disk.
            raise Unreadable(str(error)) from error
    if len(data) > _FILE_BYTES:
        raise TooLarge(f"it has over {_FILE_BYTES:,} bytes")
    return read_office(data)
