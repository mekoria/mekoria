"""Checks the golden example bag, spec/examples/golden-bag, as it is on disk."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import bagit
import pytest
from golden_bag import GOLDEN_BAG, build
from spec_support import (
    RECORD_TYPES,
    SPEC,
    tree_problems,
    validator,
)
from spec_tables import TEXT, table_references, values

DATA = GOLDEN_BAG / "data"
OCFL = DATA / "ocfl"
MANIFEST = json.loads((DATA / "manifest.json").read_text(encoding="utf-8"))


def lines(name: str) -> list[dict]:
    """Return the JSON objects of a JSON Lines file, read as section 6.1 says."""
    text = (DATA / name).read_bytes().decode("utf-8")
    assert text == "" or text.endswith("\n")
    found = text.split("\n")[:-1]
    assert all(line.startswith("{") and line.endswith("}") for line in found)
    return [json.loads(line) for line in found]


RECORDS = {name: lines(f"records/{name}.jsonl") for name in RECORD_TYPES}
BY_ID = {r["id"]: r for records in RECORDS.values() for r in records}
DESTROYED = {r["target_id"] for r in RECORDS["tombstone"]}
LATER = {r["target_id"]: r for r in RECORDS["event"] if r["action"] == "embedded"}


def pointer_record(version: dict) -> dict:
    """Return the record with a Version's effective pointer (section 4.3)."""
    return LATER.get(version["id"], version)


# The embedded Versions of each Document that has one, in the order of their
# pointer records.
EMBEDDED: dict[str, list[dict]] = {}
for record in sorted(RECORDS["version"], key=lambda v: pointer_record(v)["seq"]):
    if pointer_record(record)["content"]["kind"] == "embedded":
        EMBEDDED.setdefault(record["document_id"], []).append(record)


def files(directory: Path) -> dict[str, bytes]:
    return {
        path.relative_to(directory).as_posix(): path.read_bytes()
        for path in directory.rglob("*")
        if path.is_file()
    }


def object_root(document_id: str) -> Path:
    return OCFL / document_id[:4] / document_id[4:8] / document_id


def ocfl_version(version: dict) -> str | None:
    """Return the number that section 7.2 gives a Version, if it is embedded."""
    embedded = EMBEDDED.get(version["document_id"], [])
    return f"v{embedded.index(version) + 1}" if version in embedded else None


def stored(version: dict) -> bytes | None:
    """Return the bytes that the bag holds for an embedded Version, or None.

    They are found as section 7.2 says, with no other record than the Version.
    """
    root = object_root(version["document_id"])
    inventory = json.loads((root / "inventory.json").read_text(encoding="utf-8"))
    [(name, state)] = [
        (name, block["state"])
        for name, block in inventory["versions"].items()
        if block["message"] == version["id"]
    ]
    paths = [root / name / "content" / path for [path] in state.values()]
    return paths[0].read_bytes() if paths and paths[0].exists() else None


def content_state(version: dict) -> str:
    """Return the state of section 6.6 for a Version of this full export."""
    kind = pointer_record(version)["content"]["kind"]
    data = stored(version) if kind == "embedded" else None
    if data is not None:
        digest = f"sha512:{hashlib.sha512(data).hexdigest()}"
        if digest != version["content"]["digest"]:
            return "corrupt"
    elif kind == "embedded" and version["id"] not in DESTROYED:
        return "missing"
    if version["id"] in DESTROYED:
        return "intentionally destroyed"
    return {
        "fingerprint": "fingerprint only",
        "referenced": "unverified external",
        "embedded": "verified",
    }[kind]


def test_the_bag_on_disk_is_what_the_builder_writes(tmp_path):
    build(tmp_path / "bag")
    built, kept = files(tmp_path / "bag"), files(GOLDEN_BAG)
    assert sorted(built) == sorted(kept)
    changed = [name for name in built if built[name] != kept[name]]
    assert changed == [], "run: uv run python tests/golden_bag.py"


def test_a_bagit_library_accepts_the_bag():
    bagit.Bag(str(GOLDEN_BAG)).validate()


def test_an_ocfl_validator_accepts_the_storage_root():
    rocfl = shutil.which("rocfl")
    if rocfl is None:
        # CI installs rocfl, the one validator known to accept layout 0007, on Linux.
        # An assert would print the environment, secrets included, to the log.
        if os.environ.get("CI") and sys.platform == "linux":
            pytest.fail("rocfl is not installed", pytrace=False)
        pytest.skip("rocfl is not installed")

    def run(*arguments: str) -> str:
        command = [rocfl, "-r", str(OCFL), *arguments]
        result = subprocess.run(command, capture_output=True, text=True)
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout

    report = run("validate")
    assert f"Total objects:   {len(EMBEDDED)}\n" in report
    assert "Invalid objects: 0\n" in report
    # validate accepts an object in the wrong directory. info looks for the
    # object in the directory that the layout gives.
    for document in EMBEDDED:
        run("info", f"urn:uuid:{document}")


def test_the_storage_root_has_the_layout_of_section_7_1():
    layout = "0007-n-tuple-omit-prefix-storage-layout"
    found = files(OCFL)
    in_objects = {
        name
        for name in found
        for document in EMBEDDED
        if name.startswith(object_root(document).relative_to(OCFL).as_posix() + "/")
    }
    assert set(found) - in_objects == {
        "0=ocfl_1.1",
        "ocfl_layout.json",
        f"extensions/{layout}/config.json",
    }
    assert found["0=ocfl_1.1"] == b"ocfl_1.1\n"
    description = json.loads(found["ocfl_layout.json"])
    assert description.keys() == {"extension", "description"}
    assert description["extension"] == layout
    assert json.loads(found[f"extensions/{layout}/config.json"]) == {
        "extensionName": layout,
        "delimiter": ":",
        "tupleSize": 4,
        "numberOfTuples": 2,
        "zeroPadding": "left",
        "reverseObjectRoot": False,
    }


def test_the_bag_holds_only_the_files_of_the_layout():
    assert {path.name for path in GOLDEN_BAG.iterdir()} == {
        "bagit.txt",
        "bag-info.txt",
        "manifest-sha512.txt",
        "tagmanifest-sha512.txt",
        "data",
    }
    assert {name for name in files(DATA) if not name.startswith("ocfl/")} == {
        "manifest.json",
        "tree.jsonl",
        "context.jsonld",
        *(f"records/{name}.jsonl" for name in RECORD_TYPES),
    }
    assert not any(path.is_symlink() for path in GOLDEN_BAG.rglob("*"))
    assert (DATA / "context.jsonld").read_bytes() == (
        SPEC / "context.jsonld"
    ).read_bytes()


def test_the_tag_manifest_lists_the_other_three_tag_files():
    text = (GOLDEN_BAG / "tagmanifest-sha512.txt").read_text(encoding="utf-8")
    assert sorted(line.split("  ", 1)[1] for line in text.splitlines()) == [
        "bag-info.txt",
        "bagit.txt",
        "manifest-sha512.txt",
    ]


def test_bag_info_agrees_with_the_manifest():
    text = (GOLDEN_BAG / "bag-info.txt").read_text(encoding="utf-8")
    info = dict(line.split(": ", 1) for line in text.splitlines())
    payload = files(DATA).values()
    assert info == {
        "Bagging-Date": MANIFEST["created_at"][:10],
        "External-Identifier": f"urn:uuid:{MANIFEST['export_id']}",
        "Mekoria-Spec-Version": "0.2",
        "Mekoria-Cell-Id": MANIFEST["cell_id"],
        "Mekoria-Created-At": MANIFEST["created_at"],
        "Mekoria-Export-Scope": "full",
        "Payload-Oxum": f"{sum(map(len, payload))}.{len(payload)}",
    }


def test_the_manifest_and_every_record_match_their_schemas():
    assert list(validator("manifest").iter_errors(MANIFEST)) == []
    for name, records in RECORDS.items():
        assert len(records) == MANIFEST["record_counts"][name] > 0
        for record in records:
            assert list(validator(name).iter_errors(record)) == []
            assert record["cell_id"] == MANIFEST["cell_id"]
    assert len(BY_ID) == sum(MANIFEST["record_counts"].values())


def test_the_checkpoint_in_the_spec_is_that_of_the_bag():
    """Section 3.6 shows it without its root."""
    blocks = [
        json.loads(block) for block in re.findall(r"```json\n(.*?)```", TEXT, re.S)
    ]
    fields = {"spec_version", "cell_id", "created_at", "size", "root"}
    [shown] = [one for one in blocks if one.keys() == fields]
    assert shown == {
        **{name: MANIFEST[name] for name in ("spec_version", "cell_id", "created_at")},
        "size": MANIFEST["tree"]["size"],
        "root": "sha512:…",
    }


def test_identifiers_follow_section_3_1():
    def uuid5(namespace: str, name: str) -> str:
        return str(uuid.uuid5(uuid.UUID(namespace), name))

    cell = MANIFEST["cell_id"]
    for r in RECORDS["source"]:
        assert r["id"] == uuid5(cell, f"source:{r['kind']}:{r['account']}")
    for r in RECORDS["document"]:
        assert r["id"] == uuid5(r["source_id"], f"document:{r['native_id']}")
    for r in RECORDS["version"]:
        assert r["id"] == uuid5(r["document_id"], f"version:{r['native_id']}")
    for r in RECORDS["person"]:
        first = r["identifiers"][0]
        name = f"person:{first['scheme']}:{first['value']}"
        assert r["id"] == uuid5(r["source_id"], name)
    for r in RECORDS["edge"]:
        name = f"edge:{r['relation']}:{r['subject_id']}:{r['object_id']}"
        assert r["id"] == uuid5(cell, f"{name}:{r['decided_by']['rule']}")
    for r in RECORDS["tombstone"]:
        assert r["id"] == uuid5(cell, f"tombstone:{r['method']}:{r['target_id']}")
    for r in RECORDS["event"]:
        if r["action"] == "embedded":
            assert r["id"] == uuid5(cell, f"event:embedded:{r['target_id']}")
        else:
            assert uuid.UUID(r["id"]).version == (5 if "source_id" in r else 7)
    assert [uuid.UUID(r["id"]).version for r in RECORDS["decision"]] == [7, 5, 7]
    assert uuid.UUID(cell).version == uuid.UUID(MANIFEST["export_id"]).version == 7


def test_every_reference_names_a_record_of_the_right_type():
    used = set()
    for field, types in table_references().items():
        owner, *path = field.split(".")
        for record in [MANIFEST] if owner == "manifest" else RECORDS[owner]:
            for value in values(record, path):
                used.add(field)
                assert value in BY_ID, field
                # A relabeled Event can target a record of any type.
                if (field, record.get("action")) != ("event.target_id", "relabeled"):
                    assert BY_ID[value]["type"] in types, field
                if (field, record.get("action")) == ("event.target_id", "embedded"):
                    assert BY_ID[value]["type"] == "version"
    # The bag has an example of every field but these two.
    assert set(table_references()) - used == {
        "edge.decided_by.person_id",
        "edge.evidence[].record_id",
    }


def test_each_source_has_its_own_documents_and_persons():
    for event in RECORDS["event"]:
        if "source_id" not in event:
            continue
        target = BY_ID[event["target_id"]]
        document = BY_ID[target.get("document_id", target["id"])]
        persons = [event["actor_id"], *event.get("recipients", [])]
        for record in [document, *(BY_ID[person] for person in persons)]:
            assert record["source_id"] == event["source_id"]
    for version in RECORDS["version"]:
        for entry in version.get("access", []):
            if "person_id" in entry:
                document = BY_ID[version["document_id"]]
                person = BY_ID[entry["person_id"]]
                assert person["source_id"] == document["source_id"]


def test_a_duplicate_has_the_bytes_of_the_version_it_duplicates():
    [edge] = [r for r in RECORDS["edge"] if r["relation"] == "duplicate_of"]
    subject, duplicated = BY_ID[edge["subject_id"]], BY_ID[edge["object_id"]]
    assert subject["document_id"] != duplicated["document_id"]
    assert stored(subject) == stored(duplicated) is not None


def test_the_record_tree_is_whole_and_in_time_order():
    # A full export with no filter holds every record and needs no tree line.
    assert lines("tree.jsonl") == []
    assert tree_problems(MANIFEST, [], list(BY_ID.values())) == []
    # Every timestamp of the bag has the same offset and whole seconds, so the
    # order of the strings is the order of the times.
    times = [r[f] for r in BY_ID.values() for f in ("occurred_at", "recorded_at")]
    times.append(MANIFEST["created_at"])
    assert all(len(t) == 25 and t.endswith("+09:00") for t in times)
    assert max(times) == MANIFEST["created_at"]
    assert all(r["occurred_at"] <= r["recorded_at"] for r in BY_ID.values())
    in_order = sorted(BY_ID.values(), key=lambda record: record["seq"])
    recorded = [record["recorded_at"] for record in in_order]
    assert recorded == sorted(recorded)


def test_the_tombstone_follows_the_retention_label():
    [tombstone] = RECORDS["tombstone"]
    target = BY_ID[tombstone["target_id"]]
    label = target["labels"]["retention"]
    assert tombstone["policy"] == {"kind": "retention", "reference": label["policy"]}
    assert label["delete_after"] <= tombstone["recorded_at"]
    assert tombstone["occurred_at"] <= tombstone["recorded_at"]
    assert target["recorded_at"] <= tombstone["recorded_at"]
    assert BY_ID[tombstone["actor_id"]]["display_name"] == "佐藤 健"
    # One relabeled Event withdraws an Edge, and the other holds another Document, so
    # the labels below are the effective ones.
    withdrawal, hold = (r for r in RECORDS["event"] if r["action"] == "relabeled")
    assert BY_ID[withdrawal["target_id"]]["type"] == "edge"
    assert hold["changes"].keys() == {"set"} and "hold" in hold["changes"]["set"]
    assert BY_ID[hold["target_id"]]["type"] == "document"
    assert hold["target_id"] != target["document_id"]
    assert "hold" not in target["labels"]
    assert "hold" not in BY_ID[target["document_id"]]["labels"]


def test_the_bag_shows_each_content_state_that_is_not_an_error():
    found = {
        (BY_ID[v["document_id"]]["native_id"], ocfl_version(v)): (
            v.get("filename"),
            content_state(v),
        )
        for v in RECORDS["version"]
    }
    assert len(found) == len(RECORDS["version"])
    assert found == {
        ("AAMkGOLDENSENT/attachment/1", "v1"): ("見積書_v3.xlsx", "verified"),
        ("01GOLDENCUSTOMERS", "v1"): ("顧客名簿.csv", "intentionally destroyed"),
        ("tools/price.py", None): ("price.py", "unverified external"),
        ("01GOLDENQUOTE", "v1"): ("見積書_v3.xlsx", "verified"),
        ("01GOLDENQUOTE", "v2"): ("見積書_v3.xlsx", "verified"),
        ("AAMkGOLDENRECEIVED", "v1"): (None, "verified"),
        ("01GOLDENTERMS", None): ("最新版_修正.docx", "fingerprint only"),
        ("01GOLDENTERMS", "v1"): ("最新版_修正.docx", "verified"),
        ("01GOLDENTERMS", "v2"): ("最新版_修正.docx", "verified"),
    }


def test_a_version_that_was_embedded_later_has_the_last_ocfl_version():
    [(target, event)] = LATER.items()
    version = BY_ID[target]
    assert version["content"]["kind"] == "fingerprint"
    assert version["content"]["digest"] == event["content"]["digest"]
    # Version 3.0 is the newer one, and its bytes were there first.
    assert [v["native_id"] for v in EMBEDDED[version["document_id"]]] == ["3.0", "2.0"]
    assert BY_ID[event["actor_id"]]["display_name"] == "佐藤 健"


@pytest.mark.parametrize("document", EMBEDDED)
def test_an_object_holds_what_its_version_records_say(document):
    """Work out every file of the object from the records, and compare."""
    found = files(object_root(document))
    assert found.pop("0=ocfl_object_1.1") == b"ocfl_object_1.1\n"
    manifest: dict[str, list[str]] = {}
    versions = {}
    recorded = [pointer_record(v)["recorded_at"] for v in EMBEDDED[document]]
    assert recorded == sorted(recorded)
    for number, v in enumerate(EMBEDDED[document], start=1):
        name, pointer = f"v{number}", pointer_record(v)["content"]
        assert pointer.keys() == {"kind", "digest"}
        state = {}
        if v["id"] not in DESTROYED:
            digest = pointer["digest"].removeprefix("sha512:")
            # Every system accepts the names in this bag.
            file = v.get("filename", "content")
            path = f"{name}/content/{file}"
            assert hashlib.sha512(found.pop(path)).hexdigest() == digest
            state = {digest: [file]}
            manifest.setdefault(digest, []).append(path)
        versions[name] = {
            "created": recorded[number - 1],
            "message": v["id"],
            "state": state,
        }
        # Section 7.2: no other version directory has an inventory.
        if number < len(EMBEDDED[document]) and v["id"] not in DESTROYED:
            continue
        inventory = found.pop(f"{name}/inventory.json")
        assert json.loads(inventory) == {
            "id": f"urn:uuid:{document}",
            "type": "https://ocfl.io/1.1/spec/#inventory",
            "digestAlgorithm": "sha512",
            "head": name,
            "manifest": manifest,
            "versions": versions,
        }
        assert b"\\u" not in inventory
        sidecar = f"{hashlib.sha512(inventory).hexdigest()}  inventory.json\n"
        assert found.pop(f"{name}/inventory.json.sha512") == sidecar.encode()
    # The root has a copy of the last version's inventory, and nothing is left.
    assert found == {
        "inventory.json": inventory,
        "inventory.json.sha512": sidecar.encode(),
    }


def test_the_decisions_about_the_quote_are_one_stated_and_one_inferred():
    # Both Decisions led to their subject, so neither is later than it. That is
    # not a rule for every Decision: one can be about an older record.
    decisions = RECORDS["decision"][:2]
    made = [r["occurred_at"] for r in decisions]
    led_to = [BY_ID[r["subject_id"]]["occurred_at"] for r in decisions]
    assert made[0] < led_to[0] and made[1] == led_to[1]
    stated, inferred = (r["reason"] for r in decisions)
    assert (stated["kind"], inferred["kind"]) == ("stated", "inferred")
    assert BY_ID[stated["stated_by"]]["display_name"] == "田中 花子"
    assert inferred["evidence"] and inferred["confidence"] == "medium"


def test_one_edge_is_withdrawn_and_a_decision_says_why():
    """Section 3.4: an Event says that the claim of the Edge is wrong."""
    withdrawals = {
        r["target_id"]: r
        for r in RECORDS["event"]
        if "withdrawn" in r.get("changes", {}).get("set", {})
    }
    [(edge, event)] = withdrawals.items()
    assert event["changes"] == {"set": {"withdrawn": True}}
    assert BY_ID[edge]["relation"] == "derived_from"
    assert BY_ID[edge]["decided_by"]["rule"] == "same-folder-order"
    assert BY_ID[edge]["seq"] < event["seq"]
    # The Edge itself does not change.
    assert all("withdrawn" not in record["labels"] for record in BY_ID.values())
    [why] = [r for r in RECORDS["decision"] if r["subject_id"] == event["id"]]
    assert why["reason"]["kind"] == "stated"
    assert why["reason"]["stated_by"] == event["actor_id"]


def test_the_email_is_kept_as_it_was_sent():
    [message] = [v for v in RECORDS["version"] if "filename" not in v]
    data = stored(message)
    assert data.isascii()
    assert b"charset=ISO-2022-JP\r\n" in data
    assert b"\n" not in data.replace(b"\r\n", b"")
    assert "納期を6週間から4週間に短縮" in data.decode("iso2022_jp")
