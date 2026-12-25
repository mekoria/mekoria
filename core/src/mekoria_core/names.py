"""What the name of a file says about its version.

`見積書_v2.xlsx` and `見積書_v3.xlsx` are two files, and often two versions of one.
A name rule finds a version mark in a name, such as `v2`. `read_name` cuts the marks
out. Files with the same rest can be of one series, and only a person knows whether they
are.

    Texts(store)                                       # `version_number` only
    Texts(store, names=(version_number, full_date))    # dates too

A rule is a function, so anybody can write one, such as for the words of a company:

    def newest(name):
        at = name.find("最新版")
        return None if at < 0 else (at, at + 3)
"""

import re
import unicodedata
from collections.abc import Callable, Collection
from datetime import date
from typing import NamedTuple

type NameRule = Callable[[str], tuple[int, int] | None]
"""Gets the name of a file without its ending, in NFKC and in lower case. Returns where
a version mark starts and where it ends, or None. The mark needs a character that is no
separator. A name can have several marks: the rule is called again until it returns
None."""

_KINDS = {
    ".xlsx": "workbook",
    ".xlsm": "workbook",
    ".xls": "workbook",
    ".docx": "document",
    ".docm": "document",
    ".doc": "document",
}
_LONGEST = 255
"""How long a name can be that is read. No usual file system has longer ones, and the
time grows with the square of the length."""
_GAP = r"[\s_\-\u2010\u2012-\u2015\u2212.・]"
"""A separator. The numbers are those of dashes and of the minus sign: which of them a
person gets depends on the keyboard."""
_VERSION = re.compile(
    # Not the v of `TV2`, and not `v2a`. A number after a point or a hyphen has at most
    # three digits, so that the date of `v2-20260901` stays.
    r"(?<![a-z])(?:v|ver|version|rev|revision)[\s_.]{0,2}\d+"
    r"(?:[.\-]\d{1,3}(?!\d))*x?(?![a-z0-9])"
    # Not `A3版` and `2026版`, and not `最初版` and `当初版`.
    r"|第\d+(?:\.\d+)*版|(?<![最当])初版"
)
_DATE = re.compile(
    r"(?<!\d)(20\d\d)([-_./]?)(\d\d)\2(\d\d)(?!\d)"
    r"|(?<!\d)(20\d\d)年(\d{1,2})月(\d{1,2})日"
)
_FOLDED = re.compile("[^\u2150-\u218f\u2460-\u24ff]+")
"""What is folded: all but Roman numerals and numbers in circles. NFKC would make the
letter v of a five."""


def version_number(name: str) -> tuple[int, int] | None:
    """Find a version number, such as `v2`, `ver. 2.1`, `rev 3`, `第2版` or `初版`."""
    found = list(_VERSION.finditer(name))
    return found[-1].span() if found else None


def full_date(name: str) -> tuple[int, int] | None:
    """Find a day, such as `20260901`, `2026-09-01` or `2026年9月1日`."""
    for one in reversed(list(_DATE.finditer(name))):
        year, month, day = (one[1], one[3], one[4]) if one[1] else one.group(5, 6, 7)
        try:
            date(int(year), int(month), int(day))
        except ValueError:
            continue
        return one.span()
    return None


class Name(NamedTuple):
    """The name of a workbook or a document. All separators count as equal."""

    series: str
    """What kind of file it is, and the name without the version marks."""
    whole: str
    """The name with them."""


def is_office(filename: str) -> bool:
    """Whether a filename has the ending of a workbook or a document."""
    return _ending(filename) in _KINDS


def read_name(filename: str, rules: Collection[NameRule]) -> Name | None:
    """Return the name of a file, or None if it is in no series: it is no workbook and
    no document, no letter is left without the marks, or the name is too long.

    Raises ValueError if a rule returns what is no mark, and whatever a rule raises.
    """
    ending = _ending(filename)
    if ending not in _KINDS or len(filename) > _LONGEST:
        return None
    name = whole = _fold(filename)
    while mark := next(filter(None, (rule(name) for rule in rules)), None):
        start, end = mark
        # Each mark takes a character away that is no separator, so this ends.
        if not 0 <= start < end <= len(name) or not _plain(name[start:end]):
            raise ValueError(f"a name rule returned {mark} for {name!r}")
        name = _cut(name, start, end)
    if not any(map(str.isalpha, name)):
        return None
    return Name(f"{_KINDS[ending]} {_plain(name)}", _plain(whole))


def is_older(filename: str, other: str) -> bool:
    """Whether the names say that a file is older than another one of its series: its
    version number or its date is lower, or only the other one has one. If a name has
    several, the first one from the left that differs counts."""
    name, other = _fold(filename), _fold(other)
    for rule in version_number, full_date:
        mine, theirs = _numbers(name, rule), _numbers(other, rule)
        if mine and theirs and mine != theirs:
            return mine < theirs
        if theirs and not mine:
            return True
    return False


def _ending(filename: str) -> str:
    [_, dot, ending] = filename.rpartition(".")
    return dot + ending.lower()


def _fold(filename: str) -> str:
    """Return a filename without its ending, as the rules get it."""
    stem = filename.rpartition(".")[0]
    folded = _FOLDED.sub(lambda one: unicodedata.normalize("NFKC", one[0]), stem)
    return folded.casefold()


def _plain(name: str) -> str:
    """Return a name in which all separators are equal."""
    return re.sub(f"{_GAP}+", "_", name).strip("_")


def _cut(name: str, start: int, end: int) -> str:
    """Return a name without a mark, and without the brackets and separators around
    it."""
    name = f"{name[:start]}\0{name[end:]}"
    name = re.sub(rf"[(\[【「]{_GAP}*\0{_GAP}*[)\]】」]", "\0", name)
    return re.sub(rf"{_GAP}*\0{_GAP}*", "_", name).strip("_")


def _numbers(name: str, rule: NameRule) -> list[list[int]]:
    """Return the numbers of each mark that a rule of this module finds, from left to
    right."""
    found: list[list[int]] = []
    while mark := rule(name):
        numbers = [int(one) for one in re.findall(r"\d+", name[slice(*mark)])]
        # The rules find the last mark first. `初版`, the first edition, has no number.
        found.insert(0, numbers or [1])
        name = _cut(name, *mark)
    return found
