"""The checks on the BagIt bag: spec sections 6.1 and 6.5."""

import hashlib
import re
from collections.abc import Iterator

from mekoria.bag import MANIFEST, TREE, Bag
from mekoria.errors import LimitReached
from mekoria.schema import RECORD_TYPES, SPEC_VERSION, context
from mekoria.validate.report import Recorder

TAG_FILES = ("bagit.txt", "bag-info.txt", "manifest-sha512.txt")
TAG_MANIFEST = "tagmanifest-sha512.txt"
DATA_FILES = (
    MANIFEST,
    TREE,
    "data/context.jsonld",
    *(f"data/records/{name}.jsonl" for name in RECORD_TYPES),
)
_MANIFEST_LINE = re.compile(r"([0-9a-fA-F]{128})[ \t]+(\S.*)")
_ENCODED = re.compile("%(25|0[AaDd])")


class _Malformed(ValueError):
    pass


def _tag_lines(bag: Bag, name: str, limit: int) -> Iterator[str]:
    """Yield the lines of a tag file, or raise LimitReached at one over a limit."""
    # This mode ends a line at each LF, CR or CRLF, as BagIt does.
    with open(bag.files[name], encoding="utf-8", newline=None) as file:
        try:
            while line := file.readline(limit + 1):
                if line[0] == "﻿":
                    raise _Malformed("it has a byte order mark")
                line = line.removesuffix("\n")
                if len(line) > limit:
                    raise LimitReached(f"a line of {name} is over {limit} characters")
                yield line
        except UnicodeDecodeError:
            raise _Malformed("it is not UTF-8") from None


def _info_lines(bag: Bag, name: str) -> Iterator[str]:
    """Yield the lines of a tag file that nothing needs to be large."""
    limit = bag.limits.info_bytes
    if bag.size(name) > limit:
        raise LimitReached(f"{name} is over {limit} bytes")
    return _tag_lines(bag, name, limit)


def _read_manifest(bag: Bag, name: str) -> dict[str, str]:
    """Return the checksum of each path that a manifest lists."""
    found: dict[str, str] = {}
    lines = _tag_lines(bag, name, bag.limits.line_length)
    for number, line in enumerate(lines, start=1):
        match = _MANIFEST_LINE.fullmatch(line)
        if not match:
            raise _Malformed(f"line {number} is not a SHA-512 checksum and a path")
        path = _ENCODED.sub(lambda code: chr(int(code[1], 16)), match[2])
        if path in found:
            raise _Malformed(f"line {number} lists {path} again")
        found[path] = match[1].lower()
    return found


def _read_info(bag: Bag) -> list[tuple[str, str]]:
    """Return the labels and values of bag-info.txt."""
    found: list[tuple[str, list[str]]] = []
    for number, line in enumerate(_info_lines(bag, "bag-info.txt"), start=1):
        if line[:1] in (" ", "\t") and found:
            found[-1][1].append(line.lstrip(" \t"))
            continue
        label, _, value = line.partition(":")
        if not label or label != label.strip() or value[:1] not in (" ", "\t"):
            raise _Malformed(f"line {number} is not a label and a value")
        found.append((label, [value[1:]]))
    # RFC 8493 keeps the line break in the value, and not the indentation.
    return [(label, "\n".join(parts)) for label, parts in found]


def check_bag(bag: Bag, manifest: dict | None, report: Recorder) -> None:
    """Make the checks that section 8.3 lists under "The bag"."""
    tags: dict[str, dict[str, str]] = {}
    for name in ("bagit.txt", "manifest-sha512.txt", TAG_MANIFEST):
        if name not in bag.files:
            report.fail("bag-valid", bag.path, name, "the bag has no such file")
            continue
        try:
            if name == "bagit.txt":
                _check_declaration(list(_info_lines(bag, name)))
            else:
                tags[name] = _read_manifest(bag, name)
        except _Malformed as error:
            report.fail("bag-valid", bag.path, name, str(error))
        except LimitReached as error:
            report.skip("bag-valid", bag.path, str(error))

    payload = {name for name in bag.files if name.startswith("data/")}
    _check_manifests(bag, tags, payload, report)
    _check_layout(bag, tags.get(TAG_MANIFEST), payload, manifest, report)
    _check_info(bag, payload, manifest, report)

    if "data/context.jsonld" in bag.files:
        if bag.digest("data/context.jsonld") != hashlib.sha512(context()).hexdigest():
            message = f"it is not the context.jsonld of spec v{SPEC_VERSION}"
            report.fail("bag-context", bag.path, "data/context.jsonld", message)
    else:
        report.skip("bag-context", bag.path, "data/context.jsonld is missing")


def _check_declaration(lines: list[str]) -> None:
    if lines != ["BagIt-Version: 1.0", "Tag-File-Character-Encoding: UTF-8"]:
        raise _Malformed("it does not declare BagIt 1.0 and UTF-8")


def _check_manifests(bag: Bag, tags: dict, payload: set[str], report: Recorder) -> None:
    for name in ("manifest-sha512.txt", TAG_MANIFEST):
        if name not in tags:
            report.skip("bag-checksum", bag.path, f"it needs {name}")
            continue
        for path, checksum in tags[name].items():
            is_payload = path.startswith("data/")
            is_tag_manifest = path.startswith("tagmanifest-")
            if is_tag_manifest or is_payload != (name == "manifest-sha512.txt"):
                message = f"{name} cannot list this path"
                report.fail("bag-valid", bag.path, path, message)
            elif path not in bag.files:
                message = f"{name} lists a file that is not in the bag"
                report.fail("bag-valid", bag.path, path, message)
            elif bag.digest(path) != checksum:
                message = f"the file does not have the checksum in {name}"
                report.fail("bag-checksum", bag.path, path, message)
    if "manifest-sha512.txt" in tags:
        for path in sorted(payload - tags["manifest-sha512.txt"].keys()):
            message = "manifest-sha512.txt does not list this file"
            report.fail("bag-valid", bag.path, path, message)


def _check_layout(
    bag: Bag,
    tag_manifest: dict[str, str] | None,
    payload: set[str],
    manifest: dict | None,
    report: Recorder,
) -> None:
    def fail(path: str, message: str) -> None:
        report.fail("bag-files", bag.path, path, message)

    for name in (*TAG_FILES, TAG_MANIFEST, *DATA_FILES):
        if name not in bag.files:
            fail(name, "this file is missing")
    for name in sorted(bag.others):
        fail(name, "this is not a regular file or a directory")
    for name in sorted(bag.files.keys() - payload):
        if name not in (*TAG_FILES, TAG_MANIFEST):
            fail(name, "a bag cannot have this file")
    for name in sorted(bag.directories):
        if "/" not in name and name != "data":
            fail(name, "a bag cannot have this directory")
    for name in sorted(payload - set(DATA_FILES)):
        if not name.startswith("data/ocfl/"):
            fail(name, "a bag cannot have this file")
    if tag_manifest is not None:
        for name in TAG_FILES:
            if name not in tag_manifest:
                fail(TAG_MANIFEST, f"it does not list {name}")
    elif TAG_MANIFEST in bag.files:
        report.skip("bag-files", bag.path, f"{TAG_MANIFEST} could not be read")

    if manifest is None:
        report.skip("bag-files", bag.path, "data/ocfl: it needs manifest-schema")
    elif manifest["scope"]["content"] == "included":
        if "data/ocfl" not in bag.directories:
            fail("data/ocfl", "this directory is missing")
    elif "data/ocfl" in bag.directories:
        fail("data/ocfl", "an export without content cannot have this directory")


def _check_info(
    bag: Bag, payload: set[str], manifest: dict | None, report: Recorder
) -> None:
    name = "bag-info.txt"
    if name not in bag.files:
        report.skip("bag-info", bag.path, f"{name} is missing")
        return
    try:
        info = _read_info(bag)
    except _Malformed as error:
        report.fail("bag-valid", bag.path, name, str(error))
        report.skip("bag-info", bag.path, f"{name} is malformed")
        return
    except LimitReached as error:
        report.skip(["bag-valid", "bag-info"], bag.path, str(error))
        return

    def found(label: str) -> list[str]:
        # RFC 8493 reserves some names and ignores their case.
        if label.startswith("Mekoria-"):
            return [value for other, value in info if other == label]
        return [value for other, value in info if other.lower() == label.lower()]

    oxum = found("Payload-Oxum")
    if oxum:
        size = sum(bag.size(path) for path in payload)
        if oxum != [f"{size}.{len(payload)}"]:
            message = f"Payload-Oxum is not {size}.{len(payload)}"
            report.fail("bag-valid", bag.path, name, message)

    if manifest is None:
        report.skip("bag-info", bag.path, "it needs manifest-schema")
        return
    scope = manifest["scope"]
    expected = {
        "Bagging-Date": manifest["created_at"][:10],
        "External-Identifier": f"urn:uuid:{manifest['export_id']}",
        "Mekoria-Spec-Version": manifest["spec_version"],
        "Mekoria-Cell-Id": manifest["cell_id"],
        "Mekoria-Created-At": manifest["created_at"],
        "Mekoria-Export-Scope": scope["range"]
        + (", metadata-only" if scope["content"] == "omitted" else "")
        + (", filtered" if "filter" in scope else ""),
    }
    for label, value in expected.items():
        values = found(label)
        if len(values) != 1:
            message = f"{label} is there {len(values)} times, not once"
            report.fail("bag-info", bag.path, name, message)
        elif values[0] != value:
            message = f"{label} is {values[0][:60]!r}, and the manifest gives {value!r}"
            report.fail("bag-info", bag.path, name, message)
