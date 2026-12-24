"""The text of an Excel workbook (.xlsx) or a Word document (.docx).

A text has two forms. The exact one says whether two files have the same text: it has
each cell with its place and its saved value, or each paragraph and the tables around
them, in the order of the file. The pieces are for comparing texts that are not equal:
the set of the different values or paragraphs, in Unicode's Normalization Form KC and
without white space.

What is compared, and what is not:

- **Excel:** the name of each sheet, each cell that has a value, the answers in form
  controls such as check boxes, with the items of a list, and whether dates count from
  1900 or 1904. Two numbers are the same if they have the same value, because another
  program saves `5` as `5.0`. A formula counts as the value that Excel saved for it, or
  if none was saved, as its formula. A text counts without the reading that Japanese
  Excel saves with it. Not compared: a formula that has a value, the formats of numbers
  and cells, merged cells, whether a sheet or a row is hidden, the headers and footers
  of a printed page, comments, an image or a data type such as a stock in a cell, and
  slicers and timelines. Excel 2007 saves form controls in an older form, so neither
  their answers nor the texts beside them are compared.
- **Word:** each paragraph of the body that has a text, the cell of a table that it is
  in, also a merged one, and the answers in form fields. If a content control is bound
  to data in another part of the file: which data it shows, all such data, the choices
  of each list, and the properties of the file, such as its title. Not compared:
  headers, footers, footnotes, endnotes, comments, where a page begins, the readings
  over characters, how a content control shows a date, and what tracked changes have
  deleted or moved away.
- **Both:** the text in text boxes and other shapes, and how many empty ones come right
  before it, because a form can have a box for each digit of a number. This is only in
  the exact form, and not in the pieces. Not compared: where a shape is, such as a
  circle around one of two answers, any other empty one, WordArt of Word 2007, SmartArt,
  images, and charts with the text boxes in them. Also not the numbers and bullets of
  lists, and how an equation is built. In Word, an embedded object, a picture in the
  form of Word 2007 or a horizontal line is saved as an empty shape and counts as one.
- **Both:** which words are struck out, as in a form where one of two answers is. In
  Excel, it does not count if a condition strikes them out, and in Word, if a style
  does. Not compared: any other format of the characters, so `10²` with a raised `2` is
  `102`.

Two files that look the same can still have different texts here: if one program saves a
date as a text or a number with fewer digits, or if a field in a document has another
field in its code, whose result counts although Word does not show it.

This refuses a file with an ActiveX control, and a document of Word that shows the text
of another file. It does not read these parts, so two such files could differ in them.

The files come from outside, so a file can be made to hurt. This reads it as a stream,
stops at the limits below, and refuses a DOCTYPE, which a file of Office never has.
"""

import hashlib
import io
import math
import re
import unicodedata
import zipfile
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from functools import partial
from posixpath import dirname, join, normpath
from typing import Literal
from xml.parsers import expat

START = b"PK\x03\x04"
"""The first bytes of an .xlsx or a .docx, as of any ZIP file that is not empty."""
XML_BYTES = 64 * 1024 * 1024
"""How many bytes of XML a file can have, as far as this reads them."""
ITEMS = 1_000_000
"""How many cells with a value, or paragraphs with a text, a file can have."""
CHARACTERS = 20_000_000
"""How many characters these can have together, and also their pieces: NFKC makes 18
characters of a single one."""
ELEMENTS = 5_000_000
"""How many elements the XML can have. Each one takes time, also if it has no text."""
LEVELS = 100
"""How deep the elements can be in each other."""
NAMES = 10_000
"""How many different names the elements, attributes and namespaces of a part can have.
The parser keeps each one in memory."""
SPACE = 200
"""How many bytes the name of a namespace can have. It stands in the file once, and the
parser gives it with each element. The longest one that this reads has 73."""
TAG = 8 * 1024 * 1024
"""How many bytes one tag can have. The parser gives all of its attributes at once. Word
saves a whole drawing in one."""
DIRECTORY = 4 * 1024 * 1024
"""How many bytes the list of the parts of a file can have. It is read at once."""
PARTS = 10_000
"""How many sheets or other parts one part can name."""
NAME = 1000
"""How many characters such a name can have."""
FORMATS = 500_000
"""How many parts with a format of their own a text can have, and also all the texts
that the cells of a workbook share, and how many formats the cells can have."""
ROWS = 1_048_576
"""How many rows a sheet of Excel has."""
_SLICE = 1000
"""How many characters are normalized at once. Python before 3.14.6 takes a time for the
marks on one character that grows with the square of their number."""
_JOIN = 10_000
"""How many pieces of a text are in memory before they are joined. A piece can be one
character, which takes 60 bytes and more."""
_CHUNK = 64 * 1024
_PART = 4096
"""How many bytes each part of the file counts at least, because opening one takes time
too."""

_PACKAGE = "http://schemas.openxmlformats.org/package/2006/relationships"
_COMPATIBILITY = "http://schemas.openxmlformats.org/markup-compatibility/2006"
# Excel and Word can save a file in the strict form of the standard, whose names differ.
_LINK = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "http://purl.oclc.org/ooxml/officeDocument/relationships",
)
_EXCEL = (
    "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "http://purl.oclc.org/ooxml/spreadsheetml/main",
)
_WORD = (
    "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "http://purl.oclc.org/ooxml/wordprocessingml/main",
)
_DRAWING = (
    "http://schemas.openxmlformats.org/drawingml/2006/main",
    "http://purl.oclc.org/ooxml/drawingml/main",
)
_SHEET_DRAWING = (
    "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing",
    "http://purl.oclc.org/ooxml/drawingml/spreadsheetDrawing",
)
_MATH = (
    "http://schemas.openxmlformats.org/officeDocument/2006/math",
    "http://purl.oclc.org/ooxml/officeDocument/math",
)
_EXTENDED = (
    "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties",
    "http://purl.oclc.org/ooxml/officeDocument/extendedProperties",
)
_CUSTOM = (
    "http://schemas.openxmlformats.org/officeDocument/2006/customXml",
    "http://purl.oclc.org/ooxml/officeDocument/customXml",
)
_CORE = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
_DUBLIN = "http://purl.org/dc/elements/1.1/"
_EXCEL_2010 = "http://schemas.microsoft.com/office/spreadsheetml/2009/9/main"
_WORD_2010 = "http://schemas.microsoft.com/office/word/2010/wordprocessingShape"
_WORD_2012 = "http://schemas.microsoft.com/office/word/2012/wordml"
_VML = "urn:schemas-microsoft-com:vml"
"""The shapes of Word 2007."""


class Unreadable(ValueError):
    """The text of a file cannot be read."""


class Damaged(Unreadable):
    """The file is not as Excel or Word writes it."""


class TooLarge(Unreadable):
    """The file is over a limit."""


class Unsupported(Unreadable):
    """The file has a text in a form that this does not read."""


@dataclass(frozen=True)
class OfficeText:
    """The text of a workbook or a document."""

    kind: Literal["cells", "paragraphs"]
    count: int
    """How many cells with a value and form controls with an answer the file has, or how
    many paragraphs with a text. Those in shapes do not count."""
    digest: bytes | None
    """The digest of the exact form. Two files with the same digest have the same text.
    None if there is no text, or only in shapes: two empty forms do not come from one
    another."""
    pieces: frozenset[str]


def _names(spaces: Iterable[str], names: str) -> dict[str, str]:
    """Return the short name of each element by the name that expat gives it."""
    return {f"{space}}}{name}": name for space in spaces for name in names.split()}


_RELATIONSHIP = _names([_PACKAGE], "Relationship")
_BOXES = dict.fromkeys(
    _names(_WORD, "txbxContent")
    | _names([_WORD_2010], "wsp")
    | _names([_VML], "shape rect oval roundrect line polyline arc curve")
    | _names([*_DRAWING, *_SHEET_DRAWING], "sp txBody"),
    "box",
)
"""The shapes, and what has the text in one. Office often leaves that out if there is no
text, so the shape is a box too, and what has its text is a box in this one."""
_SHAPES = (
    _BOXES
    | _names(_DRAWING, "p r fld rPr br t")
    | _names(_MATH, "r t")
    | _names([_COMPATIBILITY], "Fallback")
)
"""Those of the part with the shapes of a sheet. Excel saves the text beside a form
control there too."""
_MAIN = (
    _names(_EXCEL, "workbook workbookPr sheet")
    | _names(_WORD, "document p r t tab ptab br cr noBreakHyphen sym strike dstrike")
    | _names(_WORD, "tbl tr tc gridBefore gridSpan vMerge altChunk subDoc control")
    | _names(_WORD, "checkBox ddList checked default result listEntry")
    | _names(_WORD, "del moveFrom rt rPrChange trPrChange tcPrChange listItem")
    | _names([*_WORD, _WORD_2012], "dataBinding")
    | _SHAPES
)
"""Those of the part that the file starts from. A document has its text there, also that
of its text boxes. Word saves some drawings in a locked canvas, with the elements that a
sheet has for its shapes."""
_STYLES = _names(_EXCEL, "fonts font strike cellXfs xf")
_STRINGS = _names(_EXCEL, "si r rPr strike t rPh")
_CELLS = _names(_EXCEL, "row c v f r rPr strike t rPh control drawing")
_CONTROL = _names([_EXCEL_2010], "formControlPr item")
_PROPERTY = (
    _names([_DUBLIN], "title subject creator description")
    | _names([_CORE], "keywords category contentStatus")
    | _names(_EXTENDED, "Company Manager")
)
"""The properties of a file that a content control of Word can show."""
_PROPERTY_PARTS = {"core-properties", "extended-properties", "extendedProperties"}
"""How a file names the parts with them. The last one is the strict form."""
_DATA = _names(_CUSTOM, "datastoreItem")
"""What has the id of a part with data."""
_BINDING = ("prefixMappings", "xpath", "storeItemID")
"""The attributes that say what a content control shows: the short names of namespaces,
the place of the value, and the id of the part."""
_HIDDEN = {"del", "moveFrom", "rt", "Fallback"}
_HIDDEN |= {"rPrChange", "trPrChange", "tcPrChange"}
"""The elements of a document that do not count. The last three have the format from
before a tracked change, and `Fallback` repeats a text box for older programs."""
_SPANS = {"gridBefore": "0", "gridSpan": "1", "vMerge": ""}
"""What says that a cell of a table is shifted or merged, with the value that says that
it is not."""
_ANSWERS = {
    "CheckBox": ("checked", "Unchecked"),
    "Radio": ("checked", "Unchecked"),
    "Drop": ("sel", "0"),
    "List": ("sel", "0"),
    "Scroll": ("val", "0"),
    "Spin": ("val", "0"),
}
"""The attribute with the answer in each kind of form control of Excel, and its value if
the file does not say it. The other kinds, such as a button, have none."""
_KINDS = {"s": "text", "str": "text", "inlineStr": "text"}
"""The type of a value in the exact form, if it is not the type of its cell. Programs
save a text in three ways."""
_PLACE = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})")


def read_office(data: bytes) -> OfficeText | None:
    """Return the text of a file, or None if it is no .xlsx and no .docx. The content
    decides, and not the filename. A file with macros or a template, such as an .xlsm,
    has the same form, so its text is read too.

    Raises Damaged, TooLarge or Unsupported.
    """
    if not data.startswith(START):
        return None
    try:
        return _Package(data).read()
    except Unreadable, MemoryError:
        raise
    except Exception as error:
        # The ZIP file and the XML come from outside, and the libraries that read them
        # do not say which errors they raise at a file that somebody made up.
        raise Damaged(f"{type(error).__name__}: {error}") from error


class _Lines:
    """The exact form of a text, line by line. Only its digest is in memory."""

    def __init__(self) -> None:
        self._digest = hashlib.sha256()
        self._is_empty = True
        self._empty = 0
        """How many boxes without a text came after the last line."""

    def note(self, *texts: str) -> None:
        """Add texts to the exact form."""
        last = texts[-1]
        if len(last) <= _CHUNK:
            self._digest.update(_line(*texts))
        else:
            # The same bytes, without having all of them in memory once more.
            self._digest.update(_line(*texts[:-1])[:-1] + f"{len(last)}:".encode())
            for start in range(0, len(last), _CHUNK):
                self._digest.update(last[start : start + _CHUNK].encode())
            self._digest.update(b"\n")
        self._is_empty = False
        self._empty = 0

    def add(self, value: str, *texts: str) -> None:
        """Add a cell or a paragraph. texts say where and what it is."""
        self.note(*texts, value)

    def add_paragraph(self, runs: _Runs) -> None:
        """Add a paragraph if it has a text. This takes the text out of runs first, so
        that a long one is not in memory twice, and one in 100 elements is not read 100
        times."""
        text, formats = runs.text(), runs.formats
        runs.clear()
        if text and not text.isspace():
            self.add(text, "paragraph", *_struck(formats, len(text)))

    def add_box(self, box: _Lines) -> None:
        """Add the text of a text box or a shape. One without a text only counts if the
        next line is that of a box: then it says which of the boxes has the text."""
        if box._is_empty:
            self._empty += 1
        else:
            self.note("box", str(self._empty), box._digest.hexdigest())


class _Exact(_Lines):
    """Collects the text of a file, and counts what it has against the limits. A text
    box does not count, and its text is not in the pieces."""

    def __init__(self, kind: Literal["cells", "paragraphs"]) -> None:
        super().__init__()
        self._kind: Literal["cells", "paragraphs"] = kind
        self._count = 0
        self._characters = 0
        self._values: set[str] = set()

    def add(self, value: str, *texts: str) -> None:
        self._count += 1
        self._characters += len(value)
        if self._count > ITEMS:
            raise TooLarge(f"it has over {ITEMS:,} {self._kind}")
        if self._characters > CHARACTERS:
            raise TooLarge(f"its {self._kind} have over {CHARACTERS:,} characters")
        self.note(*texts, value)
        self._values.add(value)

    def text(self) -> OfficeText:
        """Return the text. Nothing can be added after this."""
        pieces = _pieces(self._values)
        digest = self._digest.digest() if pieces else None
        return OfficeText(self._kind, self._count, digest, pieces)


def _pieces(values: set[str]) -> frozenset[str]:
    """Return the pieces of the values. This takes each value out of the set, so that
    not all of them are in memory twice."""
    pieces = set()
    size = 0
    while values:
        value = values.pop()
        parts = []
        for start in range(0, len(value), _SLICE):
            some = unicodedata.normalize("NFKC", value[start : start + _SLICE])
            parts.append("".join(some.split()))
            size += len(parts[-1])
            if size > CHARACTERS:
                raise TooLarge(f"its pieces have over {CHARACTERS:,} characters")
        # Joining a long one takes as much memory again.
        del value
        pieces.add("".join(parts))
    pieces.discard("")
    return frozenset(pieces)


type _Formats = list[tuple[int, int, bool]]
"""The parts of a text that have a format of their own: where each one starts and ends,
and whether it is struck out."""


class _Runs:
    """Collects one text after another, and which parts of it are struck out."""

    def __init__(self, around: _Runs | None = None) -> None:
        # A text box can be in a text that is still open: around. Both are in memory, so
        # they have one limit.
        self._limit = around._limit - around._size if around else CHARACTERS
        self._parts: list[str] = []
        self._joined: list[str] = []
        """The text before `_parts`."""
        self._size = 0
        self.formats: _Formats = []
        self._start: int | None = None
        """Where the run begins that is open, if it has a format of its own."""
        self._is_struck = False

    def clear(self) -> None:
        """Begin the next text. A new object for each cell would take longer."""
        if self._size:
            self._parts, self._joined, self._size, self.formats = [], [], 0, []

    def add(self, text: str) -> None:
        self._parts.append(text)
        self._size += len(text)
        if self._size > self._limit:
            raise TooLarge(f"a text has over {CHARACTERS:,} characters")
        if len(self._parts) > _JOIN:
            self._joined.append("".join(self._parts))
            self._parts = []

    def format(self) -> None:
        """Give the run that is open a format of its own, so that the one of its cell
        does not count for it."""
        self._start, self._is_struck = self._size, False

    def strike(self, value: str | None) -> None:
        """Strike out the run that is open. value is that of the element."""
        if _is_on(value):
            self._start, self._is_struck = self._size, True

    def end_run(self) -> None:
        start, self._start = self._start, None
        if start is None or start == self._size:
            return
        # Programs can split a run in two, and the text is still the same.
        if self.formats and self.formats[-1][1:] == (start, self._is_struck):
            start, _, _ = self.formats.pop()
        self.formats.append((start, self._size, self._is_struck))
        if len(self.formats) > FORMATS:
            raise TooLarge(f"a text has over {FORMATS:,} formats")

    def text(self) -> str:
        return "".join(self._joined + self._parts)


def _struck(formats: _Formats, size: int, is_struck: bool = False) -> list[str]:
    """Return the places of what is struck out in a text, for the exact form. is_struck
    tells whether the parts without a format of their own are."""
    if not is_struck:
        return [f"{start}-{end}" for start, end, is_out in formats if is_out]
    places = []
    last = 0
    for start, end, is_out in formats:
        if not is_out:
            if last < start:
                places.append(f"{last}-{start}")
            last = end
    if last < size:
        places.append(f"{last}-{size}")
    return places


def _is_on(value: str | None) -> bool:
    """Tell whether an element that says yes or no says yes, as one without a value."""
    return value not in ("0", "false", "off")


def _number(value: str) -> str:
    """Return the shortest text with the value of a number. Excel saves 1.1 as
    1.1000000000000001, and other programs save 5 as 5.0."""
    try:
        number = float(value)
    except ValueError:
        return value
    # Python also takes 1_000 and the digits of other scripts, and Excel does not.
    if not value.isascii() or "_" in value or not math.isfinite(number):
        return value
    # Adding 0 makes 0 of -0.
    return repr(number + 0.0).removesuffix(".0")


def _add_answer(
    exact: _Exact, control: str, name: str, attributes: Mapping[str, str]
) -> None:
    """Add the answer in a form control of Excel, if it can have one."""
    if name == "item":
        # The answer in a list is only the number of one of its items.
        exact.note("item", attributes.get("val", ""))
        return
    kind = attributes.get("objectType", "")
    if kind in _ANSWERS:
        answer, usual = _ANSWERS[kind]
        value = attributes.get(answer, usual)
        # A list in which a person can choose more than one answer has this too.
        more = attributes.get("multiSel", "")
        # The items of a list can also be in cells.
        cells = attributes.get("fmlaRange", "")
        exact.add(f"{control}: {value} {more}".rstrip(), "control", kind, cells)


def _check_names(attributes: Mapping[str, str]) -> None:
    """Refuse an element whose attributes are too long to stay in memory."""
    if any(len(value) > NAME for value in attributes.values()):
        raise TooLarge(f"a name of a sheet or a part has over {NAME:,} characters")


class _File(io.BytesIO):
    """The bytes of a ZIP file. `ZipFile` reads the list of the parts at once, and this
    refuses one that is too long."""

    def read(self, size: int | None = -1, /) -> bytes:
        if size is None or not 0 <= size <= DIRECTORY:
            raise TooLarge(f"the list of its parts has over {DIRECTORY:,} bytes")
        return super().read(size)


class _Package:
    """The parts of a file of Office, which is a ZIP file with XML in it."""

    def __init__(self, data: bytes) -> None:
        self._zip = zipfile.ZipFile(_File(data))
        self._parts: dict[str, zipfile.ZipInfo] = {}
        for info in self._zip.infolist():
            # The standard does not distinguish the case. If two parts had one name, a
            # program could show another one than this reads.
            if self._parts.setdefault(info.filename.lower(), info) is not info:
                raise Damaged(f"it has two parts with the name {info.filename!r}")
        self._size = 0
        """How many bytes of XML were read."""
        self._elements = 0
        """How many elements these had."""

    def read(self) -> OfficeText | None:
        links = self._links("")
        main = next((to for kind, to in links.values() if kind == "officeDocument"), "")
        if not main.lower().endswith(".xml"):
            # An .xlsb has its text in another form.
            return None
        root = ""
        exact = _Exact("cells")
        sheets: list[tuple[str, str]] = []
        document = _Document()

        def start(name: str, attributes: dict[str, str]) -> None:
            nonlocal root
            if root == "document":
                document.start(name, attributes)
            elif name == "sheet":
                _check_names(attributes)
                sheets.append((attributes["name"], _link(attributes)))
                if len(sheets) > PARTS:
                    raise TooLarge(f"it has over {PARTS:,} sheets")
            elif name == "workbookPr" and _is_on(attributes.get("date1904", "0")):
                exact.note("dates from 1904")
            elif name in ("workbook", "document"):
                root = name

        self._parse(main, _MAIN, start, document.end, document.characters)
        if root == "document":
            if document.is_bound:
                document.exact.note("choices", document.choices.hexdigest())
                self._bound(document.exact, links, self._links(main))
            return document.exact.text()
        if root == "workbook":
            return self._workbook(exact, self._links(main), sheets)
        return None

    def _workbook(
        self,
        exact: _Exact,
        links: dict[str, tuple[str, str]],
        sheets: list[tuple[str, str]],
    ) -> OfficeText:
        styles, strings = _Styles(), _Strings()
        for kind, target in links.values():
            if kind == "styles":
                self._parse(target, _STYLES, styles.start)
            elif kind == "sharedStrings":
                self._parse(
                    target, _STRINGS, strings.start, strings.end, strings.characters
                )
        struck = styles.struck()
        for name, link in sheets:
            exact.note("sheet", name)
            sheet = _Sheet(exact, strings, struck)
            _, target = links[link]
            self._parse(target, _CELLS, sheet.start, sheet.end, sheet.characters)
            if not sheet.controls and not sheet.drawing:
                continue
            of_sheet = self._links(target)
            self._controls(exact, of_sheet, sheet.controls)
            if sheet.drawing:
                _, target = of_sheet[sheet.drawing]
                shapes = _Document()
                self._parse(
                    target, _SHAPES, shapes.start, shapes.end, shapes.characters
                )
                exact.add_box(shapes.exact)
        return exact.text()

    def _controls(
        self,
        exact: _Exact,
        links: dict[str, tuple[str, str]],
        controls: dict[str, str],
    ) -> None:
        """Add the answers in the form controls of a sheet. Each one has a part."""
        for link, name in controls.items():
            kind, target = links[link]
            if kind != "ctrlProp":
                raise Unsupported("it has an ActiveX control, which only Excel reads")
            self._parse(target, _CONTROL, partial(_add_answer, exact, name))

    def _bound(
        self,
        exact: _Exact,
        links: dict[str, tuple[str, str]],
        of_document: dict[str, tuple[str, str]],
    ) -> None:
        """Add what the content controls of a document can show. If one is bound to a
        part with data or to a property of the file, Word shows what is there now, and
        not the text that was saved in the document.

        This adds all of these, and not only what a control names. So two files that
        look the same can differ here.
        """
        properties = _Properties()
        for kind, target in links.values():
            if kind in _PROPERTY_PARTS and self._has(target):
                self._parse(
                    target,
                    _PROPERTY,
                    properties.start,
                    properties.end,
                    properties.characters,
                )
        for name, digest in sorted(properties.found.items()):
            exact.note("property", name, digest)
        data = []
        for kind, target in of_document.values():
            if kind == "customXml" and self._has(target):
                content = hashlib.sha256()
                for chunk in self._chunks(target):
                    content.update(chunk)
                data.append((content.hexdigest(), self._id(target)))
        # Programs can write the parts in another order.
        for one in sorted(data):
            exact.note("data", *one)

    def _id(self, part: str) -> str:
        """Return the digest of the id by which a content control names a part with
        data. Another part has the id, and could have many long ones."""
        digest = hashlib.sha256()

        def start(_: str, attributes: dict[str, str]) -> None:
            digest.update(_line(*attributes.values()))

        for kind, target in self._links(part).values():
            if kind == "customXmlProps" and self._has(target):
                self._parse(target, _DATA, start)
        return digest.hexdigest()

    def _has(self, part: str) -> bool:
        return part.lower() in self._parts

    def _links(self, part: str) -> dict[str, tuple[str, str]]:
        """Return what a part names by each id: the last word of the type, and the name
        of the other part. "" is the file as a whole."""
        folder = dirname(part)
        links: dict[str, tuple[str, str]] = {}

        def start(_: str, attributes: dict[str, str]) -> None:
            if attributes.get("TargetMode") == "External":
                return
            _check_names(attributes)
            # A target that starts with / is a path from the top of the file.
            target = normpath(join("/", folder, attributes["Target"])).lstrip("/")
            kind = attributes["Type"].rpartition("/")[2]
            links[attributes["Id"]] = kind, target
            if len(links) > PARTS:
                raise TooLarge(f"a part names over {PARTS:,} other parts")

        name = join(folder, "_rels", f"{part.rpartition('/')[2]}.rels")
        # A part that names no other one does not need this.
        if self._has(name):
            self._parse(name, _RELATIONSHIP, start)
        return links

    def _parse(
        self,
        part: str,
        names: dict[str, str],
        start: Callable[[str, dict[str, str]], None],
        end: Callable[[str], None] | None = None,
        characters: Callable[[str], None] | None = None,
    ) -> None:
        """Read a part, and call start and end with the elements that names has."""
        level = 0

        def started(tag: str, attributes: dict[str, str]) -> None:
            nonlocal level
            level += 1
            if level > LEVELS:
                raise TooLarge(f"its elements have over {LEVELS} levels")
            self._elements += 1
            if self._elements > ELEMENTS:
                raise TooLarge(f"it has over {ELEMENTS:,} elements")
            if name := names.get(tag):
                start(name, attributes)

        def ended(tag: str) -> None:
            nonlocal level
            level -= 1
            if end and (name := names.get(tag)):
                end(name)

        def refuse(*_: object) -> None:
            raise Damaged("it has a DOCTYPE")

        def named(_: str | None, space: str | None) -> None:
            if space and len(space.encode()) > SPACE:
                raise TooLarge(f"a namespace has a name of over {SPACE} bytes")

        known: dict[str, str] = {}
        parser = expat.ParserCreate(namespace_separator="}", intern=known)
        parser.buffer_text = True
        parser.StartElementHandler = started
        parser.EndElementHandler = ended
        parser.CharacterDataHandler = characters
        parser.StartDoctypeDeclHandler = refuse
        parser.StartNamespaceDeclHandler = named
        size = 0
        for chunk in self._chunks(part):
            size += len(chunk)
            parser.Parse(chunk)
            if len(known) > NAMES:
                raise TooLarge(f"a part has over {NAMES:,} different names")
            if size - parser.CurrentByteIndex > TAG:
                raise TooLarge(f"a tag has over {TAG:,} bytes")
        parser.Parse(b"", True)

    def _chunks(self, part: str) -> Iterator[bytes]:
        """Yield the bytes of a part, and count them."""
        info = self._parts.get(part.lower())
        if info is None:
            raise Damaged(f"it has no part {part!r}")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise Damaged(f"its part {part!r} is compressed as no Office does it")
        # Compressed bytes take time too, and any number of them can give none.
        counted = max(_PART, info.compress_size)
        self._count(counted)
        size = 0
        with self._zip.open(info) as file:
            while chunk := file.read(_CHUNK):
                size += len(chunk)
                if size > counted:
                    self._count(size - counted)
                    counted = size
                yield chunk

    def _count(self, size: int) -> None:
        self._size += size
        if self._size > XML_BYTES:
            raise TooLarge(f"it has over {XML_BYTES:,} bytes of XML")


class _Properties:
    """Reads the properties of a file, such as its title."""

    def __init__(self) -> None:
        self.found: dict[str, str] = {}
        """The digest of each one, because a text can be long."""
        self._text = _Runs()

    def start(self, _name: str, _attributes: dict[str, str]) -> None:
        self._text.clear()

    def end(self, name: str) -> None:
        # Some programs save an empty one, and some leave it out.
        if text := self._text.text():
            self.found[name] = hashlib.sha256(text.encode()).hexdigest()
        # Otherwise, a text in 100 elements would be read 100 times.
        self._text.clear()

    def characters(self, data: str) -> None:
        self._text.add(data)


class _Styles:
    """Finds the formats of cells that strike out the text."""

    def __init__(self) -> None:
        self._list = ""
        """The last list of these two that began. Its elements stand in other lists too,
        which come after `fonts` or after `cellXfs` and have only those of the other."""
        self._fonts: list[bool] = []
        """Whether each font strikes out the text."""
        self._formats: list[int] = []
        """The number of the font of each format of cells."""

    def start(self, name: str, attributes: dict[str, str]) -> None:
        if name in ("fonts", "cellXfs"):
            self._list = name
        elif self._list == "fonts":
            if name == "font":
                self._fonts.append(False)
            elif name == "strike":
                self._fonts[-1] = _is_on(attributes.get("val"))
        elif self._list == "cellXfs" and name == "xf":
            self._formats.append(int(attributes.get("fontId") or 0))
            if len(self._formats) > FORMATS:
                raise TooLarge(f"its cells have over {FORMATS:,} formats")

    def struck(self) -> frozenset[str]:
        """Return the numbers of these formats, as a cell has them."""
        fonts = {number for number, is_struck in enumerate(self._fonts) if is_struck}
        return frozenset(
            str(number) for number, font in enumerate(self._formats) if font in fonts
        )


class _Strings:
    """The texts that the cells of a workbook share."""

    def __init__(self) -> None:
        self.found: list[str] = []
        self.formats: dict[int, _Formats] = {}
        """The formats in some of them, by their numbers."""
        self._characters = 0
        self._count = 0
        """How many formats there are."""
        self._runs = _Runs()
        self._is_text = False
        self._readings = 0
        """How many elements with a reading are open."""

    def start(self, name: str, attributes: dict[str, str]) -> None:
        if name == "si":
            self._runs.clear()
        elif name == "rPr":
            self._runs.format()
        elif name == "strike":
            self._runs.strike(attributes.get("val"))
        elif name == "rPh":
            self._readings += 1
        elif name == "t":
            self._is_text = not self._readings

    def end(self, name: str) -> None:
        if name == "t":
            self._is_text = False
        elif name == "r":
            self._runs.end_run()
        elif name == "rPh":
            self._readings -= 1
        elif name == "si":
            text = self._runs.text()
            if formats := self._runs.formats:
                self.formats[len(self.found)] = formats
            self.found.append(text)
            self._characters += len(text)
            self._count += len(formats)
            if len(self.found) > ITEMS:
                raise TooLarge(f"its cells share over {ITEMS:,} texts")
            if self._characters > CHARACTERS:
                raise TooLarge(f"its shared texts have over {CHARACTERS:,} characters")
            if self._count > FORMATS:
                raise TooLarge(f"its shared texts have over {FORMATS:,} formats")

    def characters(self, data: str) -> None:
        if self._is_text:
            self._runs.add(data)


class _Sheet:
    """Reads the cells of one sheet."""

    def __init__(
        self, exact: _Exact, strings: _Strings, struck: frozenset[str]
    ) -> None:
        self.controls: dict[str, str] = {}
        """The name of each control by the id of its part."""
        self.drawing = ""
        """The id of the part with the shapes."""
        self._exact = exact
        self._strings = strings
        self._struck = struck
        """The numbers of the formats that strike out a cell."""
        self._row = 0
        self._place = ""
        """The last place in the row that the file says, such as `B7`."""
        self._after = 0
        """How many cells after that one this cell is."""
        self._is_struck = False
        self._type = ""
        self._value = _Runs()
        self._formula = _Runs()
        self._is_saved = False
        """Whether the cell has an element for its value, which can be empty."""
        self._into: _Runs | None = None
        """Where the characters go that come next."""
        self._readings = 0

    def start(self, name: str, attributes: dict[str, str]) -> None:
        if name == "c":
            self._after += 1
            if place := attributes.get("r"):
                self._place, self._after = place, 0
            self._is_struck = attributes.get("s", "0") in self._struck
            self._type = attributes.get("t", "n")
            self._value.clear()
            self._formula.clear()
            self._is_saved = False
        elif name == "v":
            self._into = self._value
            self._is_saved = True
        elif name == "f":
            self._into = self._formula
            # Cells with the same formula can have only the number of the first one.
            if number := attributes.get("si"):
                self._formula.add(f"#{number} ")
        elif name == "row":
            self._row = int(attributes.get("r") or self._row + 1)
            if not 0 < self._row <= ROWS:
                raise Damaged("it has a row with a number that Excel does not have")
            self._place, self._after = "", 0
        elif name == "rPh":
            self._readings += 1
        elif name == "rPr":
            self._value.format()
        elif name == "strike":
            self._value.strike(attributes.get("val"))
        elif name == "control":
            _check_names(attributes)
            self.controls[_link(attributes)] = attributes.get("name", "")
            if len(self.controls) > PARTS:
                raise TooLarge(f"a sheet has over {PARTS:,} controls")
        elif name == "drawing":
            _check_names(attributes)
            self.drawing = _link(attributes)
        elif name == "t" and not self._readings:
            self._into = self._value

    def end(self, name: str) -> None:
        if name == "c":
            self._add()
        elif name == "rPh":
            self._readings -= 1
        elif name == "r":
            self._value.end_run()
        else:
            self._into = None

    def characters(self, data: str) -> None:
        if self._into is not None:
            self._into.add(data)

    def _get_place(self) -> str:
        """Return the place of the cell, also if the file does not say it."""
        if not self._after:
            return self._place
        number, row = 0, str(self._row)
        if self._place:
            match = _PLACE.fullmatch(self._place)
            if match is None:
                raise Damaged(f"it has a cell with the place {self._place[:20]!r}")
            # The letters are a number with the digits A to Z, and without a zero.
            for letter in match[1]:
                number = number * 26 + ord(letter) - 64
            row = match[2]
        number, letters = number + self._after, ""
        while number:
            number, digit = divmod(number - 1, 26)
            letters = chr(65 + digit) + letters
        return f"{letters}{row}"

    def _add(self) -> None:
        value, formats = self._value.text(), self._value.formats
        kind = _KINDS.get(self._type, self._type)
        if self._type == "s" and value:
            if not (value.isascii() and value.isdigit()):
                raise Damaged(f"a cell has the text with the number {value[:20]!r}")
            number = int(value)
            value = self._strings.found[number]
            formats = self._strings.formats.get(number, [])
        elif self._type == "n" and value:
            value = _number(value)
        elif self._type == "b":
            value = {"0": "FALSE", "1": "TRUE"}.get(value, value)
        # An empty text can be the value of a formula. Any other empty value was not
        # saved, as in a file that no Excel has opened.
        is_empty_text = self._type == "str" and self._is_saved
        if not value and not is_empty_text:
            value, kind = self._formula.text(), "formula"
        if value:
            struck = _struck(formats, len(value), self._is_struck)
            self._exact.add(value, "cell", self._get_place(), kind, *struck)


class _Document:
    """Reads the paragraphs of a document, or the shapes of one sheet: a document that
    has only text boxes."""

    def __init__(self) -> None:
        self.exact = _Exact("paragraphs")
        self.is_bound = False
        """Whether a content control shows data of another part of the file."""
        self.choices = hashlib.sha256()
        """The choices of the lists in content controls. The data can have only the
        value of one, and Word shows the text that the list has for it."""
        self._into: _Lines = self.exact
        """Where the next paragraph goes: the text box that is open, or the document."""
        self._text = _Runs()
        self._is_text = False
        self._runs = 0
        """How many runs are open: a tab outside a run only sets a position."""
        self._outer: list[tuple[_Lines, _Runs, int]] = []
        """The last three from around each text box that is open. A text box stands in a
        run of a paragraph, which goes on after it."""
        self._hidden = 0
        """How many elements are open that do not count."""
        self._field: dict[str, str | None] = {}
        """What the last form field says of its answer."""
        self._entries: list[str] = []
        """The answers that a list in a form has."""

    def start(self, name: str, attributes: dict[str, str]) -> None:
        if name in _HIDDEN:
            self._hidden += 1
        elif self._hidden:
            return
        elif name == "t":
            self._is_text = True
        elif name in ("r", "fld"):
            self._runs += 1
        elif name == "box":
            self._outer.append((self._into, self._text, self._runs))
            self._into, self._text, self._runs = _Lines(), _Runs(self._text), 0
        elif name in _SIGNS:
            # In a shape, a new line is no part of a run.
            if self._runs or name == "br":
                self._text.add(_SIGNS[name])
        elif name in ("tbl", "tr", "tc"):
            self._into.note(name)
        elif name in _SPANS:
            value = _get(attributes, "val") or "continue"
            if value != _SPANS[name]:
                self._into.note(name, value)
        elif name in ("altChunk", "subDoc"):
            raise Unsupported("it has the text of another file, which only Word reads")
        elif name == "control":
            raise Unsupported("it has an ActiveX control, which only Word reads")
        elif name == "dataBinding":
            self.is_bound = True
            # What it shows: where the value is, and in which part. The element of Word
            # 2013 has attributes of the older one.
            binding = {key.rpartition("}")[2]: one for key, one in attributes.items()}
            self._into.note("bound", *(binding.get(one, "") for one in _BINDING))
        elif name == "listItem":
            value = _get(attributes, "value") or ""
            self.choices.update(_line(value, _get(attributes, "displayText") or value))
        elif name in ("checkBox", "ddList"):
            self._field, self._entries = {}, []
        elif name in ("checked", "default", "result"):
            self._field[name] = _get(attributes, "val")
        elif name == "listEntry":
            self._entries.append(_get(attributes, "val") or "")
        elif name in ("strike", "dstrike"):
            if self._runs:
                self._text.strike(_get(attributes, "val"))
        elif name == "rPr":
            # The format of a run in a shape. An equation has some that are of no run.
            if self._runs and attributes.get("strike", "noStrike") != "noStrike":
                self._text.strike(None)
        elif name == "sym":
            # A character of a font such as Wingdings, by its number there.
            font, number = _get(attributes, "font"), _get(attributes, "char") or ""
            self._text.add(f"[{font} {number.upper()}]")

    def end(self, name: str) -> None:
        if name in _HIDDEN:
            self._hidden -= 1
        elif self._hidden:
            return
        elif name == "t":
            self._is_text = False
        elif name in ("r", "fld"):
            self._runs -= 1
            self._text.end_run()
        elif name == "p":
            self._into.add_paragraph(self._text)
        elif name == "box":
            box = self._into
            self._into, self._text, self._runs = self._outer.pop()
            self._into.add_box(box)
        elif name == "tbl":
            # Otherwise the next paragraph could be one of the last cell.
            self._into.note("end of the table")
        elif name == "checkBox":
            is_on = _is_on(self._field.get("checked", self._field.get("default", "0")))
            self._text.add("\u2612" if is_on else "\u2610")
        elif name == "ddList":
            number = int(self._field.get("result", self._field.get("default")) or 0)
            self._text.add("".join(self._entries[number : number + 1]))

    def characters(self, data: str) -> None:
        if self._is_text:
            self._text.add(data)


_SIGNS = {
    "tab": "\t",
    "ptab": "\t",
    "noBreakHyphen": "\u2011",
    "br": "\n",
    "cr": "\n",
}
"""The elements of a document that stand for a character."""


def _link(attributes: Mapping[str, str]) -> str:
    """Return the id of the part that an element of a workbook names."""
    ids = [attributes.get(f"{space}}}id") for space in _LINK]
    return ids[0] or ids[1] or ""


def _line(*texts: str) -> bytes:
    """Return texts as one line. Each one has its length before it, so two lists of
    texts never give the same lines."""
    line = "".join([f"{len(text)}:{text}" for text in texts])
    return f"{line}\n".encode()


def _get(attributes: Mapping[str, str], name: str) -> str | None:
    """Return an attribute of an element of a document."""
    return next(
        (
            attributes[key]
            for space in _WORD
            if (key := f"{space}}}{name}") in attributes
        ),
        None,
    )
