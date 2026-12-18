"""The OCFL checks alone, each by the code that OCFL gives the error or warning."""

import json
import re
import shutil

import pytest
from bag_writer import sha512, write, write_inventory

from mekoria.bag import Bag
from mekoria.validate.content import _is_as_it_was
from mekoria.validate.ocfl import Tree, check_object, check_root, object_roots
from mekoria.values import Limits

ONE, TWO = sha512(b"1"), sha512(b"2")


def inventory(head: int) -> dict:
    blocks = {
        "v1": {"created": "2026-11-01T09:00:00Z", "state": {ONE: ["a/b.txt"]}},
        "v2": {
            "created": "2026-11-02T09:00:00Z",
            "state": {ONE: ["a/b.txt"], TWO: ["c.txt"]},
        },
    }
    for block in blocks.values():
        block |= {"message": "m", "user": {"name": "n", "address": "mailto:n@x.jp"}}
    manifest = {ONE: ["v1/content/a/b.txt"], TWO: ["v2/content/c.txt"]}
    return {
        "id": "urn:example:1",
        "type": "https://ocfl.io/1.1/spec/#inventory",
        "digestAlgorithm": "sha512",
        "head": f"v{head}",
        "manifest": dict(list(manifest.items())[:head]),
        "versions": dict(list(blocks.items())[:head]),
    }


@pytest.fixture
def root(tmp_path):
    """A storage root with one object of two versions."""
    write(tmp_path / "0=ocfl_1.1", "ocfl_1.1\n")
    directory = tmp_path / "object"
    write(directory / "0=ocfl_object_1.1", "ocfl_object_1.1\n")
    write(directory / "v1/content/a/b.txt", b"1")
    write(directory / "v2/content/c.txt", b"2")
    write_inventory(directory / "v1", inventory(1))
    write_inventory(directory / "v2", inventory(2))
    write_inventory(directory, inventory(2))
    return tmp_path


def codes(root) -> tuple[set[str], set[str]]:
    """Return the codes of the errors and of the warnings."""
    failed, warned = [], []
    tree = Tree([Bag(root, Limits())], "")

    def fail(path, message, by="", about=""):
        failed.append(message)

    check_root(tree, fail)
    for directory in object_roots(tree, fail):
        check_object(tree, directory, fail, lambda path, text: warned.append(text))
    return tuple(set(re.findall("[EW][0-9]{3}", " ".join(x))) for x in (failed, warned))


def test_a_good_root_has_no_errors_and_no_warnings(root):
    assert codes(root) == (set(), set())


def test_a_name_can_start_with_another_name(root):
    value = inventory(2)
    value["versions"]["v2"]["state"] = {ONE: ["a"], TWO: ["a.txt", "a-/b", "ab"]}
    for directory in ("object", "object/v2"):
        write_inventory(root / directory, value)

    assert codes(root) == (set(), set())


def test_an_earlier_inventory_leaves_files_out(root):
    """The newest inventory lists two files of v1 that the one in v1 does not."""
    value = inventory(2)
    names = ["x1.txt", "x2.txt"]
    for name in names:
        write(root / "object/v1/content" / name, name)
        digest = sha512(name.encode())
        value["manifest"][digest] = [f"v1/content/{name}"]
        value["versions"]["v2"]["state"][digest] = [name]
    for directory in ("object", "object/v2"):
        write_inventory(root / directory, value)
    failed = []

    check_object(
        Tree([Bag(root, Limits())], ""),
        "object",
        lambda path, message, by="", about="": failed.append((path, message)),
        lambda path, message: None,
    )

    [(path, message)] = failed
    assert path in {f"object/v1/content/{name}" for name in names}
    assert "E023" in message


@pytest.mark.parametrize("place", ["", "versions/v1/"])
def test_a_long_key_is_shortened_in_a_message(place, root):
    value = inventory(2)
    put(place + "k" * 10_000, 1)(value)
    write_inventory(root / "object", value)
    failed = []

    def fail(path, message, by="", about=""):
        failed.append(message)

    check_object(Tree([Bag(root, Limits())], ""), "object", fail, fail)

    assert any("E102" in message for message in failed)
    assert all(len(message) < 200 for message in failed)


def grown(count: int) -> dict:
    """Return the inventory that the spec gives to an object at a version."""
    value = inventory(2)
    blocks = list(value["versions"].items())[:count]
    paths = [["v1/content/a/b.txt", "v2/content/a/b.txt"][:count], ["v2/content/c.txt"]]
    manifest = dict(zip([ONE, TWO][:count], paths, strict=False))
    return value | {
        "head": f"v{count}",
        "manifest": manifest,
        "versions": dict(blocks),
    }


def test_an_inventory_as_it_was_at_a_version():
    for count in (1, 2):
        assert _is_as_it_was(grown(count), grown(2), ["v1", "v2"], count)


@pytest.mark.parametrize(
    "change",
    [
        lambda own: own.update(id="urn:example:2"),
        lambda own: own.update(head="v2"),
        lambda own: own.update(fixity={}),
        lambda own: own.pop("manifest"),
        lambda own: own.update(manifest=[]),
        lambda own: own["manifest"].update({TWO: ["v1/content/c.txt"]}),
        lambda own: own["manifest"].update({ONE: ["v1/content/b.txt"]}),
        lambda own: own.update(versions=[]),
        lambda own: own["versions"].update(v2={"state": {}}),
        lambda own: own["versions"].update(v2=own["versions"].pop("v1")),
        lambda own: own["versions"]["v1"].update(message="other"),
        lambda own: own["versions"]["v1"].update(number=True),
    ],
)
def test_an_inventory_that_is_not_as_it_was(change):
    newest = grown(2)
    newest["versions"]["v1"]["number"] = 1
    own = grown(1)
    own["versions"]["v1"] = dict(newest["versions"]["v1"])
    assert _is_as_it_was(own, newest, ["v1", "v2"], 1)

    change(own)

    assert not _is_as_it_was(own, newest, ["v1", "v2"], 1)


def put(path: str, value):
    """Return a change to the inventory: `path` gets the value, or loses it."""
    *parents, last = path.split("/")

    def change(target: dict) -> None:
        for name in parents:
            target = target[name]
        if value is None:
            del target[last]
        else:
            target[last] = value

    return change


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (put("note", "x"), "E102"),
        (put("id", None), "E036"),
        (put("head", None), "E036"),
        (put("head", "v1"), "E040"),
        (put("head", "v3"), "E040"),
        (put("manifest", None), "E041"),
        (put("versions", []), "E041"),
        (put("versions", {}), "E008"),
        (put("type", "https://ocfl.io/1.0/spec/#inventory"), "E038"),
        (put("digestAlgorithm", "md5"), "E025"),
        (put("contentDirectory", "a/b"), "E017"),
        (put("fixity", []), "E111"),
        (put("fixity", {"md5": []}), "E057"),
        (put("fixity", {"md5": {"0" * 32: 5}}), "E092"),
        (put("fixity", {"md5": {"0" * 32: None}}), "E092"),
        (put("fixity", {"md5": {"0" * 32: "v1/content/a/b.txt"}}), "E092"),
        (put("fixity", {"md5": {"0" * 32: ["v1/content/a/b.txt"]}}), "E093"),
        (put("fixity", {"md5": {"0" * 32: ["v1/content/x"]}}), "E057"),
        (put(f"manifest/{ONE}", []), "E092"),
        (put(f"manifest/{ONE}", ["v1/content/../a"]), "E099"),
        (put(f"manifest/{ONE}", ["/v1/content/a"]), "E099"),
        (put(f"manifest/{ONE}", ["v1/content/x"]), "E092"),
        (put(f"manifest/{ONE}", ["v9/content/x"]), "E042"),
        (put(f"manifest/{ONE}", ["v1/other/x"]), "E042"),
        (put(f"manifest/{ONE}", ["v2/content/c.txt"]), "E101"),
        (put(f"manifest/{ONE}", None), "E050"),
        (put(f"manifest/{'0' * 128}", ["v1/content/y"]), "E107"),
        (put("versions/v2", None), "E040"),
        (put("versions/v2", "x"), "E047"),
        (put("versions/v1/created", "2026-11-01T09:00:00"), "E049"),
        (put("versions/v1/created", "2026-11-31T09:00:00Z"), "E049"),
        (put("versions/v1/message", 1), "E094"),
        (put("versions/v1/user", {"address": "x"}), "E054"),
        (put("versions/v1/state", None), "E048"),
        (put("versions/v1/note", "x"), "E102"),
        (put("versions/v2/state", {ONE: ["a", "a/b"]}), "E095"),
        (put("versions/v1/state", {ONE: ["other"]}), "E066"),
    ],
)
def test_inventory_errors(root, change, code):
    value = inventory(2)
    change(value)
    for directory in ("object", "object/v2"):
        write_inventory(root / directory, value)

    assert code in codes(root)[0]


def test_file_errors(root, tmp_path_factory):
    def remove(name):
        return lambda root: (root / name).unlink()

    def add(name, data="x"):
        return lambda root: write(root / name, data)

    def directory(name):
        return lambda root: (root / name).mkdir(parents=True)

    cases = [
        (remove("0=ocfl_1.1"), "E076"),
        (add("0=ocfl_1.1", "ocfl_1.1"), "E080"),
        (add("ocfl_layout.json", "[]"), "E070"),
        (add("extensions/x.txt"), "E112"),
        (add("stray/x.txt"), "E072"),
        (directory("stray"), "E073"),
        (remove("object/0=ocfl_object_1.1"), "E072"),
        (add("object/0=ocfl_object_1.1", "x"), "E007"),
        (add("object/0=ocfl_object_1.0", "x"), "E003"),
        (add("object/x.txt"), "E001"),
        (directory("object/v3"), "E046"),
        (add("object/extensions/x.txt"), "E067"),
        (remove("object/inventory.json"), "E063"),
        (add("object/inventory.json", "{"), "E033"),
        (add("object/inventory.json", "[]"), "E033"),
        (remove("object/inventory.json.sha512"), "E058"),
        (add("object/inventory.json.sha512", "x"), "E061"),
        (add("object/v1/inventory.json.sha512", f"{ONE} inventory.json\n"), "E060"),
        (add("object/v1/x.txt"), "E015"),
        (add("object/v1/content/x.txt"), "E023"),
        (add("object/v1/content/a/b.txt"), "E092"),
        (remove("object/v1/content/a/b.txt"), "E092"),
        (directory("object/v1/content/empty"), "E024"),
        (lambda root: shutil.rmtree(root / "object/v1"), "E010"),
    ]
    for number, (change, code) in enumerate(cases):
        copied = tmp_path_factory.mktemp("root") / "root"
        shutil.copytree(root, copied)
        change(copied)
        assert code in codes(copied)[0], (number, code)


def test_an_earlier_inventory_must_agree(root):
    for change, code in (
        (put("id", "urn:example:2"), "E110"),
        (put("contentDirectory", "data"), "E020"),
        (put("versions/v1/state", {ONE: ["other"]}), "E066"),
    ):
        value = inventory(1)
        change(value)
        write_inventory(root / "object/v1", value)
        assert code in codes(root)[0], code
    write_inventory(root / "object/v1", inventory(2))
    assert "E040" in codes(root)[0]


def test_the_head_must_have_the_inventory_of_the_object(root):
    value = inventory(2)
    value["versions"]["v2"]["message"] = "other"
    write_inventory(root / "object/v2", value)

    assert codes(root)[0] == {"E064"}


def test_warnings(root):
    (root / "object/v1/other").mkdir()
    assert codes(root) == (set(), {"W002"})
    (root / "object/v1/other").rmdir()

    value = inventory(2)
    del value["versions"]["v1"]["user"]
    value["versions"]["v1"]["message"] = "other"
    value["id"] = "no URI"
    for directory in ("object", "object/v2"):
        write_inventory(root / directory, value)
    write_inventory(root / "object/v1", inventory(1) | {"id": "no URI"})
    assert codes(root) == (set(), {"W005", "W007", "W011"})

    for path in (root / "object/v1").glob("inventory*"):
        path.unlink()
    assert codes(root) == (set(), {"W005", "W007", "W010"})


def test_a_path_from_an_inventory_is_never_opened(root):
    """A path that leads out of the bag is an error, and no file is read for it."""
    value = inventory(2)
    value["manifest"][ONE] = ["../../secret"]
    text = json.dumps(value)
    write(root / "object/inventory.json", text)

    assert "E099" in codes(root)[0]
