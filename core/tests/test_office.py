"""The text of an .xlsx or a .docx, and files that are made to hurt."""

import io
import warnings
import zipfile
import zlib
from collections.abc import Callable

import pytest
from office_files import (
    COMPATIBILITY,
    DRAWING,
    EXCEL,
    LINK,
    MATH,
    SHEET_DRAWING,
    STRICT,
    book,
    docx,
    links,
    pack,
    paper,
    strict,
    xlsx,
)

from mekoria_core import office
from mekoria_core.office import (
    Damaged,
    OfficeText,
    TooLarge,
    Unsupported,
    read_office,
)


def read(parts: dict | bytes) -> OfficeText:
    text = read_office(parts if isinstance(parts, bytes) else pack(parts))
    assert text is not None
    return text


def cells(rows: str, strings: tuple[str, ...] = ()) -> OfficeText:
    return read(book(rows, strings))


def paragraphs(body: str) -> OfficeText:
    return read(paper(body))


def run(text: str) -> str:
    return f"<w:r><w:t>{text}</w:t></w:r>"


# Excel


def test_the_cells_of_a_workbook():
    rows = '<row r="1"><c r="A1" t="s"><v>1</v></c><c r="C1" s="4"><v>1200.5</v></c>'
    rows += '<c r="D1" s="4"/></row><row r="3"><c r="A3" t="s"><v>0</v></c></row>'
    text = cells(rows, ("<t>見積 書</t>", "<r><t>Ａ</t></r><r><rPr/><t>b</t></r>"))
    assert (text.kind, text.count) == ("cells", 3)
    # The pieces have no white space, and the forms of a character are one.
    assert text.pieces == {"見積書", "Ab", "1200.5"}


def test_programs_save_one_text_in_several_ways():
    shared = '<row r="1"><c r="A1" t="s"><v>1</v></c><c r="B1"><v>5</v></c></row>'
    ways = [
        cells(shared, ("<t>x</t>", "<t>a&amp;b</t>")),
        # With a style, a reading and empty cells, and in runs.
        cells(
            '<row r="1" ht="20"><c r="A1" s="7" t="s"><f>D1</f><v>0</v></c>'
            '<c r="B1" t="n"><f>2+3</f><v>5</v></c><c r="C1" s="1"/></row><row r="2"/>',
            (
                "<r><t>a</t></r><r><t>&amp;b</t></r>"
                '<rPh sb="0" eb="1"><t>エー</t></rPh><phoneticPr/>',
            ),
        ),
        cells(
            '<row><c t="inlineStr"><is><t>a&amp;b</t><rPh><t>エ</t></rPh></is></c>'
            "<c><v>5</v></c></row>"
        ),
        cells(
            '<row r="1"><c r="A1" t="str"><v>a&amp;b</v></c><c><v>5</v></c></row>',
        ),
        read(strict(book(shared, ("<t>x</t>", "<t>a&amp;b</t>")))),
    ]
    assert len({text.digest for text in ways}) == 1
    assert {text.count for text in ways} == {2}


@pytest.mark.parametrize(
    "other",
    [
        # Two values change places, one moves, one is a number, and one is new.
        xlsx([["a", "10²"], ["b", 1]]),
        xlsx([["b", "10²"], [None, "a", 1]]),
        xlsx([["b", "10²"], ["a", "1"]]),
        xlsx([["b", "10²"], ["a", 1], ["a"]]),
        # The pieces do not know a small digit.
        xlsx([["b", "102"], ["a", 1]]),
        xlsx([["b", "10²"], ["a", 1]], sheet="Sheet2"),
    ],
)
def test_texts_that_are_not_equal(other):
    text = read(xlsx([["b", "10²"], ["a", 1]]))
    assert read(other).pieces == text.pieces == {"a", "b", "102", "1"}
    assert read(other).digest != text.digest


def test_a_value_that_looks_like_two_cells():
    one, two = read(xlsx([["a\ncellA2textb"]])), read(xlsx([["a"], ["b"]]))
    assert (one.count, two.count) == (1, 2) and one.digest != two.digest


def test_a_reading_ends_before_the_next_cell():
    inline = "<c t='inlineStr'><is>%s</is></c>"
    first = inline % "<t>見</t><rPh><t>ミ</t></rPh><r><t>積</t></r>"
    text = cells(f"<row>{first}{inline % '<t>b</t>'}</row>")
    assert text.digest == read(xlsx([["見積", "b"]])).digest


def test_the_order_of_the_sheets_is_that_of_the_workbook():
    one, two = ('<row r="1"><c r="A1"><v>1</v></c></row>', "")
    files = [
        book({"a": one, "b": two}),
        book({"b": two, "a": one}),
        book({"a": two, "b": one}),
        book({"a": one}),
    ]
    assert len({read(file).digest for file in files}) == 4
    # The names of the parts do not matter.
    other = book({"a": one, "b": two})
    first, second = (f"xl/worksheets/sheet{number}.xml" for number in "12")
    other[first], other[second] = other[second], other[first]
    other["xl/_rels/workbook.xml.rels"] = links(
        ("r1", "worksheet", "/xl/worksheets/sheet2.xml"),
        ("r2", "worksheet", "Worksheets/Sheet1.xml"),
    )
    assert read(other).digest == read(files[0]).digest
    other["xl/_rels/workbook.xml.rels"] = links(
        ("r1", "worksheet", "../xl/./worksheets/sheet2.xml"),
        ("r2", "worksheet", "worksheets/../worksheets/sheet1.xml"),
    )
    assert read(other).digest == read(files[0]).digest


@pytest.mark.parametrize(
    ("cell", "piece"),
    [
        ("<c><f>SUM(A2:A9)</f><v>12</v></c>", "12"),
        # As openpyxl writes it, which computes nothing.
        ("<c><f>SUM(A2:A9)</f><v></v></c>", "SUM(A2:A9)"),
        ("<c><f>SUM(A2:A9)</f></c>", "SUM(A2:A9)"),
        # The formula of another cell counts for this one too.
        ('<c><f t="shared" si="3"/></c>', "#3"),
        # The formula gave an empty text, as in a form that is not filled in.
        ('<c t="str"><f>IF(A2="","",1)</f><v></v></c>', None),
        ('<c t="str"><f>A2&amp;"x"</f></c>', 'A2&"x"'),
        ('<c t="b"><v>1</v></c>', "TRUE"),
        ('<c t="b"><f>A2=A3</f><v>0</v></c>', "FALSE"),
        ('<c t="e"><f>1/0</f><v>#DIV/0!</v></c>', "#DIV/0!"),
        ('<c s="3"/>', None),
        ('<c t="s"/>', None),
    ],
)
def test_the_value_of_a_cell(cell, piece):
    text = cells(f'<row r="1"><c r="A1"><v>7</v></c>{cell}</row>')
    assert text.pieces == {"7"} | ({piece} if piece else set())
    assert text.count == len(text.pieces)


@pytest.mark.parametrize(
    ("piece", "ways"),
    [
        # Apache POI, and Excel after it has opened that file.
        ("5", ("5.0", "5", "5.000", "5E0")),
        ("-120000", ("-120000.0", "-120000", "-1.2E5")),
        ("1.1", ("1.1", "1.1000000000000001")),
        ("1e-05", ("1E-05", "1.0000000000000001E-5", "0.00001")),
        ("0", ("0", "-0", "0.0", "-0.0E1")),
        # What is no number stays as it is. Python takes the last one for a number.
        ("1E999", ("1E999",)),
        ("nan", ("nan",)),
        ("5,0", ("5,0",)),
        ("5_0", ("5_0",)),
    ],
)
def test_the_ways_to_save_a_number(piece, ways):
    texts = [cells(f"<row><c><v>{one}</v></c></row>") for one in ways]
    assert {text.pieces for text in texts} == {frozenset([piece])}
    assert len({text.digest for text in texts}) == 1


def test_numbers_that_are_not_equal():
    five, next_one = (
        cells(f"<row><c><v>{one}</v></c></row>") for one in ("5", "5.000000000000001")
    )
    assert five.digest != next_one.digest
    text = cells("<row><c t='str'><v>5.0</v></c></row>")
    assert text.pieces == {"5.0"} and text.digest != five.digest
    # Excel has no numbers with wide digits.
    wide = cells("<row><c><v>５</v></c></row>")
    assert wide.pieces == {"5"} and wide.digest != five.digest


def test_dates_that_count_from_another_year():
    """The number 46000 is a day in 2025, or one in 2029."""
    parts = book("<row><c s='1'><v>46000</v></c></row>")

    def dated(attribute: str) -> bytes | None:
        body = parts["xl/workbook.xml"].replace(
            "<sheets>", f"<workbookPr {attribute}/><sheets>"
        )
        return read(parts | {"xl/workbook.xml": body}).digest

    assert dated("date1904='1'") == dated("date1904='true'") != read(parts).digest
    assert dated("") == dated("date1904='0'") == read(parts).digest


def test_a_formula_is_not_the_text_that_looks_like_it():
    formula = cells("<row><c><f>A2</f></c></row>")
    text = cells('<row><c t="str"><v>A2</v></c></row>')
    assert formula.pieces == text.pieces and formula.digest != text.digest


@pytest.mark.parametrize(
    ("before", "after"),
    [("A7", "B7"), ("Z1", "AA1"), ("AZ12", "BA12"), ("ZZ1", "AAA1"), ("ABZ1", "ACA1")],
)
def test_a_cell_without_a_place_is_the_next_one(before, after):
    row = f'<row><c r="{before}"/>%s</row>'
    assert (
        cells(row % "<c><v>1</v></c>").digest
        == cells(row % f'<c r="{after}"><v>1</v></c>').digest
    )
    one = "<c><v>1</v></c>"
    assert (
        cells(f'<row r="4"/><row>{one}{one}</row><row>{one}</row>').digest
        == cells(
            '<row><c r="A5"><v>1</v></c><c r="B5"><v>1</v></c><c r="A6"><v>1</v></c>'
            "</row>"
        ).digest
    )
    # A place in the row before does not count for the next row.
    assert (
        cells(f'<row r="2"><c r="B2"/></row><row>{one}</row>').digest
        == cells('<row><c r="A3"><v>1</v></c></row>').digest
    )


def test_elements_with_the_same_names_that_are_no_cells():
    other = '<x:c xmlns:x="https://example.com/"><x:v>9</x:v></x:c>'
    text = cells(f'<row><c r="A1"><v>1</v>{other}</c></row>{other}')
    assert text.pieces == {"1"}
    assert text.digest == cells('<row><c r="A1"><v>1</v></c></row>').digest


def attach(parts: dict, part: str, kind: str, target: str, body: str) -> dict:
    """Add a part, and the relationship by which another part names it."""
    folder, _, name = part.rpartition("/")
    rels = f"{folder}/_rels/{name}.rels"
    row = links((target, kind, target)).partition(">")[2]
    before = parts.get(rels, links()).removesuffix("</Relationships>")
    return parts | {rels: before + row, f"{folder}/{target}": body}


CONTROL = "http://schemas.microsoft.com/office/spreadsheetml/2009/9/main"


def form(*controls: tuple[str, str], kind: str = "ctrlProp") -> dict:
    """A workbook with form controls as Excel saves them, from their names and what
    their parts say."""
    parts = book("<row><c><v>1</v></c></row>")
    sheet = "xl/worksheets/sheet1.xml"
    items = ""
    for number, (name, attributes) in enumerate(controls):
        body = f"<formControlPr xmlns='{CONTROL}' {attributes}/>"
        parts = attach(parts, sheet, kind, f"c{number}.xml", body)
        items += (
            "<mc:AlternateContent><mc:Choice Requires='x14'>"
            f"<control shapeId='{number}' r:id='c{number}.xml' name='{name}'>"
            "<controlPr/></control></mc:Choice></mc:AlternateContent>"
        )
    spaces = f"xmlns:r='{LINK}' xmlns:mc='{COMPATIBILITY}'"
    end = f"<controls {spaces}>{items}</controls></worksheet>"
    return parts | {sheet: str(parts[sheet]).replace("</worksheet>", end)}


@pytest.mark.parametrize(
    ("control", "answers"),
    [
        ("CheckBox", ("", "checked='Checked'", "checked='Mixed'")),
        ("Radio", ("", "checked='Checked'")),
        ("Drop", ("", "sel='1'", "sel='2'")),
        ("List", ("", "sel='1'", "multiSel='1, 3'", "multiSel='1, 2'")),
        ("Scroll", ("", "val='5'")),
        ("Spin", ("", "val='5'")),
    ],
)
def test_the_answer_in_a_form_control(control, answers):
    texts = [
        read(
            form(
                ("前", "objectType='CheckBox'"), ("後", f"objectType='{control}' {one}")
            )
        )
        for one in answers
    ]
    assert len({text.digest for text in texts}) == len(answers)
    # The answers are also in the pieces, because a form can have no others.
    assert len({text.pieces for text in texts}) == len(answers)
    assert {text.count for text in texts} == {3}


def test_how_a_program_saves_a_form_control():
    said = form(("a", "objectType='CheckBox' checked='Unchecked' lockText='1'"))
    assert read(said) == read(form(("a", "objectType='CheckBox'")))
    assert read(said).pieces == {"1", "a:Unchecked"}
    # Which of two boxes has the tick, and what kind of control it is.
    first = form(("a", "objectType='CheckBox' checked='Checked'"), ("b", BOX))
    second = form(("a", BOX), ("b", "objectType='CheckBox' checked='Checked'"))
    assert read(first).digest != read(second).digest
    radio = form(("a", "objectType='Radio'"))
    assert read(radio).digest != read(said).digest
    # A button has no answer.
    assert read(form(("a", "objectType='Button' val='1'"))) == read(form())


@pytest.mark.parametrize(
    ("control", "usual"),
    [
        *(("CheckBox", "checked='Unchecked'"), ("Radio", "checked='Unchecked'")),
        *(("Drop", "sel='0'"), ("List", "sel='0'")),
        *(("Scroll", "val='0'"), ("Spin", "val='0'")),
    ],
)
def test_an_answer_that_a_program_need_not_save(control, usual):
    kind = f"objectType='{control}'"
    assert read(form(("a", kind))) == read(form(("a", f"{kind} {usual}")))


def test_the_items_of_a_list_in_a_form():
    """The answer is only the number of one of them."""
    drop = "objectType='Drop' sel='2'"

    def listed(*items: str) -> bytes | None:
        parts = form(("a", drop))
        name = "xl/worksheets/c0.xml"
        xml = "".join(f"<item val='{one}'/>" for one in items)
        end = f"><itemLst>{xml}</itemLst></formControlPr>"
        return read(parts | {name: parts[name].replace("/>", end)}).digest

    texts = [listed("はい", "いいえ"), listed("いいえ", "はい"), listed("はいいいえ")]
    assert len(set(texts)) == 3
    assert listed() == read(form(("a", drop))).digest
    # They can also be in cells.
    one, two = (form(("a", f"{drop} fmlaRange='$A${n}:$A$9'")) for n in (1, 2))
    assert read(one).digest != read(two).digest


BOX = "objectType='CheckBox'"


def test_a_workbook_with_an_activex_control():
    """Its answer is in a part that is no XML."""
    with pytest.raises(Unsupported, match="ActiveX"):
        read_office(pack(form(("CheckBox1", ""), kind="control")))


def draw(parts: dict, shapes: str, sheet: int = 1) -> dict:
    """Add the part with the shapes of a sheet."""
    name, target = f"xl/worksheets/sheet{sheet}.xml", f"drawing{sheet}.xml"
    spaces = f"xmlns:d='{SHEET_DRAWING}' xmlns:a='{DRAWING}' xmlns:m='{MATH}'"
    body = f"<d:wsDr {spaces} xmlns:mc='{COMPATIBILITY}'>{shapes}</d:wsDr>"
    parts = attach(parts, name, "drawing", target, body)
    end = f"<drawing xmlns:r='{LINK}' r:id='{target}'/></worksheet>"
    return parts | {name: str(parts[name]).replace("</worksheet>", end)}


def shape(*lines: str) -> str:
    """A shape, from the XML of each paragraph in it."""
    body = "".join(f"<a:p><a:pPr/>{one}<a:endParaRPr/></a:p>" for one in lines)
    text = f"<d:txBody><a:bodyPr/>{body}</d:txBody>"
    return f"<d:twoCellAnchor><d:sp><d:spPr/>{text}</d:sp></d:twoCellAnchor>"


def line(text: str, form: str = "") -> str:
    return f"<a:r><a:rPr lang='ja-JP' {form}/><a:t>{text}</a:t></a:r>"


def drawn(*shapes: str) -> OfficeText:
    """The text of a workbook that has the value 1 and these shapes."""
    text = read(draw(book("<row><c><v>1</v></c></row>"), "".join(shapes)))
    assert (text.count, text.pieces) == (1, {"1"})
    return text


def test_the_text_in_a_shape():
    """In a form, the name of the applicant can be there."""
    x, y = line("x"), line("y")
    texts = [
        cells("<row><c><v>1</v></c></row>"),
        *(drawn(shape(x)), drawn(shape(y)), drawn(shape(x + y)), drawn(shape(x, y))),
        *(drawn(shape(x), shape(y)), drawn(shape(y), shape(x))),
        *(drawn(shape(f"{x}<a:br/>{y}")), drawn(shape(x + line(" ") + y))),
        drawn(shape(x), shape(line("y", "strike='sngStrike'"))),
        drawn(shape(line("x", "strike='sngStrike'")), shape(y)),
    ]
    assert len({text.digest for text in texts}) == len(texts)


def test_how_a_program_saves_the_text_in_a_shape():
    whole = drawn(shape(line("ab"), line("c", "strike='sngStrike'") + line("d")))
    equation = "<m:oMath><m:r><a:rPr/><m:t>b</m:t></m:r></m:oMath>"
    ways = [
        shape(line("a", "strike='noStrike'") + line("b"), "", line(" ")),
        shape(f"<a:fld type='TxLink'><a:rPr/><a:t>a</a:t></a:fld>{line('b')}"),
        shape(f"{line('a')}{equation}"),
        f"<d:grpSp>{shape(line('ab'))}</d:grpSp>",
        # As the text beside a check box.
        f"<mc:AlternateContent><mc:Choice Requires='a14'>{shape(line('ab'))}"
        f"</mc:Choice><mc:Fallback>{shape(line('x'))}</mc:Fallback>"
        "</mc:AlternateContent>",
    ]
    plain, next_one = drawn(shape(line("ab"))), shape(line("y"))
    assert {drawn(one).digest for one in ways} == {plain.digest}
    # What comes after it counts too.
    both = drawn(shape(line("ab")), next_one)
    assert {drawn(one, next_one).digest for one in ways} == {both.digest}
    last = line("c", "strike='dblStrike'") + line("d")
    assert drawn(shape(line("ab"), last)) == whole != plain
    parts = draw(book("<row><c><v>1</v></c></row>"), shape(line("ab")))
    assert read(strict(parts)) == plain


def test_a_shape_without_a_text():
    """Such as a line, a picture, or a box that nobody has written in."""
    others = ["", "<d:pic/>", shape(), shape(""), shape("", line("\u3000 "))]
    plain = cells("<row><c><v>1</v></c></row>")
    assert {drawn(one).digest for one in others} == {plain.digest}
    x = shape(line("x"))
    assert {drawn(x, one).digest for one in others} == {drawn(x).digest}
    # Nor does one count in the sheet before.
    row = "<row><c><v>1</v></c></row>"
    parts = draw(book({"a": row, "b": row}), x, 2)
    assert read(draw(parts, shape(""), 1)) == read(parts)


def test_which_of_some_shapes_has_the_text():
    """In a form, it can be the answer to the one or to the other question."""
    x, empty = shape(line("x")), shape("")
    texts = [drawn(x, empty), drawn(empty, x), drawn(empty, empty, x), drawn(x, x)]
    texts += [drawn(x, empty, x), drawn(empty, x, x)]
    assert len({text.digest for text in texts}) == len(texts)
    # Excel can leave out the place for the text. A picture never has one.
    alone = "<d:sp><d:spPr/></d:sp>"
    assert drawn(alone, x) == texts[1] and drawn(alone, empty, x) == texts[2]
    assert drawn("<d:pic/>", x) == drawn(x)


def test_what_is_struck_out_in_a_shape_ends_with_its_run():
    out = "strike='sngStrike'"
    a, b, b_out = line("a", out), line("b"), line("b", out)
    assert drawn(shape(a + b)) != drawn(shape(a + b_out))
    assert drawn(shape(a, b)) != drawn(shape(a, b_out))
    assert drawn(shape(a), shape(b)) != drawn(shape(a), shape(b_out))
    # A field is a run, and a new line has a format of its own.
    field = f"<a:fld><a:rPr {out}/><a:t>a</a:t></a:fld>"
    assert drawn(shape(field + b)) == drawn(shape(a + b))
    new_line = f"<a:br><a:rPr {out}/></a:br>"
    assert drawn(shape(new_line + b)) == drawn(shape("<a:br/>" + b))
    # So has the line of a fraction.
    of_line = f"<m:fPr><m:ctrlPr><a:rPr {out}/></m:ctrlPr></m:fPr>"
    one = "<m:num><m:r><m:t>1</m:t></m:r></m:num>"
    whole = drawn(shape(f"<m:oMath><m:f>{of_line}{one}</m:f></m:oMath>"))
    assert whole == drawn(shape(f"<m:oMath><m:f>{one}</m:f></m:oMath>"))


def test_the_sheet_that_a_shape_is_in():
    row = "<row><c><v>1</v></c></row>"
    parts = book({"a": row, "b": row})
    first, second = (read(draw(parts, shape(line("x")), sheet)) for sheet in (1, 2))
    assert first.pieces == second.pieces and first.digest != second.digest
    # A sheet can have controls too.
    box = form(("a", BOX))
    texts = [read(box), *(read(draw(box, shape(line(one)))) for one in "xy")]
    assert len({text.digest for text in texts}) == 3
    assert {text.pieces for text in texts} == {frozenset(["1", "a:Unchecked"])}


# Word


def test_the_paragraphs_of_a_document():
    text = paragraphs(
        f"<w:p>{run('第1条')}{run(' 目的')}</w:p><w:p/><w:p>{run('  ')}</w:p>"
        f"<w:sdt><w:sdtContent><w:p>{run('甲')}</w:p></w:sdtContent></w:sdt><w:sectPr/>"
    )
    assert (text.kind, text.count) == ("paragraphs", 2)
    assert text.pieces == {"第1条目的", "甲"}
    assert text.digest == read(docx(["第1条 目的", "甲"])).digest
    for other in (
        ["甲", "第1条 目的"],
        ["第1条目的", "甲"],
        ["第1条 目的", "甲", "甲"],
    ):
        assert read(docx(other)).pieces == text.pieces
        assert read(docx(other)).digest != text.digest
    equation = "<m:oMath><m:r><m:t>乙</m:t></m:r></m:oMath>"
    same = strict(paper(f"<w:p>{run('甲')}{equation}</w:p>"))
    assert read(same).digest == read(docx(["甲乙"])).digest


@pytest.mark.parametrize(
    "hidden",
    [
        f"<w:del>{run('x')}<w:r><w:tab/><w:delText>x</w:delText></w:r></w:del>",
        f"<w:moveFrom>{run('x')}</w:moveFrom>",
        f"<w:r><mc:AlternateContent><mc:Fallback>{run('x')}</mc:Fallback>"
        "</mc:AlternateContent></w:r>",
        "<w:r><w:instrText>PAGE</w:instrText></w:r>",
        "<w:pPr><w:tabs><w:tab w:val='left' w:pos='100'/></w:tabs></w:pPr>",
    ],
)
def test_what_does_not_count_in_a_document(hidden):
    text = paragraphs(f"<w:p>{run('a')}{hidden}{run('b')}</w:p>")
    assert text.digest == read(docx(["ab"])).digest


def test_the_reading_over_characters_does_not_count():
    ruby = f"<w:ruby><w:rt>{run('みつもり')}</w:rt><w:rubyBase>{run('見積')}"
    text = paragraphs(f"<w:p><w:r>{ruby}</w:rubyBase></w:ruby></w:r></w:p>")
    assert text.digest == read(docx(["見積"])).digest


@pytest.mark.parametrize(
    ("shown", "piece"),
    [
        (f"<w:ins>{run('x')}</w:ins>", "axb"),
        (f"<w:hyperlink>{run('x')}</w:hyperlink>", "axb"),
        ("<m:oMath><m:r><m:t>x</m:t></m:r></m:oMath>", "axb"),
        # A run in a run, as with a reading over it: the outer one goes on.
        (f"<w:r><w:ruby>{run('x')}</w:ruby><w:tab/><w:t>y</w:t></w:r>", "axyb"),
        # What is hidden in something hidden ends before it.
        (
            f"<w:del><w:r><w:txbxContent><w:p>{run('x')}</w:p></w:txbxContent></w:r>"
            f"{run('x')}</w:del>{run('y')}",
            "ayb",
        ),
        ("<w:r><w:noBreakHyphen/></w:r>", "a\u2010b"),
        ("<w:r><w:sym w:font='Wingdings' w:char='F0FE'/></w:r>", "a[WingdingsF0FE]b"),
        ("<w:r><w:sym w:font='Wingdings' w:char='f0fe'/></w:r>", "a[WingdingsF0FE]b"),
        ("<w:r><w:tab/></w:r>", "ab"),
        ("<w:r><w:ptab/></w:r>", "ab"),
        ("<w:r><w:br/></w:r>", "ab"),
        ("<w:r><w:cr/></w:r>", "ab"),
    ],
)
def test_what_counts_in_a_document(shown, piece):
    text = paragraphs(f"<w:p>{run('a')}{shown}{run('b')}</w:p>")
    assert (text.count, text.pieces) == (1, {piece})
    assert text.digest != read(docx(["ab"])).digest


def test_a_tab_is_not_a_new_line():
    tab, line = (
        paragraphs(f"<w:p>{run('a')}<w:r><w:{one}/></w:r></w:p>")
        for one in ("tab", "br")
    )
    assert tab.pieces == line.pieces and tab.digest != line.digest


def table(*rows: str) -> str:
    """A table with one letter in each cell. A cell with - is empty."""
    xml = ""
    for row in rows:
        texts = ["" if one == "-" else run(one) for one in row]
        cells = "".join(f"<w:tc><w:p>{text}</w:p></w:tc>" for text in texts)
        xml += f"<w:tr>{cells}</w:tr>"
    return f"<w:tbl>{xml}</w:tbl>"


def test_the_place_in_a_table_counts():
    """A mark under another heading is another answer."""
    after, end = f"<w:p>{run('c')}</w:p>", "</w:tc></w:tr></w:tbl>"
    bodies = [
        *(table("ab", "c-"), table("ab", "-c"), table("abc"), table("ab", "c")),
        # The paragraph after the table, and one more in its last cell.
        *(table("ab") + after, table("ab").replace(end, after + end)),
    ]
    texts = [paragraphs(body) for body in bodies]
    assert {text.pieces for text in texts} == {frozenset("abc")}
    assert len({text.digest for text in texts}) == len(texts)
    # Paragraphs with the names of the elements are no table.
    names = docx(["tbl", "tr", "tc", "a", "end of the table"])
    assert paragraphs(table("a")).digest != read(names).digest
    wide = bodies[0].replace("<w:tc>", "<w:tc><w:tcPr><w:tcW w:w='9'/></w:tcPr>")
    assert paragraphs(wide).digest == texts[0].digest


def test_a_table_in_a_cell_is_not_the_next_table():
    inner, empty = table("b"), "<w:p/>"
    nested = table("a", "c").replace("</w:p>", f"</w:p>{inner}{empty}", 1)
    after = (
        table("a", "-").replace("</w:tbl>", f"</w:tbl>{empty}")
        + table("b")
        + table("c")
    )
    two = table("a") + empty + inner + table("c")
    texts = [paragraphs(body) for body in (nested, after, two)]
    assert {text.pieces for text in texts} == {frozenset("abc")}
    assert len({text.digest for text in texts}) == 3


def test_the_row_that_a_table_in_a_cell_is_in():
    """The rows of both tables follow each other in the same order."""
    first = table("a").replace("</w:tc>", f"{table('b', 'c')}<w:p/></w:tc>")
    second = table("a", "b").replace(
        f"{run('b')}</w:p>", f"{run('b')}</w:p>{table('c')}<w:p/>"
    )
    one, two = paragraphs(first), paragraphs(second)
    assert one.pieces == two.pieces == set("abc")
    assert one.digest != two.digest


def test_the_shape_of_a_table_counts():
    """A mark is under another heading if its cell is shifted or merged."""

    def shaped(row: str = "", cell: str = "") -> bytes | None:
        body = table("abc", "d").replace(
            f"<w:tr><w:tc><w:p>{run('d')}",
            f"<w:tr><w:trPr>{row}</w:trPr><w:tc><w:tcPr>{cell}</w:tcPr><w:p>{run('d')}",
        )
        text = paragraphs(body)
        assert text.pieces == set("abcd")
        return text.digest

    other = [
        *(shaped("<w:gridBefore w:val='1'/>"), shaped("<w:gridBefore w:val='2'/>")),
        *(shaped(cell="<w:gridSpan w:val='2'/>"), shaped(cell="<w:vMerge/>")),
        shaped(cell="<w:vMerge w:val='restart'/>"),
    ]
    plain = paragraphs(table("abc", "d")).digest
    assert len({plain, *other}) == 6
    assert shaped(cell="<w:vMerge w:val='continue'/>") == shaped(cell="<w:vMerge/>")
    # These say what is so anyway, or what was so before a tracked change.
    for row, cell in (
        ("<w:gridBefore w:val='0'/>", "<w:gridSpan w:val='1'/>"),
        ("<w:trPrChange><w:trPr><w:gridBefore w:val='1'/></w:trPr></w:trPrChange>", ""),
        ("", "<w:tcPrChange><w:tcPr><w:vMerge/></w:tcPr></w:tcPrChange>"),
    ):
        assert shaped(row, cell) == plain


def field(answer: str) -> str:
    """A form field as Word before 2010 has it."""
    data = f"<w:ffData><w:name w:val='a'/><w:enabled/>{answer}</w:ffData>"
    return (
        f"<w:r><w:fldChar w:fldCharType='begin'>{data}</w:fldChar></w:r>"
        "<w:r><w:instrText> FORM </w:instrText></w:r>"
        "<w:r><w:fldChar w:fldCharType='end'/></w:r>"
    )


@pytest.mark.parametrize(
    ("answer", "piece"),
    [
        ("<w:checkBox><w:default w:val='0'/><w:checked/></w:checkBox>", "\u2612"),
        ("<w:checkBox><w:default w:val='1'/></w:checkBox>", "\u2612"),
        ("<w:checkBox><w:default/><w:checked w:val='0'/></w:checkBox>", "\u2610"),
        ("<w:checkBox><w:checked w:val='false'/></w:checkBox>", "\u2610"),
        ("<w:checkBox/>", "\u2610"),
        ("<w:ddList><w:result w:val='1'/>{}</w:ddList>", "反対"),
        ("<w:ddList><w:default w:val='1'/>{}</w:ddList>", "反対"),
        ("<w:ddList><w:result w:val='0'/><w:default w:val='1'/>{}</w:ddList>", "賛成"),
        ("<w:ddList>{}</w:ddList>", "賛成"),
        ("<w:ddList/>", ""),
        # The answer in a field for a text is in runs.
        ("<w:textInput><w:default w:val='x'/></w:textInput>", ""),
    ],
)
def test_the_answer_in_a_form_field(answer, piece):
    entries = "<w:listEntry w:val='賛成'/><w:listEntry w:val='反対'/>"
    # The fields before do not count for the next one.
    before = field("<w:ddList><w:listEntry w:val='他'/></w:ddList>")
    before += field("<w:checkBox><w:default/><w:checked/></w:checkBox>")
    after = field(answer.format(entries))
    text = paragraphs(f"<w:p>{before}{run('回答')}{after}</w:p>")
    assert text.pieces == {f"他\u2612回答{piece}"}


def box(inside: str | None, name: str = "shape") -> str:
    """A text box, which stands in a run, as Word 2007 saves it. None is a shape that
    nobody has written in."""
    text = f"<w:txbxContent>{inside}</w:txbxContent>"
    text = "" if inside is None else f"<v:textbox>{text}</v:textbox>"
    return f"<w:pict xmlns:v='{VML}'><v:{name}>{text}</v:{name}></w:pict>"


VML = "urn:schemas-microsoft-com:vml"


def boxed(*inside: str | None) -> OfficeText:
    """The text of a document with the paragraph `ab` that has these text boxes."""
    boxes = "".join(f"<w:r>{box(one)}</w:r>" for one in inside)
    text = paragraphs(f"<w:p>{run('a')}{boxes}{run('b')}</w:p>")
    # The candidates are not found by the text in a box.
    assert (text.count, text.pieces) == (1, {"ab"})
    return text


def lines(*texts: str) -> str:
    return "".join(f"<w:p>{run(one)}</w:p>" for one in texts)


def nested(text: str, *inner: str) -> str:
    """A text box with a paragraph that has the next text box after its text."""
    after = nested(*inner) if inner else ""
    return f"<w:r>{box(f'<w:p>{run(text)}{after}</w:p>')}</w:r>"


def test_the_text_in_a_text_box():
    """In a form, the name of the applicant can be there."""
    out = "<w:p><w:r><w:strike/><w:t>x</w:t></w:r></w:p>"
    texts = [
        read(docx(["ab"])),
        *(boxed(lines("x")), boxed(lines("y")), boxed(lines("xy")), boxed(out)),
        *(boxed(lines("x", "y")), boxed(lines("x"), lines("y"))),
        *(boxed(lines("y"), lines("x")), boxed(table("xy")), boxed(table("x", "y"))),
        *(boxed(f"<w:p>{field(one)}</w:p>") for one in (TICKED, "<w:checkBox/>")),
        # In another paragraph, or in none.
        paragraphs(f"<w:p>{run('ab')}</w:p><w:p><w:r>{box(lines('x'))}</w:r></w:p>"),
        read(docx(["ab", "x"])),
    ]
    assert len({text.digest for text in texts}) == len(texts)


TICKED = "<w:checkBox><w:checked/></w:checkBox>"


def test_how_word_saves_a_text_box():
    """Word 2010 and later saves it twice, the second time for older programs."""
    space = "http://schemas.microsoft.com/office/word/2010/wordprocessingShape"

    def twice(inside: str | None) -> str:
        text = f"<w:txbxContent>{inside}</w:txbxContent>"
        text = "" if inside is None else f"<s:txbx>{text}</s:txbx>"
        now = f"<s:wsp xmlns:s='{space}'><s:spPr/>{text}</s:wsp>"
        return (
            f"<w:r><mc:AlternateContent><mc:Choice Requires='wps'>{now}</mc:Choice>"
            f"<mc:Fallback>{box(inside)}</mc:Fallback></mc:AlternateContent></w:r>"
        )

    x = lines("x")
    for some in ((x,), (None, x), ("", x), (x, None, x)):
        shapes = "".join(twice(one) for one in some)
        body = f"<w:p>{run('a')}{shapes}{run('b')}</w:p>"
        assert paragraphs(body) == boxed(*some) == read(strict(paper(body)))


def test_a_text_box_without_a_text():
    """Such as an arrow. Word gives it an empty paragraph, or none."""
    for one in ("", "<w:p/>", lines("", " \u3000"), None):
        assert boxed(one) == read(docx(["ab"]))
        assert boxed(lines("x"), one) == boxed(lines("x"))
    # Nor does one count in the paragraph before.
    after = f"<w:p>{run('c')}<w:r>{box(lines('x'))}</w:r></w:p>"
    empty = f"<w:p><w:r>{box('')}</w:r>{run('ab')}</w:p>"
    assert paragraphs(empty + after) == paragraphs(f"<w:p>{run('ab')}</w:p>{after}")


def test_which_of_some_text_boxes_has_the_text():
    """A form can have a box for each digit, and those of two numbers side by side."""
    x = lines("x")
    texts = [boxed(x, ""), boxed("", x), boxed("", "", x), boxed(x, x)]
    texts += [boxed(x, "", x), boxed("", x, x)]
    assert len({text.digest for text in texts}) == len(texts)
    # Word can leave out the place for the text.
    assert boxed(None, x) == texts[1] and boxed(None, "", x) == texts[2]
    for name in "shape rect oval roundrect line polyline arc curve".split():
        first, second = box(None, name), box(x, name)
        body = f"<w:p>{run('a')}<w:r>{first}{second}</w:r>{run('b')}</w:p>"
        assert paragraphs(body) == texts[1]


def test_where_a_text_is_in_a_text_box():
    """In a cell of a table, in a merged one, or after the table."""

    def cell(inside: str, form: str = "") -> str:
        return f"<w:tc><w:tcPr>{form}</w:tcPr>{inside}</w:tc>"

    def row(*cells: str) -> str:
        return f"<w:tbl><w:tr>{''.join(cells)}</w:tr></w:tbl>"

    x, y, wide = lines("x"), lines("y"), "<w:gridSpan w:val='2'/>"
    for one, other in (
        (table("x-"), table("-x")),
        (row(cell(x, wide), cell(y)), row(cell(x), cell(y, wide))),
        (row(cell(x)) + y, row(cell(x + y))),
    ):
        assert boxed(one).digest != boxed(other).digest


def test_a_drawing_with_the_elements_of_another_program():
    """Word calls it a locked canvas. Its shapes are those of a sheet of Excel."""

    def canvas(*texts: str) -> OfficeText:
        shapes = "".join(texts).replace("<d:", "<a:").replace("</d:", "</a:")
        drawing = f"<w:drawing xmlns:a='{DRAWING}'>{shapes}</w:drawing>"
        body = f"<w:p>{run('a')}<w:r>{drawing}</w:r>{run('b')}</w:p>"
        text = paragraphs(body)
        assert text == read(strict(paper(body)))
        return text

    x, y, out = line("x"), line("y"), line("y", "strike='sngStrike'")
    of_word = "<w:r><w:strike/><w:t>y</w:t></w:r>"
    assert canvas(shape(x)) == boxed(lines("x"))
    assert canvas(shape(x, y), shape(""), shape(y)) == boxed(
        lines("x", "y"), "", lines("y")
    )
    assert canvas(shape(x + out)) == boxed(f"<w:p>{run('x')}{of_word}</w:p>")
    assert canvas(shape(f"{x}<a:br/>{y}")) == boxed(
        f"<w:p>{run('x')}<w:r><w:br/></w:r>{run('y')}</w:p>"
    )
    assert canvas(shape("")) == canvas() == read(docx(["ab"]))
    assert canvas("<d:sp/>", shape(x)) == boxed("", lines("x"))
    # A cell of a table there has a text and no shape.
    cells = (
        "<d:tc><d:txBody/></d:tc>",
        f"<d:tc><d:txBody><a:p>{x}</a:p></d:txBody></d:tc>",
    )
    assert canvas(*cells) != canvas(*reversed(cells))


def test_a_paragraph_goes_on_after_a_text_box():
    """The run that has the box is still open, with its format."""
    inside = (
        "<w:p><w:pPr><w:tabs><w:tab/></w:tabs></w:pPr><w:r><w:t>x</w:t></w:r></w:p>"
    )
    end = "<w:tab/><w:t>b</w:t></w:r></w:p>"
    form = "<w:rPr><w:strike/></w:rPr>"
    whole = paragraphs(f"<w:p>{run('a')}<w:r>{form}{box(inside)}{end}")
    alone = f"<w:r>{box(lines('x'))}</w:r>"
    assert whole == paragraphs(f"<w:p>{run('a')}{alone}<w:r>{form}{end}")
    assert whole.pieces == {"ab"}
    assert whole != paragraphs(f"<w:p>{run('a')}{alone}<w:r>{end}")


def test_a_text_box_in_a_text_box():
    one, two = (
        boxed(f"<w:p>{run('x')}<w:r>{box(lines(text))}</w:r>{run('y')}</w:p>")
        for text in "12"
    )
    assert one.digest != two.digest
    # It is not one beside the other.
    assert one != boxed(lines("1"), lines("xy"))
    # The outer one has no other text.
    only = [boxed(f"<w:p><w:r>{box(lines(text))}</w:r></w:p>") for text in "12"]
    assert len({text.digest for text in [*only, boxed()]}) == 3


def test_a_text_is_read_once():
    """Word has no paragraph in a paragraph, but a file that is made to hurt can."""
    many = f"{'<w:p>' * 50}{run('x')}{'</w:p>' * 50}"
    assert paragraphs(many) == read(docx(["x"]))
    assert boxed(many) == boxed(lines("x"))
    # Nothing is lost of the outer one.
    assert paragraphs(f"<w:p>{run('a')}{lines('b')}</w:p>") == read(docx(["ab"]))


def test_a_long_text_is_read_in_parts(monkeypatch):
    """This saves memory and changes nothing."""
    struck = "<w:r><w:strike/><w:t>\U00020000見出し</w:t></w:r>"
    parts = paper(f"<w:p>{run('ab')}{struck}{run('cdefg')}</w:p>")
    whole = read(parts)
    for size in (1, 4, 11):
        monkeypatch.setattr(office, "_CHUNK", size)
        assert read(parts) == whole


@pytest.mark.parametrize("form", ["{}", f"<w:p><w:r>{box('{}')}</w:r></w:p>"])
@pytest.mark.parametrize(
    "element", ["<w:altChunk/>", "<w:subDoc/>", "<w:p><w:control w:name='a'/></w:p>"]
)
def test_a_document_with_a_text_that_only_word_reads(form, element):
    """That of another file, or the answer in an ActiveX control. This does not read it,
    so no file is equal to it."""
    with pytest.raises(Unsupported, match="only Word"):
        paragraphs(f"<w:p>{run('a')}</w:p>{form.format(element)}")


# Both


def struck(*runs: tuple[str, str]) -> list[OfficeText]:
    """The same runs in a document, in a cell and in a text that cells share. Each one
    has its format and its text."""
    word = excel = ""
    for form, text in runs:
        of_word = form.replace("<", "<w:")
        of_excel = form.replace("w:val", "val").replace("dstrike", "strike")
        word += f"<w:r><w:rPr><w:b/>{of_word}</w:rPr><w:t>{text}</w:t></w:r>"
        excel += f"<r><rPr><b/>{of_excel}</rPr><t>{text}</t></r>"
    return [
        paragraphs(f"<w:p>{word}</w:p>"),
        cells(f"<row><c t='inlineStr'><is>{excel}</is></c></row>"),
        cells("<row><c t='s'><v>1</v></c></row>", ("<t>x</t>", excel)),
    ]


BOUND = "<w:dataBinding w:xpath='/a/b' w:storeItemID='{1}'/>"
"""What binds a content control to the data in another part of the file."""


def letter(*data: str, title: str = "", bound: str = BOUND) -> dict:
    """A letter with a content control, from the parts with data and from the title of
    the file. The text that is saved in the control is the same in each letter."""
    control = f"<w:sdtPr>{bound}</w:sdtPr><w:sdtContent>{run('name')}</w:sdtContent>"
    parts = paper(f"<w:p>{run('To ')}<w:sdt>{control}</w:sdt></w:p>")
    parts |= {
        "_rels/.rels": links(
            ("a", "officeDocument", "word/document.xml"),
            ("b", "metadata/core-properties", "docProps/core.xml"),
        ),
        "docProps/core.xml": f"<a:coreProperties xmlns:a='{CORE}' xmlns:b='{DUBLIN}'>"
        f"<b:title>{title}</b:title> <a:revision>{len(title)}</a:revision>"
        "</a:coreProperties>",
    }
    for number, one in enumerate(data):
        target = f"item{number}.xml"
        parts = attach(parts, "word/document.xml", "customXml", target, one)
    return parts


def leave_out(parts: dict, start: str) -> dict:
    """Leave out the parts whose name starts so, but not what names them."""
    left = {name: body for name, body in parts.items() if not name.startswith(start)}
    assert len(left) < len(parts)
    return left


CORE = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
DUBLIN = "http://purl.org/dc/elements/1.1/"
TANAKA, SATO = "<a><b>田中</b></a>", "<a><b>佐藤</b></a>"


def test_what_a_content_control_shows():
    """Word shows the data, and not the text that is saved in the control. A program
    that fills in a template can change only the data."""
    one = read(letter(TANAKA))
    assert one == read(letter(TANAKA)) and one.pieces == {"Toname"}
    others = [letter(SATO), letter(), letter(TANAKA, SATO), letter(TANAKA, title="a")]
    others += [letter(TANAKA, title="b")]
    assert len({one.digest, *(read(other).digest for other in others)}) == 6
    # The parts can be in another order.
    assert read(letter(SATO, TANAKA)) == read(letter(TANAKA, SATO))
    # Word 2013 has its own element for some controls.
    word = "xmlns:x='http://schemas.microsoft.com/office/word/2012/wordml'"
    bound = BOUND.replace("<w:dataBinding", f"<x:dataBinding {word}")
    assert read(letter(SATO, bound=bound)).digest == read(letter(SATO)).digest


def order(
    ids: tuple[str, ...] = ("{1}", "{2}"),
    path: str = "/n:a/n:b",
    store: str = "{1}",
    space: str = "urn:a",
) -> dict:
    """A letter with two parts with data that have an id."""
    names = f'"xmlns:n=&apos;{space}&apos;"'
    bound = f"w:xpath='{path}' w:storeItemID='{store}' w:prefixMappings={names}"
    parts = letter(TANAKA, SATO, bound=f"<w:dataBinding {bound}/>")
    for number, id in enumerate(ids):
        body = f"<d:datastoreItem xmlns:d='{CUSTOM}' d:itemID='{id}'/>"
        part = f"word/item{number}.xml"
        parts = attach(parts, part, "customXmlProps", f"props{number}.xml", body)
    return parts


CUSTOM = "http://schemas.openxmlformats.org/officeDocument/2006/customXml"


def test_which_data_a_content_control_shows():
    """The same data can have the names of the buyer and of the seller."""
    texts = [
        order(),
        order(path="/n:a/n:c"),
        order(store="{2}"),
        order(ids=("{2}", "{1}")),
        order(space="urn:b"),
    ]
    assert len({read(text).digest for text in texts}) == 5
    space = "http://purl.oclc.org/ooxml/officeDocument/customXml"
    other = {name: body.replace(CUSTOM, space) for name, body in order().items()}
    assert read(strict(other)) == read(order())
    # What names a part that is not there is as if it did not.
    assert read(order(ids=())) == read(leave_out(order(), "word/props"))


def test_a_document_that_names_parts_that_are_not_there():
    """It is read without a content control, so it is read with one too."""
    whole = letter(SATO)
    assert read(leave_out(whole, "docProps/")) == read(whole)
    assert read(leave_out(whole, "word/item")) == read(letter())


def test_the_choices_of_a_content_control():
    """The data has the value, and Word shows the text of it."""

    def listed(*items: tuple[str, str], bound: str = BOUND) -> bytes | None:
        xml = "".join(
            f"<w:listItem w:displayText='{text}' w:value='{value}'/>"
            for text, value in items
        )
        choices = f"<w:dropDownList>{xml}</w:dropDownList>".replace(
            "w:displayText='' ", ""
        )
        return read(letter(SATO, bound=bound + choices)).digest

    yes, no = ("要", "1"), ("不要", "2")
    other, last = (("不要", "1"), ("要", "2")), (("要", "2"), ("不要", "1"))
    texts = [listed(yes, no), listed(*other), listed(*last), listed(yes), listed()]
    assert len(set(texts)) == 5
    # A program can leave out the text if it is the value.
    assert listed(("要", "要")) == listed(("", "要")) != listed(("", "1"))
    # Without data, the document has the text that Word shows.
    assert listed(yes, no, bound="") == listed(*other, bound="")


APP = "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"


@pytest.mark.parametrize(
    ("space", "names", "count"),
    [
        (DUBLIN, "title subject creator description", 2),
        (CORE, "keywords category contentStatus", 2),
        (APP, "Company Manager", 2),
        # These change each time that someone saves the file.
        (CORE, "lastModifiedBy revision", 1),
        (APP, "TotalTime Words Application", 1),
    ],
)
def test_each_property_of_a_file(space, names, count):
    kind = "extended-properties" if space == APP else "metadata/core-properties"

    def digest(name: str, text: str) -> bytes | None:
        start = ("a", "officeDocument", "word/document.xml")
        return read(
            letter()
            | {
                "_rels/.rels": links(start, ("b", kind, "docProps/one.xml")),
                "docProps/one.xml": f"<a xmlns='{space}'><{name}>{text}</{name}></a>",
            }
        ).digest

    for name in names.split():
        assert len({digest(name, text) for text in ("田中", "佐藤")}) == count, name
        # A text counts for one element, also in a file that is made to hurt.
        inner = f"<{name}>佐藤</{name}>"
        assert digest("title", inner) == digest("a", inner)


def test_the_properties_that_a_content_control_can_show():
    """Such as the title on the first page of a report."""

    def report(company: str, minutes: int, form: Callable[[dict], dict] = dict) -> dict:
        body = f"<TotalTime>{minutes}</TotalTime><Company>{company}</Company>"
        parts = letter(title="報告")
        rels = str(parts["_rels/.rels"]).replace(
            "</Relationships>",
            f"<Relationship Id='c' Type='{LINK}/extended-properties'"
            " Target='docProps/app.xml'/></Relationships>",
        )
        app_xml = f"<Properties xmlns='{APP}'>{body}</Properties>"
        return form(parts | {"_rels/.rels": rels, "docProps/app.xml": app_xml})

    one = read(report("A社", 1)).digest
    assert one != read(report("B社", 1)).digest
    assert read(letter(title="報告")).digest == read(report("", 1)).digest
    # Word changes the time and the revision when someone saves the file.
    assert one == read(report("A社", 2)).digest
    parts, core = report("A社", 1), "docProps/core.xml"
    saved = parts[core].replace("revision>2<", "revision>3<")
    assert saved != parts[core] and read(parts | {core: saved}).digest == one
    # The same words can be the title or the subject.
    subject = parts[core].replace("b:title", "b:subject")
    assert read(parts | {core: subject}).digest != one

    def strict_app(parts: dict) -> dict:
        old, new = f"{LINK}/extended-properties", f"{STRICT[LINK]}/extendedProperties"
        space = "http://purl.oclc.org/ooxml/officeDocument/extendedProperties"
        parts["_rels/.rels"] = parts["_rels/.rels"].replace(old, new)
        parts["docProps/app.xml"] = parts["docProps/app.xml"].replace(APP, space)
        return strict(parts)

    assert read(report("A社", 1, strict_app)).digest == one


def test_a_content_control_in_a_text_box():
    """The box can have no other text, and Word shows the data there."""
    other = BOUND.replace("/a/b", "/a/c")
    texts = [
        letter(data, bound=f"<w:txbxContent>{bound}</w:txbxContent>")
        for data, bound in ((TANAKA, BOUND), (SATO, BOUND), (SATO, other), (SATO, ""))
    ]
    # One before the box is another one.
    empty, inside = "<w:txbxContent/>", f"<w:txbxContent>{BOUND}</w:txbxContent>"
    texts += [letter(SATO, bound=BOUND + empty), letter(SATO, bound=empty + inside)]
    assert len({read(text).digest for text in texts}) == 6


def test_data_that_no_content_control_shows():
    """Many files have some, such as those of SharePoint."""
    texts = [
        letter(bound=""),
        letter(TANAKA, bound=""),
        letter(SATO, title="a", bound=""),
    ]
    assert len({read(text).digest for text in texts}) == 1
    # A document that names no other part needs no list of them.
    alone = letter()
    assert "word/_rels/document.xml.rels" not in alone
    assert read(alone).digest != read(letter(SATO)).digest
    # The other parts that it names say how it looks.
    red, blue = (
        attach(letter(SATO), "word/document.xml", "styles", "s.xml", f"<a>{one}</a>")
        for one in ("red", "blue")
    )
    assert read(red) == read(blue) == read(letter(SATO))


def test_what_is_struck_out_counts():
    """In a Japanese form, the answer can be the word that is not struck out."""
    yes, no = (
        struck((yes, "要"), ("", "・"), (no, "不要"))
        for yes, no in (("<strike/>", ""), ("", "<strike/>"))
    )
    plain = struck(("", "要・不要"))
    for one, other, neither in zip(yes, no, plain, strict=True):
        assert one.pieces == other.pieces == neither.pieces == {"要・不要"}
        assert len({one.digest, other.digest, neither.digest}) == 3
    # The two ways to save the text of a cell give the same.
    assert no[1].digest == no[2].digest
    assert plain[0].digest == read(docx(["要・不要"])).digest
    assert plain[2].digest == read(xlsx([["要・不要"]])).digest


def test_how_a_program_saves_what_is_struck_out():
    whole = struck(("", "a"), ("<strike/>", "bcd"), ("", "ef"))
    split = struck(
        ("<strike w:val='0'/>", "a"),
        ("<strike w:val='1'/>", "b"),
        ("<strike/>", ""),
        ("<dstrike/>", "cd"),
        ("<strike w:val='false'/>", "e"),
        ("<strike w:val='off'/>", "f"),
        ("<strike/>", ""),
    )
    assert [one.digest for one in whole] == [one.digest for one in split]
    twice = struck(("<strike/>", "a"), ("", "bc"), ("<strike/>", "d"), ("", "ef"))
    assert twice[0].pieces == whole[0].pieces and twice[0].digest != whole[0].digest


def test_the_order_of_the_texts_that_cells_share():
    """Each program has its own, so nothing of one text counts for the next one."""
    texts = "<r><rPr><strike/></rPr><t>a</t></r>", "<t>b</t>"
    ways = [
        cells(
            f"<row><c t='s'><v>{first}</v></c><c t='s'><v>{1 - first}</v></c></row>",
            order,
        )
        for first, order in ((0, texts), (1, texts[::-1]))
    ]
    assert ways[0] == ways[1]


STYLES = (
    f"<styleSheet xmlns='{EXCEL}'>"
    "<fonts><font><b/></font><font><strike/></font><font><strike val='0'/></font>"
    "</fonts><cellStyleXfs><xf fontId='1'/><xf fontId='1'/></cellStyleXfs>"
    "<cellXfs><xf fontId='0'/><xf fontId='1'/><xf fontId='2'/><xf/></cellXfs>"
    "<dxfs><dxf><font><strike/></font></dxf></dxfs></styleSheet>"
)
"""The format 1 of the cells strikes them out, and the formats 0, 2 and 3 do not."""


def styled(cell: str, *strings: str, styles: str = STYLES) -> OfficeText:
    parts = book(f"<row>{cell}</row>", strings)
    return read(attach(parts, "xl/workbook.xml", "styles", "styles.xml", styles))


def test_a_cell_that_names_no_format_has_the_first_one():
    first = STYLES.replace("<cellXfs>", "<cellXfs><xf fontId='1'/>")
    one, zero, plain = (
        "<c><v>7</v></c>",
        "<c s='0'><v>7</v></c>",
        "<c s='1'><v>7</v></c>",
    )
    assert styled(one, styles=first) == styled(zero, styles=first)
    assert styled(one, styles=first).digest != styled(plain, styles=first).digest
    assert styled(one) == styled(zero) == styled(plain, styles=first)


def test_a_cell_that_is_struck_out():
    """All of its text is, but for the parts with a format of their own."""
    parts = "<r>{}<t>ab</t></r><r><rPr><strike/></rPr><t>cd</t></r><r>{}<t>ef</t></r>"
    own, none = parts.format("<rPr><b/></rPr>", "<rPr/>"), parts.format("", "")
    whole = parts.format(*["<rPr><strike/></rPr>"] * 2)
    first, last = parts.format("", "<rPr/>"), parts.format("<rPr/>", "")

    def shared(style: int, text: str) -> OfficeText:
        cell = f"<c s='{style}' t='%s'>%s</c>"
        one = styled(cell % ("s", "<v>0</v>"), text)
        assert one == styled(cell % ("inlineStr", f"<is>{text}</is>"))
        assert one.pieces == {"abcdef"}
        return one

    plain = "<t>abcdef</t>"
    assert shared(1, plain) == shared(1, none) == shared(1, whole) == shared(0, whole)
    assert shared(1, own) == shared(0, own) == shared(0, none) == shared(0, last)
    assert shared(2, none) == shared(3, none) == shared(0, none)
    texts = [shared(1, one) for one in (plain, own, first, last)] + [shared(0, plain)]
    assert len({text.digest for text in texts}) == 5
    # Also a number, and a cell that says no format has the format 0.
    number = "<v>12</v></c>"
    assert styled(f"<c s='1'>{number}").digest != styled(f"<c s='0'>{number}").digest
    assert styled(f"<c>{number}") == styled(f"<c s='0'>{number}")
    assert styled(f"<c s='0'>{number}") == cells(f"<row><c>{number}</row>")


@pytest.mark.parametrize(
    "form",
    [
        # That of the mark at the end of the paragraph, and that before a change.
        "<w:pPr><w:rPr><w:strike/></w:rPr></w:pPr><w:r><w:t>a</w:t></w:r>",
        "<w:r><w:rPr><w:rPrChange><w:rPr><w:strike/></w:rPr></w:rPrChange></w:rPr>"
        "<w:t>a</w:t></w:r>",
    ],
)
def test_a_format_that_is_not_that_of_the_text(form):
    assert paragraphs(f"<w:p>{form}</w:p>").digest == read(docx(["a"])).digest


# Files that are something else


def test_files_that_are_no_workbook_and_no_document():
    sheet = xlsx([["a"]])
    parts = {"_rels/.rels": links(("a", "officeDocument", "ppt/presentation.xml"))}
    parts["ppt/presentation.xml"] = "<p:presentation xmlns:p='p'/>"
    binary = {"_rels/.rels": links(("a", "officeDocument", "xl/workbook.bin"))}
    others = [
        *(b"", b"PK", b"%PDF-1.7", b"\xd0\xcf\x11\xe0" + sheet, b"\0" + sheet),
        *(pack({}), pack({"a.txt": "a"}), pack(parts), pack(binary)),
        pack({"_rels/.rels": links()}),
    ]
    assert [read_office(data) for data in others] == [None] * len(others)


def test_a_file_without_a_text_is_equal_to_none():
    for empty in (cells(""), cells("<row><c s='1'/></row>"), paragraphs("<w:p/>")):
        assert (empty.count, empty.digest, empty.pieces) == (0, None, frozenset())
    # There is only white space in it, or a text in a shape.
    for one in (xlsx([["\u3000"]]), draw(book(""), shape(line("x")))):
        assert read(one).digest is None
    assert paragraphs(f"<w:p><w:r>{box(lines('x'))}</w:r></w:p>").digest is None


def without(name: str) -> dict:
    parts = dict(book("<row><c><v>1</v></c></row>"))
    del parts[name]
    return parts


@pytest.mark.parametrize(
    "parts",
    [
        *(without("xl/workbook.xml"), without("xl/_rels/workbook.xml.rels")),
        *(without("xl/worksheets/sheet1.xml"), without("xl/sharedStrings.xml")),
        leave_out(draw(book(""), ""), "xl/worksheets/drawing1"),
        leave_out(draw(book(""), ""), "xl/worksheets/_rels"),
        # No Excel gives these numbers to a text.
        *(
            book(f"<row><c t='s'><v>{one}</v></c></row>", ("<t>a</t>", "<t>b</t>"))
            for one in ("2", "-1", "1.0", "²", "\u0661", " 1", "9" * 5000)
        ),
        book("<row><c r='1A'/><c><v>1</v></c></row>"),
        *(book("<row r='x'/>"), book("<row r='-1'/>"), book("<row r='1048577'/>")),
        book("<row r='1048576'/><row/>"),
        book("<row>"),
        book("<row>&a;</row>"),
        book("<row>\0</row>"),
        {"_rels/.rels": "<!DOCTYPE a><a/>"},
        paper("") | {"word/document.xml": "<!DOCTYPE a [<!ENTITY b 'c'>]><a>&b;</a>"},
    ],
)
def test_a_file_that_is_damaged(parts):
    with pytest.raises(Damaged):
        read_office(pack(parts))


def test_a_zip_file_that_is_damaged():
    whole = xlsx([["a" * 50, "b"]])
    for size in (4, 100, len(whole) - 30):
        with pytest.raises(Damaged):
            read_office(whole[:size])
    # One bit of a part, which the checksum of the part finds.
    parts = book("<row><c><v>11111</v></c></row>")
    data = pack(parts, zipfile.ZIP_STORED)
    with pytest.raises(Damaged):
        read_office(data.replace(b"<v>11111", b"<v>11112"))
    for method in (zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA):
        with pytest.raises(Damaged, match="compressed"):
            read_office(pack(parts, method))


def test_two_parts_with_one_name():
    """A program could show the one, and the cell would compare the other."""
    parts = book("<row><c><v>1</v></c></row>")
    for name in ("xl/worksheets/sheet1.xml", "XL/worksheets/Sheet1.xml"):
        out = io.BytesIO(pack(parts))
        with zipfile.ZipFile(out, "a") as file, warnings.catch_warnings():
            warnings.simplefilter("ignore")
            file.writestr(name, "<a/>")
        with pytest.raises(Damaged, match="two parts"):
            read_office(out.getvalue())


# The limits


def sheets(count: int) -> str:
    """The part of a workbook whose sheets are all in one part."""
    return (
        f"<workbook xmlns='{EXCEL}' xmlns:r='{LINK}'>"
        + "<sheet name='a' r:id='r1'/>" * count
        + "</workbook>"
    )


STRUCK = "<w:r><w:strike/><w:t>a</w:t></w:r>"
FORMATTED = "<r><rPr/><t>a</t></r>"


@pytest.mark.parametrize(
    ("name", "limit", "parts"),
    [
        ("ITEMS", 3, book("<row>" + "<c><v>1</v></c>" * 3 + "</row>")),
        ("ITEMS", 3, book("<row/>", ["<t>a</t>"] * 3)),
        ("ITEMS", 3, paper(f"<w:p>{run('a')}</w:p>" * 3)),
        ("CHARACTERS", 8, book("<row><c><v>1234</v></c><c><v>5678</v></c></row>")),
        # A text counts for each cell that has it.
        (
            "CHARACTERS",
            8,
            book("<row>" + "<c t='s'><v>0</v></c>" * 2 + "</row>", ["<t>abcd</t>"]),
        ),
        ("CHARACTERS", 8, paper(f"<w:p>{run('abcd')}</w:p><w:p>{run('efgh')}</w:p>")),
        # A text that no cell has counts too, and the 18 characters that NFKC makes of
        # one, of which three are spaces.
        ("CHARACTERS", 8, book("<row/>", ["<t>abcd</t><t>efgh</t>"])),
        ("CHARACTERS", 8, book("<row/>", ["<t>abcd</t>", "<t>efgh</t>"])),
        ("CHARACTERS", 15, paper(f"<w:p>{run(chr(0xFDFA))}</w:p>")),
        ("CHARACTERS", 8, paper(f"<w:p><w:r>{box(lines('abcdefgh'))}</w:r></w:p>")),
        ("CHARACTERS", 8, draw(book(""), shape(line("abcd") + line("efgh")))),
        # A paragraph waits in memory for the text boxes in it.
        ("CHARACTERS", 8, paper(f"<w:p>{run('ab')}{nested('cd', 'efgh')}</w:p>")),
        ("LEVELS", 8, paper("<w:p>" * 6 + "</w:p>" * 6)),
        # Two in the part that names the document, and then document, body and four.
        ("ELEMENTS", 8, paper("<w:p><w:a/><w:a/></w:p><w:a/>")),
        # document, body, a, b and c, and three namespaces with a short and a long name.
        ("NAMES", 11, paper("<w:a/><w:b w:c=''/><w:a/>")),
        ("SPACE", 90, paper(f"<x:a xmlns:x='{'見' * 30}'/>")),
        ("NAME", 100, book({"a" * 100: ""})),
        ("NAME", 100, form(("a" * 100, BOX))),
        ("NAME", 100, attach(book(""), "xl/workbook.xml", "a", "a" * 100, "")),
        ("NAME", 100, book("</sheetData><drawing a='" + "a" * 100 + "'/><sheetData>")),
        ("PARTS", 3, book({"a": "", "b": ""})),
        ("PARTS", 3, book("") | {"xl/workbook.xml": sheets(3)}),
        ("PARTS", 3, form(*[("a", BOX)] * 3)),
        ("FORMATS", 3, paper(f"<w:p>{(STRUCK + run('a')) * 3}</w:p>")),
        ("FORMATS", 3, book("", [f"{FORMATTED}<r><t>b</t></r>{FORMATTED}", FORMATTED])),
        ("FORMATS", 4, attach(book(""), "xl/workbook.xml", "styles", "s", STYLES)),
        # There are 5 parts of 4,096 bytes, as far as this counts.
        ("XML_BYTES", 5 * 4096, book("")),
        ("XML_BYTES", 5 * 4096 + 2000, book("<row/>" * 1000)),
    ],
)
def test_a_file_that_is_too_large(name, limit, parts, monkeypatch):
    # The last one has a sheet of 6,000 bytes and what is around it.
    if limit > 5 * 4096:
        limit = 4 * 4096 + len(parts["xl/worksheets/sheet1.xml"])
    monkeypatch.setattr(office, name, limit)
    read(parts)
    monkeypatch.setattr(office, name, limit - 1)
    with pytest.raises(TooLarge):
        read_office(pack(parts))


def test_a_tag_that_is_too_long(monkeypatch):
    """The parser would give a million attributes at once."""
    monkeypatch.setattr(office, "TAG", 200_000)
    attributes = " ".join(f"a{number}=''" for number in range(9000))
    monkeypatch.setattr(office, "NAMES", 10_000)
    read(paper(f"<w:p {attributes}/>"))
    with pytest.raises(TooLarge, match="a tag"):
        paragraphs(f"<w:p a='{'x' * 400_000}'/>")
    # A long text is no tag.
    assert paragraphs(f"<w:p>{run('x' * 800_000)}</w:p>").count == 1


def test_a_file_is_not_damaged_if_the_memory_is_full(monkeypatch):
    def fail(*_: object) -> None:
        raise MemoryError

    monkeypatch.setattr(office._Package, "read", fail)
    with pytest.raises(MemoryError):
        read_office(xlsx([["a"]]))


def test_empty_cells_are_not_counted(monkeypatch):
    """Many sheets are used as squared paper."""
    monkeypatch.setattr(office, "ITEMS", 1)
    assert cells("<row>" + "<c s='1'/>" * 100 + "<c><v>1</v></c></row>").count == 1


def test_many_sheets_that_name_one_part(monkeypatch):
    """Opening a part takes time too, so an empty one counts as well."""
    monkeypatch.setattr(office, "XML_BYTES", 90 * 4096)
    with pytest.raises(TooLarge):
        read_office(pack(book("") | {"xl/workbook.xml": sheets(100)}))


def test_compressed_bytes_that_hold_nothing(monkeypatch):
    """Each one takes time, also if it gives no XML."""
    monkeypatch.setattr(office, "XML_BYTES", 1_000_000)
    name = "xl/worksheets/sheet1.xml"

    def hollow(count: int) -> bytes:
        """A workbook with sheets that all name one part with 100 kB of empty blocks."""
        parts = book("<row><c><v>1</v></c></row>") | {"xl/workbook.xml": sheets(count)}
        body = str(parts.pop(name)).encode()
        zlib_ = zlib.compressobj(wbits=-15)
        raw = b"\0\0\0\xff\xff" * 20_000 + zlib_.compress(body) + zlib_.flush()
        out = io.BytesIO(pack(parts))
        with zipfile.ZipFile(out, "a") as file:
            info = zipfile.ZipInfo(name)
            file.writestr(info, raw)
            # The list of the parts is written at the end, with these.
            info.compress_type = zipfile.ZIP_DEFLATED
            info.CRC, info.file_size = zlib.crc32(body), len(body)
        return out.getvalue()

    assert read(hollow(9)).count == 9
    with pytest.raises(TooLarge, match="bytes of XML"):
        read_office(hollow(10))


def test_controls_that_no_part_belongs_to(monkeypatch):
    """They are counted while they are read, and not only with the relationships."""
    controls = "".join(f"<control r:id='{number}'/>" for number in range(4))
    rows = f"</sheetData><controls xmlns:r='{LINK}'>{controls}</controls><sheetData>"
    with pytest.raises(Damaged):
        cells(rows)
    monkeypatch.setattr(office, "PARTS", 3)
    with pytest.raises(TooLarge, match="controls"):
        cells(rows)


def test_the_list_of_the_parts_is_too_long(monkeypatch):
    """`ZipFile` reads it at once, so this has to refuse it before."""
    data = xlsx([["a"]])
    size = data.rindex(b"PK\x05\x06") - data.index(b"PK\x01\x02")
    monkeypatch.setattr(office, "DIRECTORY", size)
    assert read(data).count == 1
    monkeypatch.setattr(office, "DIRECTORY", size - 1)
    with pytest.raises(TooLarge, match="list of its parts"):
        read_office(data)


def test_a_text_in_many_pieces(monkeypatch):
    monkeypatch.setattr(office, "_JOIN", 10)
    # After the last piece of 22, all of them are joined.
    for size in (22, 25):
        text = "".join(chr(0x4E00 + number) for number in range(size))
        one = f"<w:p>{''.join(map(run, text))}</w:p>"
        assert paragraphs(one) == read(docx([text]))
        # Nothing of it is left in the next one.
        assert paragraphs(one * 2).digest == read(docx([text, text])).digest


@pytest.mark.parametrize(
    ("parts", "words"),
    [
        (paper("<w:a/>" * 5_000_000), "5,000,000 elements"),
        (paper(" " * 64 * 1024 * 1024), "67,108,864 bytes of XML"),
        (paper(f"<w:p>{run('a' * 20_000_001)}</w:p>"), "a text has over 20,000,000"),
        (book("<row/>", ["<t/>"] * 1_000_001), "1,000,000 texts"),
        (paper("<w:a>" * 99 + "</w:a>" * 99), "100 levels"),
        (paper("".join(f"<w:a{one}/>" for one in range(10_000))), "10,000 different"),
        (paper(f"<x:a xmlns:x='{'x' * 201}'/>"), "200 bytes"),
        (paper(f"<w:a w:b='{'x' * 9 * 1024 * 1024}'/>"), "8,388,608 bytes"),
        (book({"a" * 1001: ""}), "1,000 characters"),
        (book("") | {"xl/workbook.xml": sheets(10_001)}, "10,000 sheets"),
        (paper(f"<w:p>{(STRUCK + run('a')) * 500_001}</w:p>"), "500,000 formats"),
        ({"a" * 65_000 + str(one): "" for one in range(65)}, "4,194,304 bytes"),
    ],
    ids=lambda one: one if isinstance(one, str) else "",
)
def test_the_limits_as_they_are(parts, words):
    with pytest.raises(TooLarge, match=words):
        read_office(pack(parts))


def test_the_address_of_a_link_can_be_long():
    """It is no part of the file, so nothing keeps it."""
    parts = book("<row><c><v>1</v></c></row>")
    rels = "xl/_rels/workbook.xml.rels"
    link = f"Id='x' Type='{LINK}/hyperlink' Target='https://example.com/{'a' * 5000}'"
    end = "</Relationships>"
    row = f"<Relationship {link} TargetMode='External'/>{end}"
    assert read(parts | {rels: parts[rels].replace(end, row)}) == read(parts)


def test_a_large_file_that_office_can_save():
    """A drawing in a document can be one tag of some MB, and a sheet can go down to its
    last row."""
    drawing = f"<w:r><w:pict w:a='{'x' * 5_000_000}'/></w:r>"
    assert paragraphs(f"<w:p>{run('a')}{drawing}</w:p>") == read(docx(["a"]))
    last = cells("<row r='1048576'><c r='XFD1048576'><v>1</v></c></row>")
    assert last.count == 1
