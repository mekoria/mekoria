"""Writes an export as a BagIt bag, as spec sections 6 and 7 say.

The golden bag and the random exports of the tests are written with this.
"""

import hashlib
import json
import unicodedata
from pathlib import Path

from spec_support import RECORD_TYPES, SPEC, is_content_file

LAYOUT = "0007-n-tuple-omit-prefix-storage-layout"


def sha512(data: bytes) -> str:
    return hashlib.sha512(data).hexdigest()


def write(path: Path, data: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)


def json_file(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def json_line(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n"


def write_inventory(directory: Path, inventory: dict) -> None:
    text = json_file(inventory)
    write(directory / "inventory.json", text)
    write(
        directory / "inventory.json.sha512",
        f"{sha512(text.encode('utf-8'))}  inventory.json\n",
    )


def object_directory(root: Path, document: str) -> Path:
    return root / document[:4] / document[4:8] / document


def embeds(record: dict) -> str | None:
    """Return the id of the Version that a record is the pointer record of, if its
    pointer is embedded (section 4.3)."""
    if record.get("content", {}).get("kind") != "embedded":
        return None
    return record["target_id"] if record["type"] == "event" else record["id"]


def content_file(version: dict) -> str:
    """Return the name of the file that has the bytes of a Version (section 7.3)."""
    name = version.get("filename", "")
    allowed = is_content_file(name) and unicodedata.is_normalized("NFC", name)
    return name if allowed else "content"


def write_object(
    root: Path,
    document: str,
    pointer_records: list[dict],
    files: dict[str, str],
    new: set[str],
    empty: set[str],
    content: dict[str, bytes],
) -> None:
    """Write what an export adds to the OCFL object of one Document.

    pointer_records has that of every embedded Version of the Document so far, in
    order. files has the name of the file of each Version, by its id. new and empty
    have the ids of the Versions that are new in the object, and of those that a
    Tombstone made empty.
    """
    directory = object_directory(root, document)
    inventory = {
        "id": f"urn:uuid:{document}",
        "type": "https://ocfl.io/1.1/spec/#inventory",
        "digestAlgorithm": "sha512",
        "head": "",
        "manifest": {},
        "versions": {},
    }
    write(directory / "0=ocfl_object_1.1", "ocfl_object_1.1\n")
    last = [id for id in map(embeds, pointer_records) if id in new][-1]
    for number, record in enumerate(pointer_records, start=1):
        pointer, version = record["content"], embeds(record)
        name, path = f"v{number}", files[version]
        state = {}
        if version not in empty:
            digest = pointer["digest"].removeprefix("sha512:")
            state = {digest: [path]}
            inventory["manifest"].setdefault(digest, []).append(
                f"{name}/content/{path}"
            )
            if version in new:
                data = content[pointer["digest"]]
                write(directory / name / "content" / path, data)
        inventory["head"] = name
        inventory["versions"][name] = {
            "created": record["recorded_at"],
            "message": version,
            "state": state,
        }
        # Section 7.2: only these version directories have an inventory.
        if version == last or version in new & empty:
            write_inventory(directory / name, inventory)
    write_inventory(directory, inventory)


def write_root_files(root: Path) -> None:
    write(root / "0=ocfl_1.1", "ocfl_1.1\n")
    write(
        root / "ocfl_layout.json",
        json_file({"extension": LAYOUT, "description": "Mekoria spec v0.2, 7.1"}),
    )
    write(
        root / "extensions" / LAYOUT / "config.json",
        json_file(
            {
                "extensionName": LAYOUT,
                "delimiter": ":",
                "tupleSize": 4,
                "numberOfTuples": 2,
                "zeroPadding": "left",
                "reverseObjectRoot": False,
            }
        ),
    )


def seal(bag: Path) -> None:
    """Write the manifests and the Payload-Oxum of a bag from its files."""
    files = sorted(
        (p.relative_to(bag).as_posix(), p)
        for p in (bag / "data").rglob("*")
        if p.is_file() and not p.is_symlink()
    )
    size = sum(path.stat().st_size for _, path in files)
    info = (bag / "bag-info.txt").read_text(encoding="utf-8").splitlines()
    info = [line for line in info if not line.startswith("Payload-Oxum: ")]
    info.append(f"Payload-Oxum: {size}.{len(files)}")
    write(bag / "bag-info.txt", "".join(f"{line}\n" for line in info))
    write(
        bag / "manifest-sha512.txt",
        "".join(f"{sha512(path.read_bytes())}  {name}\n" for name, path in files),
    )
    write(
        bag / "tagmanifest-sha512.txt",
        "".join(
            f"{sha512((bag / name).read_bytes())}  {name}\n"
            for name in ("bag-info.txt", "bagit.txt", "manifest-sha512.txt")
        ),
    )


def write_bag(
    bag: Path,
    manifest: dict,
    lines: list[dict],
    records: list[dict],
    content: dict[str, bytes],
    earlier: list[dict] = (),
    empty: set[str] = frozenset(),
) -> None:
    """Write an export to a directory that does not exist yet.

    content has the bytes of each digest. For an incremental export, earlier has
    the records of the exports before it, and empty the ids of the Versions that are
    empty in their objects.
    """
    bag.mkdir(parents=True)
    data = bag / "data"
    write(data / "manifest.json", json_file(manifest))
    write(data / "tree.jsonl", "".join(map(json_line, lines)))
    write(data / "context.jsonld", (SPEC / "context.jsonld").read_bytes())
    for name in RECORD_TYPES:
        of_type = [record for record in records if record["type"] == name]
        write(data / "records" / f"{name}.jsonl", "".join(map(json_line, of_type)))

    scope = manifest["scope"]
    if scope["content"] == "included":
        root = data / "ocfl"
        write_root_files(root)
        destroyed = {r["target_id"] for r in records if r["type"] == "tombstone"}
        new = set(filter(None, map(embeds, records)))
        so_far = sorted([*earlier, *records], key=lambda record: record["seq"])
        versions = {r["id"]: r for r in so_far if r["type"] == "version"}
        files = {id: content_file(version) for id, version in versions.items()}
        objects: dict[str, list[dict]] = {}
        for record in so_far:
            if version := embeds(record):
                document = versions[version]["document_id"]
                objects.setdefault(document, []).append(record)
        gone = empty | (destroyed & new)
        for document, found in objects.items():
            if any(embeds(record) in new for record in found):
                write_object(root, document, found, files, new, gone, content)

    label = scope["range"]
    label += ", metadata-only" if scope["content"] == "omitted" else ""
    label += ", filtered" if "filter" in scope else ""
    write(bag / "bagit.txt", "BagIt-Version: 1.0\nTag-File-Character-Encoding: UTF-8\n")
    write(
        bag / "bag-info.txt",
        f"Bagging-Date: {manifest['created_at'][:10]}\n"
        f"External-Identifier: urn:uuid:{manifest['export_id']}\n"
        "Mekoria-Spec-Version: 0.2\n"
        f"Mekoria-Cell-Id: {manifest['cell_id']}\n"
        f"Mekoria-Created-At: {manifest['created_at']}\n"
        f"Mekoria-Export-Scope: {label}\n",
    )
    seal(bag)
