"""Validates an OCFL 1.1 storage root: https://ocfl.io/1.1/spec/

This knows OCFL and nothing of Mekoria. Each message ends with the code that
OCFL gives the error or the warning.
"""

import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from itertools import islice
from typing import Protocol

from mekoria.bag import Bag
from mekoria.errors import NotIJson
from mekoria.values import is_real_date, parse

ROOT_DECLARATION = "0=ocfl_1.1"
OBJECT_DECLARATION = "0=ocfl_object_1.1"
INVENTORY = "inventory.json"
INVENTORY_TYPE = "https://ocfl.io/1.1/spec/#inventory"
ALGORITHMS = {"sha512": 128, "sha256": 64}
_FIXITY = {
    "md5": "md5",
    "sha1": "sha1",
    "sha256": "sha256",
    "sha512": "sha512",
    "blake2b-512": "blake2b",
}
_KEYS = {"id", "type", "digestAlgorithm", "head", "contentDirectory"}
_KEYS |= {"fixity", "manifest", "versions"}
_VERSION_NAME = re.compile("v[0-9]+")
_CREATED = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt]([01][0-9]|2[0-3]):[0-5][0-9]:([0-5][0-9]|60)"
    r"(\.[0-9]+)?([Zz]|[+-]([01][0-9]|2[0-3]):[0-5][0-9])"
)


Tell = Callable[[str, str], None]
"""Takes the path and the message of an error or a warning."""


class Say(Protocol):
    """Takes an error, as Tell does, and what it was compared with.

    by is the path of the inventory that the file at the path does not agree
    with. The inventory can be the one that is wrong. about is the version that
    two inventories do not agree on.
    """

    def __call__(
        self, path: str, message: str, by: str = "", about: str = "", /
    ) -> None: ...


class Tree:
    """The files of a storage root that can be spread over several bags."""

    def __init__(self, bags: Iterable[Bag], prefix: str) -> None:
        self.files: dict[str, tuple[Bag, str]] = {}
        self.directories: dict[str, set[str]] = defaultdict(set)
        """The names of the directories in each directory. The root is ""."""
        self.names: dict[str, set[str]] = defaultdict(set)
        """The names of the files in each directory."""
        self._order: dict[int, int] = {}
        for bag in bags:
            self._order[id(bag)] = len(self._order)
            for name in bag.files:
                if name.startswith(prefix):
                    path = name.removeprefix(prefix)
                    self.files[path] = (bag, name)
                    parent, _, last = path.rpartition("/")
                    self.names[parent].add(last)
            for name in bag.directories:
                if name.startswith(prefix):
                    parent, _, last = name.removeprefix(prefix).rpartition("/")
                    self.directories[parent].add(last)

    def read(self, path: str) -> bytes:
        bag, name = self.files[path]
        return bag.read(name)

    def digest(self, path: str, algorithm: str = "sha512") -> str:
        bag, name = self.files[path]
        return bag.digest(name, algorithm)

    def later(self, one: str, other: str) -> str:
        """Return the file whose bag was given later, or the first if it is one."""
        place = [self._order[id(self.files[path][0])] for path in (one, other)]
        return other if place[1] > place[0] else one

    def below(self, directory: str) -> list[str]:
        """Return the path of every file in a directory and those in it."""
        found, waiting = [], [directory]
        while waiting:
            here = waiting.pop()
            found += [join(here, name) for name in self.names.get(here, ())]
            waiting += [join(here, name) for name in self.directories.get(here, ())]
        return found


def join(directory: str, name: str) -> str:
    return f"{directory}/{name}" if directory else name


class NotAnInventory(Exception):
    """An inventory cannot be used. Its errors were reported."""


def object_roots(tree: Tree, fail: Tell) -> list[str]:
    """Return the directory of each object, and report what is in none."""
    found, waiting = [], [""]
    while waiting:
        here = waiting.pop()
        names = tree.names.get(here, set())
        if here and any(name.startswith("0=ocfl_object_") for name in names):
            found.append(here)
            continue
        if here:
            for name in names:
                fail(join(here, name), "the file is not part of an object (E072)")
        inside = tree.directories.get(here, set())
        if here and not names and not inside:
            fail(here, "the directory is empty (E073)")
        waiting += [join(here, name) for name in inside if here or name != "extensions"]
    return sorted(found)


def check_root(tree: Tree, fail: Tell) -> None:
    """Check the files at the top of the storage root."""
    declarations = [name for name in tree.names.get("", ()) if name[:2] == "0="]
    if declarations != [ROOT_DECLARATION]:
        fail(ROOT_DECLARATION, "the root does not have this one declaration (E076)")
    elif tree.read(ROOT_DECLARATION) != b"ocfl_1.1\n":
        fail(ROOT_DECLARATION, "its text is not its name's value (E080)")
    if "ocfl_layout.json" in tree.files:
        bag, _ = tree.files["ocfl_layout.json"]
        try:
            layout = parse(tree.read("ocfl_layout.json"), bag.limits)
            good = isinstance(layout, dict) and layout.keys() == {
                "extension",
                "description",
            }
        except NotIJson:
            good = False
        if not good:
            message = "it is not an object with an extension and a description (E070)"
            fail("ocfl_layout.json", message)
    for name in tree.names.get("extensions", ()):
        fail(f"extensions/{name}", "extensions can have directories only (E112)")


def read_inventory(tree: Tree, path: str, fail: Tell) -> dict:
    """Return an inventory whose structure is right, or raise NotAnInventory."""
    bad = False

    def error(message: str) -> None:
        nonlocal bad
        bad = True
        fail(path, message)

    bag, _ = tree.files[path]
    try:
        inventory = parse(tree.read(path), bag.limits)
    except NotIJson as problem:
        error(f"{problem} (E033)")
        raise NotAnInventory from None
    if not isinstance(inventory, dict):
        error("it is not a JSON object (E033)")
        raise NotAnInventory
    for key in sorted(inventory.keys() - _KEYS):
        error(f"it has the key {key[:60]!r} (E102)")
    for key in ("id", "type", "digestAlgorithm", "head"):
        if not isinstance(inventory.get(key), str) or not inventory[key]:
            error(f"it has no {key} (E036)")
    for key in ("manifest", "versions"):
        if not isinstance(inventory.get(key), dict):
            error(f"it has no {key} object (E041)")
    if bad:
        raise NotAnInventory

    if inventory["type"] != INVENTORY_TYPE:
        error(f"its type is not {INVENTORY_TYPE} (E038)")
    if inventory["digestAlgorithm"] not in ALGORITHMS:
        error("its digestAlgorithm is not sha512 or sha256 (E025)")
        raise NotAnInventory
    content = inventory.get("contentDirectory", "content")
    if not isinstance(content, str) or "/" in content or content in ("", ".", ".."):
        error("its contentDirectory is not a directory name (E017)")
    _check_digests(inventory["manifest"], "manifest", error)
    _check_versions(inventory, error)
    if bad:
        raise NotAnInventory
    _check_fixity(inventory, error)
    if bad:
        raise NotAnInventory
    return inventory


def _is_path(path: object) -> bool:
    return isinstance(path, str) and not {"", ".", ".."} & set(path.split("/"))


def _check_paths(paths: list[str], what: str, error: Callable[[str], None]) -> None:
    known = set(paths)
    if len(known) != len(paths):
        error(f"{what} lists a path twice (E095, E101)")
    # In this order, the paths inside a path come right after it.
    ordered = sorted(f"{path}/" for path in known)
    for path, after in zip(ordered, ordered[1:], strict=False):
        if after.startswith(path):
            error(f"in {what}, {after[:-1]} is inside another file (E095, E101)")


def _check_digests(block: dict, what: str, error: Callable[[str], None]) -> None:
    """Check an object that maps digests to lists of paths."""
    if len({digest.lower() for digest in block}) != len(block):
        error(f"{what} has a digest twice (E096)")
    paths = []
    for digest, listed in block.items():
        if not isinstance(listed, list) or not listed:
            error(f"{what} has no list of paths for {digest[:16]} (E092)")
        elif not all(map(_is_path, listed)):
            error(f"{what} has a path that is not allowed (E052, E099)")
        else:
            paths += listed
    _check_paths(paths, what, error)


def _check_versions(inventory: dict, error: Callable[[str], None]) -> None:
    versions, head = inventory["versions"], inventory["head"]
    names = sorted(versions, key=lambda name: (len(name.lstrip("v0")), name))
    if not names:
        error("it has no version (E008)")
        return
    width = len(names[0])
    padded = names[0].startswith("v0")
    for number, name in enumerate(names, start=1):
        wanted = f"v{number:0{width - 1}d}" if padded else f"v{number}"
        if name != wanted:
            error(f"it has {name[:20]!r} where {wanted} must be (E009, E010)")
            return
    if head != names[-1]:
        error("its head is not its last version (E040)")

    used = set()
    for name, block in versions.items():
        if not isinstance(block, dict):
            error(f"{name} is not an object (E047)")
            continue
        for key in block.keys() - {"created", "state", "message", "user"}:
            error(f"{name} has the key {key[:60]!r} (E102)")
        created = block.get("created")
        if (
            not isinstance(created, str)
            or not _CREATED.fullmatch(created)
            or not is_real_date(created)
        ):
            error(f"{name} has no RFC 3339 time as created (E048, E049)")
        if not isinstance(block.get("message", ""), str):
            error(f"the message of {name} is not a string (E094)")
        user = block.get("user", {"name": "-"})
        if not isinstance(user, dict) or not isinstance(user.get("name"), str):
            error(f"the user of {name} has no name (E054)")
        if not isinstance(block.get("state"), dict):
            error(f"{name} has no state object (E048)")
            continue
        _check_digests(block["state"], f"the state of {name}", error)
        used |= block["state"].keys()
    known = inventory["manifest"].keys()
    if used - known:
        error("a state has a digest that the manifest does not have (E050)")
    if known - used:
        error("the manifest has a digest that no state has (E107)")


def _check_fixity(inventory: dict, error: Callable[[str], None]) -> None:
    fixity = inventory.get("fixity", {})
    if not isinstance(fixity, dict):
        error("its fixity is not an object (E111)")
        raise NotAnInventory
    for algorithm, block in fixity.items():
        if not isinstance(block, dict):
            error(f"its fixity for {algorithm[:60]!r} is not an object (E057)")
            raise NotAnInventory
        _check_digests(block, f"the fixity for {algorithm[:60]!r}", error)


def check_object(tree: Tree, root: str, fail: Say, warn: Tell) -> dict | None:
    """Check one object. Return its inventory, if it can be used."""
    names = tree.names[root]
    if [name for name in names if name[:2] == "0="] != [OBJECT_DECLARATION]:
        fail(root, f"it does not have {OBJECT_DECLARATION} alone (E003)")
    elif tree.read(join(root, OBJECT_DECLARATION)) != b"ocfl_object_1.1\n":
        path = join(root, OBJECT_DECLARATION)
        fail(path, "its text is not its name's value (E007)")
    path = join(root, INVENTORY)
    if path not in tree.files:
        fail(path, "the object has no inventory (E063)")
        return None
    try:
        inventory = read_inventory(tree, path, fail)
    except NotAnInventory:
        return None
    algorithm = inventory["digestAlgorithm"]
    sidecar = f"{INVENTORY}.{algorithm}"
    check_sidecar(tree, path, algorithm, fail)
    if algorithm != "sha512":
        warn(path, "digestAlgorithm is not sha512 (W004)")
    if not re.match("[A-Za-z][A-Za-z0-9+.-]*:", inventory["id"]):
        warn(path, "id is not a URI (W005)")

    for name in sorted(names - {INVENTORY, sidecar}):
        if name[:2] != "0=":
            fail(join(root, name), "an object cannot have this file (E001)")
    versions = inventory["versions"]
    directories = tree.directories.get(root, set())
    for name in sorted(directories - versions.keys() - {"logs", "extensions"}):
        message = "an object cannot have this directory (E001, E046)"
        fail(join(root, name), message, path)
    for name in sorted(tree.names.get(join(root, "extensions"), ())):
        path_there = f"{root}/extensions/{name}"
        fail(path_there, "extensions can have directories only (E067)")
    states = _states(inventory)
    content = inventory.get("contentDirectory", "content")
    stored = {
        name: [
            path.removeprefix(f"{root}/")
            for path in tree.below(join(join(root, name), content))
        ]
        for name in versions
    }
    for name in versions:
        if name not in directories:
            fail(join(root, name), "the version has no directory (E010)")
            continue
        own = _check_version_directory(tree, root, name, inventory, states, fail, warn)
        if own and own.get("contentDirectory", "content") == content:
            # One file that it leaves out is enough to report. All of them, for
            # each inventory, can be many more than the inventories hold.
            place = join(join(root, name), INVENTORY)
            _check_content(tree, root, place, own, stored, fail, most=1)
    _check_content(tree, root, path, inventory, stored, fail)
    if next(iter(versions)).startswith("v0"):
        warn(path, "its version names have leading zeros (W001)")
    for name, block in versions.items():
        missing = [key for key in ("message", "user") if key not in block]
        if missing:
            warn(path, f"{name} has no {' and no '.join(missing)} (W007)")
    return inventory


def check_sidecar(tree: Tree, path: str, algorithm: str, fail: Tell) -> None:
    sidecar = f"{path}.{algorithm}"
    if sidecar not in tree.files:
        fail(sidecar, "the inventory has no digest file (E058)")
        return
    text = tree.read(sidecar)
    match = re.fullmatch(rb"([0-9a-fA-F]+)[ \t]+inventory\.json\r?\n?", text)
    if not match:
        fail(sidecar, "it is not a digest and inventory.json (E061)")
    elif match[1].decode().lower() != tree.digest(path, algorithm):
        # The export at fault gave one of the two files and not the other.
        message = "the inventory and its digest file do not agree (E060)"
        fail(tree.later(sidecar, path), message)


def _check_version_directory(
    tree: Tree,
    root: str,
    name: str,
    inventory: dict,
    states: dict[str, dict],
    fail: Say,
    warn: Tell,
) -> dict | None:
    """Check the directory of one version. Return the inventory in it, if it can
    be used and is not the newest one."""
    directory = join(root, name)
    path = join(directory, INVENTORY)
    allowed = {INVENTORY}
    earlier = None
    if path in tree.files:
        try:
            own = read_inventory(tree, path, fail)
        except NotAnInventory:
            own = None
        if own:
            allowed.add(f"{INVENTORY}.{own['digestAlgorithm']}")
            check_sidecar(tree, path, own["digestAlgorithm"], fail)
            if name != inventory["head"]:
                _compare(root, name, own, inventory, states, fail, warn)
                earlier = own
            elif tree.digest(path) != tree.digest(join(root, INVENTORY)):
                fail(path, "it is not the inventory of the object root (E064)")
        else:
            allowed |= {f"{INVENTORY}.{algorithm}" for algorithm in ALGORITHMS}
    else:
        warn(directory, "the version directory has no inventory (W010)")
    for other in sorted(tree.names.get(directory, set()) - allowed):
        message = "a version directory cannot have this file (E015)"
        fail(join(directory, other), message)
    content = inventory.get("contentDirectory", "content")
    inside = tree.directories.get(directory, set())
    for other in sorted(inside - {content}):
        warn(join(directory, other), "it is not the content directory (W002)")
    if content in inside:
        _check_not_empty(tree, join(directory, content), fail, warn)
    return earlier


def _check_not_empty(tree: Tree, content: str, fail: Tell, warn: Tell) -> None:
    waiting = [content]
    while waiting:
        here = waiting.pop()
        inside = tree.directories.get(here, set())
        if not inside and not tree.names.get(here):
            if here == content:
                warn(here, "the content directory is empty (W003)")
            else:
                fail(here, "the directory is empty (E024)")
        waiting += [join(here, name) for name in inside]


def _states(inventory: dict) -> dict[str, dict[str, frozenset[str]]]:
    """Return the files of each version: each logical path with the content paths
    of its bytes, which do not depend on the digest algorithm."""
    manifest = {
        digest: frozenset(paths) for digest, paths in inventory["manifest"].items()
    }
    return {
        name: {
            path: manifest[digest]
            for digest, paths in block["state"].items()
            for path in paths
        }
        for name, block in inventory["versions"].items()
    }


def _compare(
    root: str,
    name: str,
    own: dict,
    newest: dict,
    states: dict[str, dict],
    fail: Say,
    warn: Tell,
) -> None:
    """Compare an earlier version's inventory with the newest one."""
    path = join(join(root, name), INVENTORY)
    by = join(root, INVENTORY)
    if own["id"] != newest["id"]:
        fail(path, "its id is not that of the object (E110)", by)
    if own["head"] != name:
        fail(path, f"its head is not {name} (E040)")
        return
    default = "content"
    if own.get("contentDirectory", default) != newest.get("contentDirectory", default):
        fail(path, "its contentDirectory is not that of the object (E020)", by)
    own_states = _states(own)
    for version, block in own["versions"].items():
        before, now = own_states[version], states[version]
        same = before.keys() == now.keys() and all(
            # A later version can add a copy of the same bytes.
            before[logical] <= now[logical]
            for logical in before
        )
        if not same:
            message = f"its state of {version} is not that of the object (E066)"
            fail(path, message, by, version)
        later = newest["versions"][version]
        if any(block.get(key) != later.get(key) for key in ("created", "message")):
            warn(path, f"its {version} differs from that of the object (W011)")


def _check_content(
    tree: Tree,
    root: str,
    by: str,
    inventory: dict,
    stored: dict[str, list[str]],
    fail: Say,
    most: int | None = None,
) -> None:
    """Compare an inventory with the content files, which stored has by version.

    by is the inventory's path, and most is how many files that it leaves out
    are reported.
    """
    content = inventory.get("contentDirectory", "content")
    listed = set()
    for digest, paths in inventory["manifest"].items():
        for path in paths:
            listed.add(path)
            full = join(root, path)
            parts = path.split("/")
            if len(parts) < 3 or parts[0] not in inventory["versions"]:
                fail(full, "the manifest lists a path in no version (E042)", by)
            elif parts[1] != content:
                fail(full, "the manifest lists a path outside the content (E042)", by)
            elif full not in tree.files:
                fail(full, "the manifest lists a file that is not there (E092)", by)
            elif tree.digest(full, inventory["digestAlgorithm"]) != digest.lower():
                fail(full, "its digest is not the one in the manifest (E092)", by)
    left_out = (
        path
        for name in inventory["versions"]
        for path in stored.get(name, ())
        if path not in listed
    )
    for path in islice(left_out, most):
        fail(join(root, path), "the manifest does not list the file (E023)", by)
    for algorithm, block in inventory.get("fixity", {}).items():
        for digest, paths in block.items():
            for path in paths:
                full = join(root, path)
                if path not in listed:
                    fail(full, "fixity lists a path that the manifest does not (E057)")
                elif algorithm in _FIXITY and full in tree.files:
                    if tree.digest(full, _FIXITY[algorithm]) != digest.lower():
                        fail(full, f"its {algorithm} in fixity is wrong (E093)")
