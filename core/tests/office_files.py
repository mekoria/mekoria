"""Writes .xlsx and .docx files for the tests, from their XML or from values."""

import io
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from xml.sax.saxutils import escape, quoteattr

PACKAGE = "http://schemas.openxmlformats.org/package/2006/relationships"
MATH = "http://schemas.openxmlformats.org/officeDocument/2006/math"
COMPATIBILITY = "http://schemas.openxmlformats.org/markup-compatibility/2006"
EXCEL, WORD, LINK = (
    "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
)
DRAWING, SHEET_DRAWING = (
    "http://schemas.openxmlformats.org/drawingml/2006/main",
    "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing",
)
STRICT = {
    DRAWING: "http://purl.oclc.org/ooxml/drawingml/main",
    SHEET_DRAWING: "http://purl.oclc.org/ooxml/drawingml/spreadsheetDrawing",
    EXCEL: "http://purl.oclc.org/ooxml/spreadsheetml/main",
    WORD: "http://purl.oclc.org/ooxml/wordprocessingml/main",
    LINK: "http://purl.oclc.org/ooxml/officeDocument/relationships",
}

type Parts = dict[str, str | bytes]


def pack(parts: Mapping[str, str | bytes], method: int = zipfile.ZIP_DEFLATED) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as file:
        for name, body in parts.items():
            # Without the time of now, so that the same parts give the same bytes.
            file.writestr(zipfile.ZipInfo(name), body, method)
    return out.getvalue()


def links(*rows: tuple[str, str, str]) -> str:
    """The part that names others, from the id, the type and the target of each."""
    items = [
        f'<Relationship Id="{id}" Type="{LINK}/{type}" Target="{target}"/>'
        for id, type, target in rows
    ]
    return f'<Relationships xmlns="{PACKAGE}">{"".join(items)}</Relationships>'


def book(sheets: str | Mapping[str, str], strings: Iterable[str] = ()) -> Parts:
    """The parts of a workbook, from the XML of its rows and of its shared texts."""
    if isinstance(sheets, str):
        sheets = {"Sheet1": sheets}
    names = "".join(
        f'<sheet name={quoteattr(name)} sheetId="{number}" r:id="r{number}"/>'
        for number, name in enumerate(sheets, 1)
    )
    items = "".join(f"<si>{one}</si>" for one in strings)
    return {
        "_rels/.rels": links(("a", "officeDocument", "xl/workbook.xml")),
        "xl/workbook.xml": f'<workbook xmlns="{EXCEL}" xmlns:r="{LINK}">'
        f"<sheets>{names}</sheets></workbook>",
        "xl/_rels/workbook.xml.rels": links(
            ("s", "sharedStrings", "sharedStrings.xml"),
            *(
                (f"r{number}", "worksheet", f"worksheets/sheet{number}.xml")
                for number in range(1, len(sheets) + 1)
            ),
        ),
        "xl/sharedStrings.xml": f'<sst xmlns="{EXCEL}">{items}</sst>',
        **{
            f"xl/worksheets/sheet{number}.xml": f'<worksheet xmlns="{EXCEL}">'
            f"<sheetData>{rows}</sheetData></worksheet>"
            for number, rows in enumerate(sheets.values(), 1)
        },
    }


def paper(body: str) -> Parts:
    """The parts of a document, from the XML of its body."""
    spaces = f'xmlns:w="{WORD}" xmlns:m="{MATH}" xmlns:mc="{COMPATIBILITY}"'
    return {
        "_rels/.rels": links(("a", "officeDocument", "word/document.xml")),
        "word/document.xml": f"<w:document {spaces}><w:body>{body}</w:body>"
        "</w:document>",
    }


def strict(parts: Parts) -> Parts:
    """The same file as Office writes it in the strict form of the standard."""
    changed: Parts = {}
    for name, body in parts.items():
        assert isinstance(body, str)
        for old, new in STRICT.items():
            body = body.replace(old, new)
        changed[name] = body
    return changed


def xlsx(rows: Sequence[Sequence[str | float | None]], sheet: str = "Sheet1") -> bytes:
    """A workbook with one sheet, from the values of its cells."""
    strings: list[str] = []
    xml = []
    for number, row in enumerate(rows, 1):
        cells = []
        for column, value in enumerate(row):
            place = f"{chr(65 + column)}{number}"
            if isinstance(value, str):
                cells.append(f'<c r="{place}" t="s"><v>{len(strings)}</v></c>')
                strings.append(f"<t>{escape(value)}</t>")
            elif value is not None:
                cells.append(f'<c r="{place}"><v>{value}</v></c>')
        xml.append(f'<row r="{number}">{"".join(cells)}</row>')
    return pack(book({sheet: "".join(xml)}, strings))


def docx(paragraphs: Iterable[str]) -> bytes:
    """A document, from the texts of its paragraphs."""
    return pack(
        paper(
            "".join(
                f"<w:p><w:r><w:t>{escape(one)}</w:t></w:r></w:p>" for one in paragraphs
            )
        )
    )
