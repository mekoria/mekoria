"""What the name of a file says about its version."""

import time

import pytest

from mekoria_core.names import (
    full_date,
    is_office,
    is_older,
    read_name,
    version_number,
)

NUMBERS = (version_number,)
BOTH = (version_number, full_date)


def cut(rule, name):
    mark = rule(name)
    return mark and name[slice(*mark)]


@pytest.mark.parametrize(
    ("name", "mark"),
    [
        ("見積書_v2", "v2"),
        ("v2_見積書", "v2"),
        ("見積書v2", "v2"),
        ("q ver.2.1", "ver.2.1"),
        ("q ver. 2", "ver. 2"),
        ("e-tax ver16x", "ver16x"),
        ("q version 3", "version 3"),
        ("q_rev3", "rev3"),
        ("q revision 3", "revision 3"),
        ("q_第2版", "第2版"),
        ("q_第1.0版", "第1.0版"),
        ("q_初版", "初版"),
        # The last one counts, and is cut first.
        ("v1_q_v2", "v2"),
        ("q_v2-20260901", "v2"),
        ("q_v2-3", "v2-3"),
    ],
)
def test_a_version_number(name, mark):
    assert cut(version_number, name) == mark


@pytest.mark.parametrize(
    "name",
    ["r7", "a3版", "windows10版", "2026版", "2版", "q_2", "q(1)", "q_reva", "q_v2a"]
    + ["q_v-2", "tv2", "q_最初版", "q_当初版", "q_最新版", "qⅤ1", "q②", "20260901", ""],
)
def test_no_version_number(name):
    assert version_number(name) is None


@pytest.mark.parametrize(
    ("name", "mark"),
    [
        ("20260901_見積書", "20260901"),
        ("q_2026-09-01", "2026-09-01"),
        ("q 2026.09.01", "2026.09.01"),
        ("q_2026年9月1日", "2026年9月1日"),
        ("20260901-20260907", "20260907"),
        # The last one is no day.
        ("20260901_20260231", "20260901"),
        ("q_202609", None),
        ("q_0901", None),
        ("q_260901", None),
        ("q_20260231", None),
        ("q_2026年2月30日", None),
        ("q_2026-0901", None),
        ("q_120260901", None),
        ("q_202609011", None),
        ("q_19990901", None),
    ],
)
def test_a_full_date(name, mark):
    assert cut(full_date, name) == mark


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("見積書_v2.xlsx", "見積書_v10.xlsx"),
        ("見積書_v2.xlsx", "見積書.xlsx"),
        ("見積書_v2.xls", "見積書_V3.XLSX"),
        ("見積書_v2.xlsx", "見積書_ｖ３.xlsm"),
        ("見積書_v2.docm", "見積書 第3版.doc"),
        ("見積書_v2_A社.xlsx", "見積書-A社.xlsx"),
        ("見積書(v2).xlsx", "見積書【第3版】.xlsx"),
        ("見積書 ( v2 ).xlsx", "見積書「v3」.xlsx"),
        ("v2 見積書.xlsx", "見積書.v3.xlsx"),
        # What keyboards give for a hyphen.
        *((f"見積書{one}v2_A社.xlsx", "見積書v3-A社.xlsx") for one in "-‐‑‒–—―−－"),
    ],
)
def test_one_series(one, other):
    first, second = read_name(one, NUMBERS), read_name(other, NUMBERS)
    assert first and second
    assert first.series == second.series and first.whole != second.whole


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("見積書_v2.xlsx", "請求書_v3.xlsx"),
        ("見積書_v2.xlsx", "見積書_v3.docx"),
        ("見積書_1.xlsx", "見積書_2.xlsx"),
        ("見積書_20260901.xlsx", "見積書_20260908.xlsx"),
        ("見積書_v2-20260901.xlsx", "見積書_v3-20260908.xlsx"),
        ("見積書(1)_v2.xlsx", "見積書_v2.xlsx"),
        ("図Ⅴ1.xlsx", "図Ⅴ2.xlsx"),
    ],
)
def test_two_series(one, other):
    first, second = read_name(one, NUMBERS), read_name(other, NUMBERS)
    assert first and second and first.series != second.series


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("様式1-1.xlsx", "様式1.1.xlsx"),
        ("ＡＢＣ.xlsx", "abc.xlsx"),
        ("面積10².xlsx", "面積102.xlsx"),
        ("見積書_v2.xlsx", "見積書 V2.xls"),
    ],
)
def test_names_that_are_the_same(one, other):
    """No mark tells the two from each other."""
    assert read_name(one, NUMBERS) == read_name(other, NUMBERS)


@pytest.mark.parametrize(
    "name",
    ["v2.xlsx", "第2版.xlsx", "2026_v2.xlsx", "_v2_.docx", ".xlsx", "xlsx", ""]
    + ["見積書_v2.pdf", "見積書_v2", "見積書_v2.xlsx.zip", "見積書_v2.xlsb"],
)
def test_a_name_in_no_series(name):
    assert read_name(name, NUMBERS) is None


def test_several_marks_and_rules():
    def words(name):
        """What a rule pack can look like."""
        at = [(name.find(one), len(one)) for one in ("最新版", "final") if one in name]
        return (min(at)[0], sum(min(at))) if at else None

    rules = (*BOTH, words)
    for name in (
        "見積書.xlsx",
        "見積書_20260901_v2_最新版.xlsx",
        "20260901_見積書(final).xlsx",
        "【最新版】見積書 Ver.2 2026年9月1日 FINAL.xlsx",
    ):
        found = read_name(name, rules)
        assert found and found.series == "workbook 見積書"
    dated = read_name("見積書_20260901_v2.xlsx", NUMBERS)
    assert dated and dated.series == "workbook 見積書_20260901"
    # Without a rule, no file is another version of a file.
    plain = read_name("見積書_v2.xlsx", ())
    assert plain == ("workbook 見積書_v2", "見積書_v2")


@pytest.mark.parametrize(
    "mark", [(0, 0), (3, 3), (2, 1), (-3, 4), (0, -1), (0, 99), (1, 2), (1, 3)]
)
def test_a_rule_that_returns_no_mark(mark):
    """`q_-2` has two separators. A rule that only cuts these could go on forever."""
    with pytest.raises(ValueError, match="a name rule returned"):
        read_name("q_-2.xlsx", (lambda name: mark if name == "q_-2" else None,))


def test_an_error_of_a_rule():
    with pytest.raises(ZeroDivisionError):
        read_name("q.xlsx", (lambda name: 1 // 0,))


@pytest.mark.parametrize(
    "stem",
    ["v2_" * 80, "(" * 250, "_" * 250, "v" * 250, "第1" * 120, "(_" * 120 + "v2"],
)
def test_a_long_name(stem):
    start = time.perf_counter()
    read_name(f"{stem}.xlsx", BOTH)
    assert time.perf_counter() - start < 0.5


def test_a_name_that_is_too_long():
    assert read_name("q" * 250 + ".xlsx", NUMBERS)
    assert read_name("q" * 251 + ".xlsx", NUMBERS) is None


@pytest.mark.parametrize(
    ("name", "other", "is_so"),
    [
        ("q_v2", "q_v3", True),
        ("q_v3", "q_v2", False),
        ("q_v9", "q_v10", True),
        ("q_v2.9", "q_v2.10", True),
        ("q_v2", "q_第3版", True),
        ("q_初版", "q_第2版", True),
        ("q_第2版", "q_初版", False),
        ("q_初版", "q_v1", False),
        ("q_v1", "q_初版", False),
        # Only one has a number.
        ("q", "q_v2", True),
        ("q_v2", "q", False),
        ("q", "q", False),
        ("q_v3", "q_v3_修正版", False),
        ("q_20260901", "q_20260908", True),
        ("q_20260908", "q_20260901", False),
        ("q_v2_20260901", "q_v2_20260908", True),
        # The number comes first.
        ("q_v3_20260901", "q_v2_20260908", False),
        # The first of several counts most.
        ("q_v1_rev3", "q_v2_rev1", True),
        ("q_v2_rev1", "q_v1_rev3", False),
        ("q_v2_rev1", "q_v2_rev3", True),
        ("第1版_v5_q", "第2版_v1_q", True),
        ("第2版_v1_q", "第1版_v5_q", False),
        ("q_v2", "q_v2_rev1", True),
        ("q_v2_rev1", "q_v2", False),
        ("q_20260901-20260907", "q_20260908-20260907", True),
    ],
)
def test_what_the_names_say_about_the_order(name, other, is_so):
    assert is_older(f"{name}.xlsx", f"{other}.xls") is is_so


def test_is_office():
    assert all(map(is_office, ("a.xlsx", "a.XLSM", "a.b.xls", "a.docx", "a.docm")))
    assert is_office("a.doc")
    assert not any(map(is_office, ("a.pdf", "xlsx", "a", "", "a.xlsx.zip", "a.xlsx ")))
