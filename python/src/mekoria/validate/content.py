"""The checks on content: spec section 7, and the content states of 6.6."""

import re
from bisect import bisect_left
from collections.abc import Set
from functools import cached_property
from hashlib import sha512
from itertools import islice, pairwise
from typing import NamedTuple

from mekoria.bag import (
    INVENTORY,
    LAYOUT,
    LAYOUT_CONFIG,
    LAYOUT_CONFIG_FILE,
    LAYOUT_FILE,
    OCFL_VERSION,
    Stored,
    content_place,
    inventory_name,
    is_content_file,
    object_directory,
    stored_contents,
    stored_name,
)
from mekoria.bag import OCFL as PREFIX
from mekoria.errors import LimitReached, NotIJson
from mekoria.validate.export import Export
from mekoria.validate.ocfl import (
    INVENTORY_TYPE,
    OBJECT_DECLARATION,
    ROOT_DECLARATION,
    Tree,
    check_object,
    check_root,
    check_sidecar,
    join,
    object_roots,
)
from mekoria.validate.report import Recorder
from mekoria.validate.run import UNREADABLE, Pointer, Run
from mekoria.values import canonical, parse

SIDECAR = f"{INVENTORY}.sha512"
NO_PLACE = "the layout has no place for this"
_NUMBERED = ("ocfl-layout", "ocfl-inventory", "ocfl-versions", "ocfl-state")
"""The checks that compare the versions of an object with the records. Only a part of
`ocfl-layout` does: whether the head is the last version of the export."""
_CHECKS = ("ocfl-valid", *_NUMBERED)
_ESCAPE = re.compile(r"\\(?:u([0-9a-fA-F]{4})|(.))", re.S)
_OBJECT_PATH = re.compile("([^/]{4})/([^/]{4})/([^/]+)")


def number_of(name: str) -> tuple[int, str]:
    """Return a key that sorts OCFL version names by number, of any length."""
    return len(name), name


class _Places:
    """Where the run has the content of its embedded Versions.

    No record says it. The inventory of the object does, in the export that holds
    the pointer record (section 7.2).
    """

    def __init__(self, run: Run) -> None:
        self.pointers: dict[str, list[Pointer]] = {}
        """The pointers of each Document's embedded Versions, in the order of seq."""
        self.lost: list[Pointer] = []
        """Those whose Document is not known: the run does not have the Version, and
        no inventory has its id."""
        self.stored: dict[str, Stored] = {}
        """What an inventory says of each Version, by the id of the Version."""
        self.unread: dict[str, str] = {}
        """Why it is not known where the content of a Version is, by its id."""
        self._documents: dict[str, str] = {}
        """The Document of each Version, by the id of the Version."""

        found = [one for one in run.pointers() if one.content["kind"] == "embedded"]
        found.sort(key=lambda pointer: pointer.record["seq"])
        known: dict[tuple[int, str], set[str]] = {}
        """The ids of the Versions, by the position of the export and the Document."""
        unknown: dict[int, set[str]] = {}
        """Those whose Document no record gives, by the position of the export."""
        for pointer in found:
            id, place = pointer.version_id, run.place[pointer.record["id"]]
            if pointer.version is None:
                unknown.setdefault(place, set()).add(id)
            else:
                self._documents[id] = pointer.version["document_id"]
                known.setdefault((place, self._documents[id]), set()).add(id)
        for (place, document), ids in known.items():
            reason = self._read(run.exports[place], document, ids)
            if reason:
                self.unread.update(dict.fromkeys(ids, reason))
        for place, ids in unknown.items():
            self._search(run.exports[place], ids)
        for pointer in found:
            document = self._documents.get(pointer.version_id)
            if document is None:
                self.lost.append(pointer)
            else:
                self.pointers.setdefault(document, []).append(pointer)

    def _search(self, export: Export, ids: set[str]) -> None:
        """Find the Versions whose Document no record gives: any object of the export
        can have them."""
        why = None
        for name in sorted(export.bag.files):
            document = name.removesuffix(f"/{INVENTORY}").rpartition("/")[2]
            if ids and name == inventory_name(document):
                reason = self._read(export, document, ids)
                why = why or reason
        if why:
            self.unread.update(dict.fromkeys(ids, why))

    def _read(self, export: Export, document: str, ids: set[str]) -> str | None:
        """Read where an object has the content of some Versions, and remove those
        that it has from ids.

        Returns why the inventory cannot be read, or None if it can, or if there is
        none.
        """
        name = inventory_name(document)
        if name not in export.bag.files:
            return None
        try:
            inventory = parse(export.bag.read(name), export.bag.limits)
        except NotIJson:
            return f"{name} is not JSON"
        except LimitReached as error:
            return str(error)
        for id, stored in stored_contents(inventory).items():
            if id in ids:
                ids.remove(id)
                self._documents[id] = document
                self.stored[id] = stored
        return None

    def name(self, pointer: Pointer) -> str | None:
        """Return the name in the bag of the content file of a Version, if an
        inventory gives one."""
        document = self._documents.get(pointer.version_id, "")
        return stored_name(document, self.stored.get(pointer.version_id))

    def files(self, pointer: Pointer) -> list[str]:
        """Return the names that the content file of a Version can have (section 7.3).

        It is one if the export that has the file chose an allowed one: the
        inventories of later exports repeat it.
        """
        stored = self.stored.get(pointer.version_id)
        chosen = stored.file if stored else None
        # Without the Version, it is not known what its filename is.
        filename = pointer.version.get("filename") if pointer.version else chosen
        names = ["content"]
        if filename not in (None, "content") and is_content_file(filename):
            names.insert(0, filename)
        return [chosen] if chosen is not None and chosen in names else names


def check_content(run: Run, report: Recorder) -> None:
    places = _Places(run)
    _check_states(run, places, report)
    if not all(export.has_content for export in run.exports):
        if any(export.has_content for export in run.exports):
            for export in run.exports:
                reason = "it needs series-scope"
                report.skip(_CHECKS, export.path, reason)
        return
    _Root(run, places, report).check()


def _check_states(run: Run, places: _Places, report: Recorder) -> None:
    """Give each Version its content state, and report it unless it is verified.

    A state is reported in the export that holds the pointer record, which is the
    one that must have the bytes, and with the id of the Version.
    """
    destroyed = set().union(*(export.destroyed for export in run.exports))
    for found in run.pointers():
        id, pointer, export = found.version_id, found.content, run.holder(found)
        must_have = pointer["kind"] == "embedded" and export.has_content
        name = places.name(found) if must_have else None
        has_bytes = name in export.bag.files
        why = places.unread.get(id) if must_have and not has_bytes else None
        if why:
            # A Tombstone explains why bytes are missing, and not why they are wrong.
            checks = ("content-corrupt", "content-missing")
            checks = checks[:1] if id in export.destroyed else checks
            report.skip(checks, export.path, why)

        def say(method, check: str, message: str, export=export, id=id):
            method(check, export.path, id, message)

        if has_bytes and f"sha512:{export.bag.digest(name)}" != pointer["digest"]:
            message = f"{name} does not have the digest of the Version"
            say(report.fail, "content-corrupt", message)
        elif must_have and not has_bytes and id not in export.destroyed:
            if export.complete and not why:
                message = f"{name} is not there"
                if name is None:
                    message = "no inventory has a file for its content"
                message = f"{message}, and the export has no Tombstone"
                say(report.fail, "content-missing", message)
        elif id in destroyed:
            message = "a Tombstone says that the content was destroyed"
            say(report.note, "content-destroyed", message)
        elif pointer["kind"] == "fingerprint":
            message = "the cell kept a digest of the content only"
            say(report.note, "content-fingerprint", message)
        elif pointer["kind"] == "referenced":
            message = f"the content is at {pointer['uri']} and was not fetched"
            say(report.note, "content-external", message)
        elif not has_bytes:
            message = "the export holds records only"
            say(report.note, "content-omitted", message)
    for export in run.exports:
        if not export.complete:
            checks = ("content-missing", "content-corrupt")
            report.skip(checks, export.path, UNREADABLE)


class _Root:
    """The storage roots of a run, put together in order (section 7.4)."""

    def __init__(self, run: Run, places: _Places, report: Recorder) -> None:
        self.run = run
        self.places = places
        self.report = report
        self.tree = Tree((export.bag for export in run.exports), PREFIX)
        self.last = run.exports[-1].path
        self.no_numbers = run.why_no_order()
        """Why the records do not give the number of each OCFL version, if so."""
        self.versions = {
            document: self._numbered(document, pointers)
            for document, pointers in places.pointers.items()
        }
        """The OCFL versions that the records give each Document's object, with the
        pointer of each, in order."""
        self.position_of_bag = {
            id(export.bag): position for position, export in enumerate(run.exports)
        }
        self.adder: dict[tuple[str, str], str] = {}
        """The export that adds each OCFL version of each object."""
        # These are made once for the run: it can have many exports and objects.
        self.added: list[dict[str, set[str]]] = [{} for _ in run.exports]
        """The OCFL versions that each export adds, by the object's directory."""
        for document, pointers in places.pointers.items():
            directory = object_directory(document)
            for pointer in pointers:
                place = run.place[pointer.record["id"]]
                self.added[place].setdefault(directory, set())
            for name, pointer in self.versions[document]:
                place = run.place[pointer.record["id"]]
                self.added[place][directory].add(name)
                self.adder.setdefault((directory, name), run.exports[place].path)
        self.unsure: dict[str, str] = {}
        """Why it is not known whether an object gained a version in an export: the
        export embeds a Version whose Document is not known."""
        for pointer in places.lost:
            if pointer.version_id in places.unread:
                reason = places.unread[pointer.version_id]
                self.unsure.setdefault(run.holder(pointer).path, reason)
        self.export_of_directory: dict[str, str] = {}
        """The last export that has each directory."""
        self.misdeclared: dict[str, str] = {}
        """The export that declares an object in a directory where the layout has
        none, or that gives an object another declaration."""
        for path, (bag, _) in self.tree.files.items():
            directory, _, name = path.rpartition("/")
            if name.startswith("0=ocfl_object_") and (
                name != OBJECT_DECLARATION or not self._is_place(directory)
            ):
                self.misdeclared.setdefault(directory, bag.path)
        self.holders: dict[str, list[int]] = {}
        """The positions of the exports with an inventory in each directory."""
        for position, export in enumerate(run.exports):
            for directory in export.bag.directories:
                self.export_of_directory[directory] = export.path
                if f"{directory}/{INVENTORY}" in export.bag.files:
                    self.holders.setdefault(directory, []).append(position)

    def _numbered(
        self, document: str, pointers: list[Pointer]
    ) -> list[tuple[str, Pointer]]:
        """Return the OCFL version of each pointer of a Document (section 7.2).

        They are v1, v2 and so on, if the run has every pointer record of the
        Document and gives their order. Otherwise they are those that the inventories
        give, and a pointer that no inventory has is left out.
        """
        run = self.run
        if not self.no_numbers and (run.is_whole or document in run.held):
            return [(f"v{number}", one) for number, one in enumerate(pointers, 1)]
        stored = self.places.stored
        return [
            (stored[one.version_id].version, one)
            for one in pointers
            if one.version_id in stored
        ]

    @staticmethod
    def _is_place(directory: str) -> bool:
        """Tell whether the layout can have an object in a directory."""
        return directory == object_directory(directory.rpartition("/")[2])

    def _export_of(self, path: str) -> str:
        """Return the export to name in a finding: the last one that has the path.

        For a missing file, this is the export that adds its version, or else
        the last one that has its version directory or its object.
        """
        if path in self.tree.files:
            return self.tree.files[path][0].path
        # The export with a declaration that must not be there is at fault.
        parent = path.rpartition("/")[0]
        if path in self.misdeclared:
            return self.misdeclared[path]
        if parent in self.misdeclared and not self._is_place(parent):
            return self.misdeclared[parent]
        if PREFIX + path in self.export_of_directory:
            return self.export_of_directory[PREFIX + path]
        parts = path.split("/")
        added = ("/".join(parts[:3]), "".join(parts[3:4]))
        if added in self.adder:
            return self.adder[added]
        # A version directory is at the fourth level.
        for end in range(min(len(parts), 4), 0, -1):
            directory = PREFIX + "/".join(parts[:end])
            if directory in self.export_of_directory:
                return self.export_of_directory[directory]
        return self.last

    def _fail(self, check: str, path: str, message: str) -> None:
        self.report.fail(check, self._export_of(path), PREFIX + path, message)

    def check(self) -> None:
        def fail(path: str, message: str) -> None:
            self._fail("ocfl-valid", path, message)

        for export, added in zip(self.run.exports, self.added, strict=True):
            try:
                self._check_layout(export, added)
            except LimitReached as error:
                self.report.skip("ocfl-layout", export.path, str(error))
        try:
            check_root(self.tree, fail)
        except LimitReached as error:
            self.report.skip("ocfl-valid", self.last, str(error))

        seen = set()
        for root in object_roots(self.tree, fail):
            place = _OBJECT_PATH.fullmatch(root)
            document = place[3] if place else ""
            if root != object_directory(document):
                self._fail("ocfl-layout", root, NO_PLACE)
                document = self._named_by_inventory(root)
            seen.add(document)
            self._check_object(root, document)
        for pointer in self.places.lost:
            export, why = self.run.holder(pointer), self.places.unread
            if pointer.version_id in why:
                self.report.skip(_CHECKS, export.path, why[pointer.version_id])
            elif self.run.has_right_order:
                message = "no OCFL version has the id of its target as the message"
                id = pointer.record["id"]
                self.report.fail("ocfl-versions", export.path, id, message)
        for document, pointers in self.places.pointers.items():
            if document not in seen:
                declaration = f"{object_directory(document)}/{OBJECT_DECLARATION}"
                if declaration in self.tree.files:
                    # The directory above it is reported, as it has no place.
                    reason = f"a directory above {document} is an object too"
                    self.report.skip(_CHECKS, self._export_of(declaration), reason)
                elif self.run.has_right_order:
                    message = "the Document has an embedded Version and no object"
                    export = self.run.holder(pointers[0])
                    self.report.fail("ocfl-versions", export.path, document, message)
        if self.no_numbers:
            self.report.skip(_NUMBERED, self.last, self.no_numbers)

    def _named_by_inventory(self, root: str) -> str:
        """Return the Document that a misplaced object belongs to, or ""."""
        path = join(root, INVENTORY)
        try:
            bag, _ = self.tree.files[path]
            return parse(self.tree.read(path), bag.limits)["id"].removeprefix(
                "urn:uuid:"
            )
        except (KeyError, TypeError, AttributeError, NotIJson, LimitReached):
            return ""

    def _check_object(self, root: str, document: str) -> None:
        run, report = self.run, self.report
        unknown = run.why_unknown()
        if unknown and document not in run.held:
            # The object can have versions in an export that was not given.
            report.skip(_CHECKS, self.last, unknown)
            return
        said = _Said(self, root, document)

        def fail(path: str, message: str, by: str = "", about: str = "") -> None:
            export = by and said.wrong_export(path, by, about)
            export = export or self._export_of(path)
            report.fail("ocfl-valid", export, PREFIX + path, message)

        try:
            inventory = check_object(
                self.tree,
                root,
                fail,
                lambda path, message: report.note(
                    "ocfl-warning", self._export_of(path), PREFIX + path, message
                ),
            )
            if inventory is None:
                report.skip(_NUMBERED, self.last, "an inventory failed ocfl-valid")
                return
            if not run.has_right_order:
                return
            self._check_inventories(root, document, inventory, said)
        except LimitReached as error:
            report.skip(_CHECKS, self.last, str(error))
            return
        self._check_versions(root, inventory, said)

    # Section 7.1 and 7.4

    def _check_layout(self, export: Export, added: dict[str, set[str]]) -> None:
        """Compare one export's storage root with the files it must hold.

        added has the versions that the export adds to each object.
        """
        bag = export.bag

        def fail(path: str, message: str) -> None:
            self.report.fail("ocfl-layout", export.path, PREFIX + path, message)

        def value(path: str):
            try:
                return parse(bag.read(PREFIX + path), bag.limits)
            except NotIJson:
                return None

        tree = Tree([bag], PREFIX)
        top = (ROOT_DECLARATION, LAYOUT_FILE, LAYOUT_CONFIG_FILE)
        for path in top:
            if path not in tree.files:
                fail(path, "this file is missing")
        if ROOT_DECLARATION in tree.files:
            if bag.read(PREFIX + ROOT_DECLARATION) != b"ocfl_1.1\n":
                fail(ROOT_DECLARATION, "it is not the line ocfl_1.1")
        if LAYOUT_FILE in tree.files:
            layout = value(LAYOUT_FILE)
            if not (
                isinstance(layout, dict)
                and layout.keys() == {"extension", "description"}
                and layout["extension"] == LAYOUT
                and isinstance(layout["description"], str)
            ):
                message = f"it does not give {LAYOUT} and a description alone"
                fail(LAYOUT_FILE, message)
        if LAYOUT_CONFIG_FILE in tree.files:
            config = value(LAYOUT_CONFIG_FILE)
            if canonical(config) != canonical(LAYOUT_CONFIG):
                message = "it is not the configuration of section 7.1"
                fail(LAYOUT_CONFIG_FILE, message)

        # A later export can have its own copies of these files, and then the
        # storage roots put together do not show the ones of this export.
        for root in added:
            declaration, inventory, sidecar = (
                join(root, name) for name in (OBJECT_DECLARATION, INVENTORY, SIDECAR)
            )
            for path in (declaration, inventory, sidecar):
                if path not in tree.files:
                    fail(path, "this file is missing")
            if declaration in tree.files:
                if tree.read(declaration) != b"ocfl_object_1.1\n":
                    fail(declaration, "it is not the line ocfl_object_1.1")
            if inventory in tree.files and sidecar in tree.files:
                check_sidecar(tree, inventory, "sha512", fail)
        holders = {directory for directory in tree.directories if directory}
        for path in sorted(tree.files):
            if path not in top:
                self._check_place(path, added, export, fail)
        for directory in sorted(
            join(parent, name)
            for parent, names in tree.directories.items()
            for name in names
        ):
            if directory not in holders and directory not in tree.names:
                version, _, last = directory.rpartition("/")
                root, _, name = version.rpartition("/")
                is_added = name in added.get(root, ())
                # The empty content directory of a version that this export adds
                # is for ocfl-state. A record that cannot be read can add one.
                if last != "content" or (export.complete and not is_added):
                    fail(directory, "the directory is empty")

    def _check_place(
        self, path: str, added: dict[str, set[str]], export: Export, fail
    ) -> None:
        """Check that the layout has a place for a file of the storage root."""
        parts = path.split("/")
        root, inside = "/".join(parts[:3]), parts[3:]
        place = _OBJECT_PATH.fullmatch(root)
        if not place or root != object_directory(place[3]) or not inside:
            # A directory at the depth of an object is reported once.
            fail(root, NO_PLACE)
            return
        if inside[0] in (OBJECT_DECLARATION, INVENTORY, SIDECAR) and len(inside) == 1:
            known = place[3] in self.places.pointers
            if known and root not in added and export.complete:
                if reason := self.unsure.get(export.path):
                    self.report.skip("ocfl-layout", export.path, reason)
                else:
                    fail(path, "the object gained no version in this export")
            return
        name = inside[0]
        in_version = OCFL_VERSION.fullmatch(name) and (
            len(inside) == 2
            and inside[1] in (INVENTORY, SIDECAR)
            or len(inside) > 2
            and inside[1] == "content"
        )
        if not in_version:
            fail(path, "an object cannot have this file")
            return
        # A version with no pointer record is for ocfl-versions.
        if (root, name) in self.adder and name not in added.get(root, ()):
            fail(path, f"another export of the run holds {name}")

    # Section 7.2

    def _check_inventories(
        self, root: str, document: str, newest: dict, said: "_Said"
    ) -> None:
        def fail(path: str, message: str) -> None:
            self._fail("ocfl-inventory", path, message)

        def fail_about(name: str, message: str) -> None:
            path = join(root, INVENTORY)
            export = said.first_wrong(name) or self._export_of(path)
            self.report.fail("ocfl-inventory", export, PREFIX + path, message)

        for key in ("contentDirectory", "fixity"):
            if key in newest:
                fail(join(root, INVENTORY), f"it has {key}")
        expected = {
            "id": f"urn:uuid:{document}",
            "type": INVENTORY_TYPE,
            "digestAlgorithm": "sha512",
        }
        for key, value in expected.items():
            if newest[key] != value:
                fail(join(root, INVENTORY), f"its {key} is not {value}")
        for name, block in newest["versions"].items():
            for key in sorted(block.keys() ^ {"created", "message", "state"}):
                there = "has" if key in block else "has no"
                fail_about(name, f"{name} {there} {key}")
            pointer = said.pointers.get(name)
            if pointer and block["created"] != pointer.record["recorded_at"]:
                message = "is not the recorded_at of its pointer record"
                fail_about(name, f"created of {name} {message}")
        if _manifest_of(newest["versions"]) != _sorted(newest):
            message = "its manifest is not one content path for each file of a state"
            fail(join(root, INVENTORY), message)

        # Every copy of an inventory that the exports of the run hold. One that
        # is not like the newest one can be right, and the newest one wrong.
        # Then the newest one has a failure above, or in _check_versions.
        blocks = newest["versions"] | said.blocks
        right = expected | {"versions": blocks}
        order = sorted(blocks, key=number_of)

        def compare(export: Export, path: str, own, head: str) -> None:
            if own is not None and not any(
                _is_as_it_was(own, one, order, position[head])
                for one in (newest, right)
            ):
                message = f"it is not the object's inventory as it was at {head}"
                self._fail_in(export, path, message)

        position = {name: number for number, name in enumerate(order, start=1)}
        base = f"{PREFIX}{root}"
        path = f"{base}/{INVENTORY}"
        for number in self.holders.get(base, ()):
            export = self.run.exports[number]
            own = self._read(export, path)
            head = own.get("head") if isinstance(own, dict) else None
            added = self.added[number].get(root) if export.complete else None
            if not isinstance(head, str) or head not in position:
                self._fail_in(export, path, "it has no known head")
                if added:
                    reason = "an inventory has no known head"
                    self.report.skip("ocfl-layout", export.path, reason)
                continue
            compare(export, path, own, head)
            if added:
                last = max(added, key=number_of)
                if head != last:
                    message = f"its head is not {last}, the last version of this export"
                    self.report.fail("ocfl-layout", export.path, path, message)
            if f"{base}/{head}/{INVENTORY}" in export.bag.files:
                digests = {
                    export.bag.digest(path),
                    export.bag.digest(f"{base}/{head}/{INVENTORY}"),
                }
                if len(digests) > 1:
                    message = f"it is not the same bytes as the one of {head}"
                    self._fail_in(export, path, message)
        # The blocks are in the order of the versions, so the last one of each
        # export stays. There are none if a record could not be read: then any
        # version can be empty, or the last one.
        place = self.run.place
        ends = {place[said.pointers[name].record["id"]]: name for name in said.blocks}
        empty = {name for name, block in said.blocks.items() if not block["state"]}
        needed = empty.union(ends.values())
        # A version with no record is for ocfl-versions. The one before it is
        # perhaps not the last one of its export.
        before = {name for name, after in pairwise(order) if after not in said.blocks}
        unknown = before.intersection(ends.values()) - empty
        for name in newest["versions"]:
            path = join(join(root, name), INVENTORY)
            if path in self.tree.files:
                bag, full = self.tree.files[path]
                export = self.run.exports[self.position_of_bag[id(bag)]]
                compare(export, full, self._read(export, full), name)
            if name not in said.blocks or name in unknown:
                continue
            pair = (path, join(join(root, name), SIDECAR))
            wrong = [
                one for one in pair if (one in self.tree.files) != (name in needed)
            ]
            if wrong and name in needed:
                why = "empty" if name in empty else "the last version of its export"
                fail(wrong[0], f"this file is missing: {name} is {why}")
            elif wrong:
                why = "not empty, and not the last version of its export"
                fail(wrong[0], f"this file must not be there: {name} is {why}")

    def _fail_in(self, export: Export, path: str, message: str) -> None:
        self.report.fail("ocfl-inventory", export.path, path, message)

    def _read(self, export: Export, path: str):
        data = export.bag.read(path)
        try:
            value = parse(data, export.bag.limits)
        except NotIJson as error:
            self._fail_in(export, path, str(error))
            return None
        for escape in _ESCAPE.finditer(data.decode("utf-8")):
            character = chr(int(escape[1], 16)) if escape[1] else escape[2]
            needed = character in '"\\' or (
                ord(character) < 0x20 if escape[1] else character in "bfnrt"
            )
            if not needed:
                message = f"it escapes a character it need not: {escape[0]}"
                self._fail_in(export, path, message)
                break
        return value

    # Sections 7.2 and 7.3

    def _check_versions(self, root: str, inventory: dict, said: "_Said") -> None:
        if self.no_numbers:
            return
        blocks = inventory["versions"]
        path = join(root, INVENTORY)
        for name in blocks.keys() - said.pointers.keys():
            message = f"the run has no pointer record for {name}"
            self._fail("ocfl-versions", path, message)
        for name, pointer in said.pointers.items():
            export, record_id = self.run.holder(pointer), pointer.record["id"]

            def fail(check: str, message: str, export=export, id=record_id, name=name):
                # Name the pointer record, or the inventory of another export.
                wrong = said.first_wrong(name)
                if wrong and wrong != export.path:
                    self.report.fail(check, wrong, PREFIX + path, message)
                else:
                    self.report.fail(check, export.path, id, message)

            if name not in blocks:
                fail("ocfl-versions", f"its object has no version {name}")
                continue
            id = pointer.version_id
            if blocks[name].get("message", id) != id:
                message = f"the message of {name} is not {id}, whose content it has in"
                fail("ocfl-versions", f"{message} the order of seq")
            state = said.blocks[name]["state"]
            directory = f"{PREFIX}{root}/{name}/content"
            # In another export, the directory is for ocfl-layout.
            if not state and directory in export.bag.directories:
                message = f"{directory} is there for destroyed content"
                self.report.fail("ocfl-state", export.path, record_id, message)
            if blocks[name]["state"] != state:
                files = " or ".join(self.places.files(pointer))
                kind = f"the file {files} under its digest" if state else "empty"
                fail("ocfl-state", f"the state of {name} is not {kind}")


class _Reading(NamedTuple):
    """One inventory, compared with the records."""

    versions: Set[str]
    wrong: dict[str, bytes]
    """A digest of what it says of each version that it is wrong about. The key
    "" is for the values that are of no version."""


class _Said:
    """What the inventories of one object say, and what its records say.

    When two exports do not agree on a version, this tells which one is wrong.
    """

    def __init__(self, owner: _Root, root: str, document: str) -> None:
        self.owner = owner
        self.run = owner.run
        self.root = root
        self.top = join(root, INVENTORY)
        self.id = f"urn:uuid:{document}"
        self.pointers: dict[str, Pointer] = {}
        """The pointer of each OCFL version."""
        for name, pointer in owner.versions.get(document, ()):
            self.pointers.setdefault(name, pointer)
        self.blocks: dict[str, dict] = {}
        """The block that sections 7.2 and 7.3 give to each of them. There is none if
        the records do not give the order, or if one could not be read: a Tombstone
        can be missing."""
        if not owner.no_numbers:
            for name, pointer in self.pointers.items():
                digest = pointer.content["digest"].removeprefix("sha512:")
                is_empty = pointer.version_id in self.run.holder(pointer).destroyed
                file = owner.places.files(pointer)[0]
                self.blocks[name] = {
                    "created": pointer.record["recorded_at"],
                    "message": pointer.version_id,
                    "state": {} if is_empty else {digest: [file]},
                }
        self._read_before: dict[tuple[int, str], _Reading] = {}

    def wrong_export(self, path: str, by: str, about: str) -> str | None:
        """Return the export whose inventory is wrong, if by is wrong about path.

        about is the version, when the path is that of another inventory. It is
        "" if they do not agree on a value that is of no version.
        """
        name = path.removeprefix(f"{self.root}/").split("/")[0]
        if path == join(join(self.root, name), INVENTORY):
            name = about
        if by == self.top:
            return self.first_wrong(name)
        position = self.owner.position_of_bag[id(self.owner.tree.files[by][0])]
        if name in self._read(position, by).wrong:
            return self.run.exports[position].path
        return None

    def first_wrong(self, name: str) -> str | None:
        """Return the export to name if the newest inventory is wrong about a version.

        It is the first one whose root inventory says the same of the version:
        the later ones copied that. This is asked for each failure, so it must
        not look at every export each time.
        """
        holders = self._holders
        if not holders:
            return None
        newest = self._read(holders[-1], self.top)
        if name in newest.wrong:
            position = self._first[name, newest.wrong[name]]
            return self.run.exports[position].path
        if name not in self.blocks or name in newest.versions:
            return None
        # The version is missing. An export before the one that adds it cannot
        # have it, and the search ends at the first that should and does not.
        place = self.run.place[self.pointers[name].record["id"]]
        for position in holders[bisect_left(holders, place) :]:
            if name not in self._read(position, self.top).versions:
                return self.run.exports[position].path
        return None

    @cached_property
    def _holders(self) -> list[int]:
        return self.owner.holders.get(PREFIX + self.root, [])

    @cached_property
    def _first(self) -> dict[tuple[str, bytes], int]:
        """The first export that says each wrong thing of a version."""
        found: dict[tuple[str, bytes], int] = {}
        for position in self._holders:
            for said in self._read(position, self.top).wrong.items():
                found.setdefault(said, position)
        return found

    def _read(self, position: int, path: str) -> "_Reading":
        if (position, path) not in self._read_before:
            bag = self.run.exports[position].bag
            try:
                found = self._compare(parse(bag.read(PREFIX + path), bag.limits))
            except (KeyError, TypeError, AttributeError, NotIJson, LimitReached):
                # Its own failures are reported, and it decides nothing here.
                found = _Reading(self.blocks.keys(), {})
            self._read_before[position, path] = found
        return self._read_before[position, path]

    def _compare(self, own: dict) -> "_Reading":
        """Compare an inventory with the records."""
        versions = own["versions"]
        listed: dict[str, list[list[str]]] = {}
        for digest, paths in own["manifest"].items():
            for path in paths:
                name, _, rest = path.partition("/content/")
                if name in self.blocks:
                    listed.setdefault(name, []).append([digest, rest])
        wrong = {}
        for name in self.blocks.keys() & (versions.keys() | listed.keys()):
            right = self.blocks[name]
            files = [[digest, path] for digest, [path] in right["state"].items()]
            own_files = sorted(listed.get(name, ()))
            if versions.get(name) != right or own_files != files:
                said = canonical([versions.get(name), own_files])
                wrong[name] = sha512(said.encode()).digest()
        if own["id"] != self.id or "contentDirectory" in own:
            said = canonical([own["id"], own.get("contentDirectory")])
            wrong[""] = sha512(said.encode()).digest()
        return _Reading(set(versions), wrong)


def _sorted(inventory: dict) -> dict[str, list[str]]:
    """Return the manifest with the paths of each digest in one order."""
    return {digest: sorted(paths) for digest, paths in inventory["manifest"].items()}


def _manifest_of(versions: dict[str, dict]) -> dict[str, list[str]]:
    """Return the manifest that section 7.2 gives to an object's versions."""
    manifest: dict[str, list[str]] = {}
    for name, block in versions.items():
        for digest, paths in block["state"].items():
            for path in paths:
                manifest.setdefault(digest, []).append(content_place(name, path))
    return {digest: sorted(paths) for digest, paths in manifest.items()}


def _is_as_it_was(own, newest: dict, names: list[str], count: int) -> bool:
    """Tell whether an inventory is the newest one, as it was with count versions.

    Every version can have an inventory, so this must not take longer than the size
    of that inventory. It ends at the first difference, and starts with the sizes.
    """
    fixed = ("id", "type", "digestAlgorithm")
    if (
        not isinstance(own, dict)
        or own.keys() != {*fixed, "head", "manifest", "versions"}
        or any(own[key] != newest[key] for key in fixed)
        or own["head"] != names[count - 1]
        or not isinstance(own["versions"], dict)
        or len(own["versions"]) != count
    ):
        return False
    for name in islice(names, count):
        if name not in own["versions"] or name not in newest["versions"]:
            return False
        block = newest["versions"][name]
        # Python takes 1, 1.0 and true for equal, and JSON does not.
        if own["versions"].get(name) != block or (
            canonical(own["versions"][name]) != canonical(block)
        ):
            return False
    try:
        return _sorted(own) == _manifest_of(own["versions"])
    except (TypeError, AttributeError):
        return False
