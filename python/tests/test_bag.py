"""The names of content files, and what an inventory says of them."""

import re
import sys

import pytest
import spec_support
from spec_support import SCHEMAS, UUID_V5, UUID_V7

from mekoria import bag
from mekoria.bag import Stored, content_file, is_content_file, stored_contents

NAMES = [
    *("見積書_v3.xlsx", "a b", ".hidden", "con1", "CONSOLE", "com0", "com¹x", "a"),
    *("CON", "con.txt", "Aux", "nul.", "COM1", "lpt9.doc", "com¹", "CONIN$", "conın$"),
    *("nul .txt", "Lpt²  .a.b", "nul a.txt", " nul.txt", "conin$ .", "nul\u3000.a"),
    *("conout$.x", "", ".", "..", "a.", "a ", "a/b", "a\\b", "a%b", "a:b", "a?"),
    *("a\n", "\x7f", "a\x00", "x" * 255, "x" * 256, "a\u0085", "\u00a0", "prn "),
    *("\u0085a", "a\u2028b", "a\u2029b", "a\u200b", "\u3000a", "a\u3000b"),
    *(f"a{space}" for space in "\u00a0\u1680\u2000\u200a\u202f\u205f\u3000"),
    *("見" * 85, "見" * 85 + "a"),
]


@pytest.mark.parametrize("name", NAMES)
def test_file_names_agree_with_the_schema(name):
    allowed = spec_support.is_content_file(name)
    assert is_content_file(name) == allowed
    assert content_file(name) == (name if allowed else "content")


def test_every_character_of_a_file_name_agrees_with_the_schema():
    form = SCHEMAS["common.schema.json"]["$defs"]["content_file"]
    patterns = [re.compile(one["pattern"]) for one in form["not"]["anyOf"]]
    for character in map(chr, range(sys.maxunicode + 1)):
        for name in (f"a{character}b", f"a{character}"):
            is_refused = any(pattern.search(name) for pattern in patterns)
            assert bool(bag._BAD_FILE_NAME.search(name)) == is_refused, ascii(name)


def test_a_filename_in_another_normalization_form_is_not_used():
    """A reader accepts it, and some file systems would change it."""
    assert is_content_file("e\u0301.txt")
    assert content_file("e\u0301.txt") == "content"
    assert content_file("\u00e9.txt") == "\u00e9.txt"
    assert content_file(None) == "content"


def test_a_name_that_is_not_unicode_text():
    """A file system can give such a name, and no record can."""
    assert is_content_file("a\udce9") == (len(b"a\xed\xb3\xa9") <= 255)
    assert not is_content_file("\udce9" * 86)


def block(message, state) -> dict:
    return {"message": message, "state": state, "created": "x"}


def test_where_an_inventory_has_the_content_of_each_version():
    inventory = {
        "versions": {
            "v1": block(UUID_V5, {"00": ["a.txt"]}),
            "v2": block(UUID_V7, {}),
            "v10": block("another", {"00": ["content"]}),
        }
    }
    assert stored_contents(inventory) == {
        UUID_V5: Stored("v1", "a.txt"),
        UUID_V7: Stored("v2", None),
        "another": Stored("v10", "content"),
    }


@pytest.mark.parametrize(
    "state",
    [
        {"00": ["a", "b"]},
        {"00": ["a"], "11": ["b"]},
        {"00": []},
        {"00": "a"},
        {"00": [1]},
        {"00": None},
        {"00": ["a"], "11": 1},
    ],
)
def test_a_version_that_does_not_have_one_file(state):
    inventory = {"versions": {"v1": block(UUID_V5, state)}}
    assert stored_contents(inventory) == {UUID_V5: Stored("v1", None)}


@pytest.mark.parametrize(
    "inventory",
    [
        *(None, 1, "x", [], {}, {"versions": None}, {"versions": ["v1"]}),
        *({"versions": {"v1": one}} for one in (None, [], {}, {"message": UUID_V5})),
        *({"versions": {"v1": block(one, {})}} for one in (None, 1, [UUID_V5])),
        {"versions": {"v1": block(UUID_V5, [])}},
        *(
            {"versions": {name: block(UUID_V5, {})}}
            for name in ("v0", "v01", "1", "V1", "v1 ", "v1\n", "../v1", "", "v１")
        ),
    ],
)
def test_an_inventory_that_gives_no_version(inventory):
    assert stored_contents(inventory) == {}


def test_the_first_of_two_versions_with_one_message_counts():
    """Section 7.2 gives each Version one OCFL version."""
    first, second = block(UUID_V5, {"00": ["a"]}), block(UUID_V5, {"00": ["b"]})
    found = stored_contents({"versions": {"v1": first, "v2": second}})
    assert found == {UUID_V5: Stored("v1", "a")}
