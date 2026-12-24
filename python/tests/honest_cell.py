"""A cell that keeps every rule of the spec, to make exports for the tests.

Times are whole nanoseconds after an epoch. A record and an export get the time of
`clock`, which a test can move forwards and backwards: the cell writes what its
clock says (section 3.5).
"""

import random
import uuid
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

from bag_writer import embeds, sha512, write_bag
from spec_support import RECORD_TYPES, leaf_hash, tree_lines, tree_root

SECOND = 10**9
HOUR = 3600 * SECOND
DAY = 24 * HOUR
EPOCH = datetime(2026, 11, 1, tzinfo=UTC)
TOKYO = timezone(timedelta(hours=9))


def timestamp(time: int) -> str:
    seconds, fraction = divmod(time, SECOND)
    moment = (EPOCH + timedelta(seconds=seconds)).astimezone(TOKYO)
    digits = f".{fraction:09d}" if fraction else ""
    return f"{moment:%Y-%m-%dT%H:%M:%S}{digits}+09:00"


class Export:
    """An export the cell wrote, and what a later one must know about it."""

    def __init__(self, path: Path, manifest: dict, series: list["Export"]) -> None:
        self.path = path
        self.manifest = manifest
        self.series = [*series, self]
        self.created = 0
        self.records: list[dict] = []
        self.empty: set[str] = set()
        self.cell_records: list[dict] = []
        """Every record that the cell had when it wrote the export."""
        self.cell_labels: dict[str, dict] = {}
        """The effective labels of each of those records, at that time."""

    @property
    def id(self) -> str:
        return self.manifest["export_id"]


class HonestCell:
    def __init__(self, directory: Path, seed: int = 0) -> None:
        self.directory = directory
        self.random = random.Random(seed)
        self.id = self.uuid7()
        self.clock = DAY
        self.records: dict[str, dict] = {}
        """Every record in the order of its seq."""
        self.labels: dict[str, dict] = {}
        """The effective labels of each record."""
        self.until: dict[str, int] = {}
        """The delete_after of each retention policy that has one."""
        self.content: dict[str, bytes] = {}
        self.is_discreet = False
        """Whether its filtered exports leave out what `mekoria.export` leaves out, and
        not only what the spec asks for."""

    def uuid7(self) -> str:
        value = self.random.getrandbits(128)
        value = value & ~(0xF << 76) | 7 << 76
        value = value & ~(0b11 << 62) | 0b10 << 62
        return str(uuid.UUID(int=value))

    def uuid5(self, namespace: str, name: str) -> str:
        return str(uuid.uuid5(uuid.UUID(namespace), name))

    def write(
        self,
        record_type: str,
        record_id: str,
        /,
        *,
        labels: dict | None = None,
        **fields,
    ) -> dict:
        record = {
            "id": record_id,
            "type": record_type,
            "spec_version": "0.2",
            "cell_id": self.id,
            "occurred_at": timestamp(self.clock),
            "recorded_at": timestamp(self.clock),
            "seq": len(self.records),
            "salt": f"{self.random.getrandbits(256):064x}",
            "labels": labels or {},
            **fields,
        }
        assert record_id not in self.records
        self.records[record_id] = record
        self.labels[record_id] = record["labels"]
        return record

    def source(self, account: str = "share") -> dict:
        return self.write(
            "source",
            self.uuid5(self.id, f"source:fs:{account}"),
            kind="fs",
            account=account,
            connector={"name": "mekoria-fs", "version": "0.1.0"},
        )

    def person(self, source: dict, email: str) -> dict:
        return self.write(
            "person",
            self.uuid5(source["id"], f"person:email:{email}"),
            display_name=email,
            identifiers=[{"scheme": "email", "value": email}],
            source_id=source["id"],
        )

    def document(self, source: dict, native_id: str, labels=None) -> dict:
        return self.write(
            "document",
            self.uuid5(source["id"], f"document:{native_id}"),
            labels=labels,
            source_id=source["id"],
            native_id=native_id,
        )

    def version(
        self,
        document: dict,
        native_id: str,
        data: bytes = b"content",
        filename: str | None = "見積書.txt",
        *,
        labels: dict | None = None,
        kind: str = "embedded",
    ) -> dict:
        content = {"kind": kind, "digest": f"sha512:{sha512(data)}"}
        if kind == "embedded":
            content = self.store(data)
        elif kind == "referenced":
            content |= {"uri": "https://git.example.com/q.git", "version_id": "3f2a"}
        return self.write(
            "version",
            self.uuid5(document["id"], f"version:{native_id}"),
            labels=labels,
            document_id=document["id"],
            native_id=native_id,
            location="/営業",
            **({} if filename is None else {"filename": filename}),
            content=content,
        )

    def store(self, data: bytes) -> dict:
        """Keep the bytes of a Version, and return the pointer."""
        digest = f"sha512:{sha512(data)}"
        self.content[digest] = data
        return {"kind": "embedded", "digest": digest}

    def embed(
        self,
        actor: dict,
        version: dict,
        data: bytes = b"content",
        *,
        labels: dict | None = None,
    ) -> dict:
        """Embed a Version that the cell wrote with another pointer (section 4.5)."""
        return self.write(
            "event",
            self.uuid5(self.id, f"event:embedded:{version['id']}"),
            labels=labels,
            action="embedded",
            actor_id=actor["id"],
            target_id=version["id"],
            content=self.store(data),
        )

    def edge(self, subject: dict, target: dict, rule: str = "order") -> dict:
        ends = f"{subject['id']}:{target['id']}"
        return self.write(
            "edge",
            self.uuid5(self.id, f"edge:derived_from:{ends}:{rule}"),
            relation="derived_from",
            subject_id=subject["id"],
            object_id=target["id"],
            evidence=[{"record_id": target["id"]}],
            decided_by={"kind": "rule", "rule": rule},
        )

    def decision(self, subject: dict, person: dict) -> dict:
        return self.write(
            "decision",
            self.uuid7(),
            subject_id=subject["id"],
            statement="送付した。",
            reason={"kind": "stated", "text": "依頼", "stated_by": person["id"]},
        )

    def event(
        self, actor: dict, target: dict, labels=None, action="approved", to=()
    ) -> dict:
        recipients = {"recipients": [person["id"] for person in to]} if to else {}
        return self.write(
            "event",
            self.uuid7(),
            labels=labels,
            action=action,
            actor_id=actor["id"],
            target_id=target["id"],
            **recipients,
        )

    def relabel(
        self,
        actor: dict,
        target: dict,
        add: dict | None = None,
        remove: list[str] | None = None,
        labels: dict | None = None,
    ) -> dict:
        changes = ({"set": add} if add else {}) | ({"unset": remove} if remove else {})
        event = self.write(
            "event",
            self.uuid7(),
            labels=labels,
            action="relabeled",
            actor_id=actor["id"],
            target_id=target["id"],
            changes=changes,
        )
        kept = {
            name: value
            for name, value in self.labels[target["id"]].items()
            if name not in (remove or [])
        }
        self.labels[target["id"]] = kept | (add or {})
        return event

    def retention(self, policy: str, until: int | None = None) -> dict:
        """Return a retention label."""
        if until is None:
            return {"retention": {"policy": policy}}
        self.until[policy] = until
        return {"retention": {"policy": policy, "delete_after": timestamp(until)}}

    def is_held(self, version: dict) -> bool:
        both = (version["id"], version["document_id"])
        return any("hold" in self.labels[record_id] for record_id in both)

    def destroy(
        self,
        actor: dict,
        version: dict,
        retention: bool = False,
        labels: dict | None = None,
        method: str = "key_deleted",
    ) -> dict:
        """Write the Tombstone. Under a retention policy, the cell first waits until
        the delete_after."""
        assert not self.is_held(version)
        policy = {"kind": "deletion_request", "reference": "REQ-1"}
        record_id = self.uuid7()
        if retention:
            name = self.labels[version["id"]]["retention"]["policy"]
            policy = {"kind": "retention", "reference": name}
            record_id = self.uuid5(self.id, f"tombstone:{method}:{version['id']}")
            self.clock = max(self.clock, self.until.get(name, 0))
        return self.write(
            "tombstone",
            record_id,
            labels=labels,
            target_id=version["id"],
            method=method,
            actor_id=actor["id"],
            policy=policy,
        )

    def is_orphan(self, record: dict, held: set[str]) -> bool:
        """Tell whether a filter that kept the record would leave out its parent, or
        for a discreet cell, a record that it may not name then."""
        parent = {"version": "document_id", "document": "source_id"}
        name = parent.get(record["type"])
        if record.get("action") == "embedded":
            name = "target_id"
        changes = record["type"] == "tombstone" or record.get("action") == "relabeled"
        if self.is_discreet and changes:
            name = "target_id"
        if self.is_discreet and record["type"] in ("edge", "decision"):
            parts = [record, record.get("decided_by", {}), record.get("reason", {})]
            parts += [item for part in parts for item in part.get("evidence", [])]
            names = "subject_id", "object_id", "person_id", "stated_by", "record_id"
            named = {part[name] for part in parts for name in names if name in part}
            return not named <= held
        return name is not None and record[name] not in held

    def renumber(self) -> None:
        """Give each record the seq of its place, after a test changed the order."""
        for position, record in enumerate(self.records.values()):
            record["seq"] = position

    def export(
        self,
        before: Export | None = None,
        *,
        keep=None,
        content: bool = True,
        actor: dict | None = None,
    ) -> Export:
        """Write a full export, or an incremental one after another.

        keep chooses the records of a filtered export. It gets each record with
        its effective labels in place of the labels it was written with.
        """

        def is_kept(record: dict) -> bool:
            return keep(record | {"labels": self.labels[record["id"]]})

        series = before.series if before else []
        held = {record["id"] for export in series for record in export.records}
        leaves = [leaf_hash(record) for record in self.records.values()]
        base = before.manifest["tree"]["size"] if before else 0
        records = []
        for record in list(self.records.values())[base:]:
            changes = record["type"] == "tombstone" or (
                record.get("action") in ("relabeled", "embedded")
            )
            if (
                not keep
                or (is_kept(record) and not self.is_orphan(record, held))
                or (changes and record["target_id"] in held)
            ):
                records.append(record)
                held.add(record["id"])
        lines = tree_lines(leaves, base, {record["seq"] for record in records})

        scope = {"range": "full"}
        if before:
            scope = {"range": "incremental", "previous_export_id": before.id}
        scope["content"] = "included" if content else "omitted"
        if keep:
            scope["filter"] = {"description": "restricted records"}
        manifest = {
            "spec_version": "0.2",
            "export_id": self.uuid7(),
            "cell_id": self.id,
            "created_at": timestamp(self.clock),
            "scope": scope,
            "record_counts": {
                name: sum(record["type"] == name for record in records)
                for name in RECORD_TYPES
            },
            "tree": {"base": base, "size": len(leaves), "root": tree_root(leaves)},
        }
        if actor:
            manifest["actor_id"] = actor["id"]
        export = Export(self.directory / manifest["export_id"], manifest, series)
        export.created = self.clock
        export.records = records
        export.cell_records = list(self.records.values())
        export.cell_labels = dict(self.labels)
        export.empty = {r["target_id"] for r in records if r["type"] == "tombstone"}
        export.empty &= set(map(embeds, records))
        write_bag(
            export.path,
            manifest,
            lines,
            records,
            self.content,
            earlier=[record for one in series for record in one.records],
            empty={record_id for one in series for record_id in one.empty},
        )
        return export
