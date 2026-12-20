"""Builds the golden example bag, spec/examples/golden-bag, as spec v0.2 says.

Every build gives the same bytes. Run this after a change to the spec that
changes the bag, from python/:

    uv run python tests/golden_bag.py

The names, addresses and numbers are invented. A real cell draws each salt and
version 7 identifier at random. Here they come from a hash, so that they stay
the same.
"""

import base64
import hashlib
import io
import shutil
import sys
import uuid
import zipfile
from collections import Counter
from datetime import datetime
from pathlib import Path

from bag_writer import sha512, write_bag
from spec_support import RECORD_TYPES, SPEC, leaf_hash, tree_root

GOLDEN_BAG = SPEC / "examples" / "golden-bag"

ONEDRIVE = "sales@example.co.jp"
MAILBOX = "tanaka@example.co.jp"
REPOSITORY = "https://git.example.co.jp/sales/quote-tools.git"
XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
OFFICE = "http://schemas.openxmlformats.org"
OFFICE_TYPE = "application/vnd.openxmlformats-officedocument"


def uuid7(time: str, label: str) -> str:
    """Return a version 7 UUID with the time's milliseconds and hashed random bits."""
    milliseconds = int(datetime.fromisoformat(time).timestamp()) * 1000
    random = int.from_bytes(hashlib.sha512(label.encode()).digest()[:10], "big")
    value = milliseconds << 80 | random
    value = value & ~(0xF << 76) | 7 << 76  # the version
    value = value & ~(0b11 << 62) | 0b10 << 62  # the variant
    return str(uuid.UUID(int=value))


def uuid5(namespace: str, name: str) -> str:
    return str(uuid.uuid5(uuid.UUID(namespace), name))


# The files that the records describe


def office_file(parts: dict[str, str]) -> bytes:
    """Return an Office Open XML package: a ZIP file of XML parts.

    The parts are stored and not compressed, because the output of a
    compressor can change with its version.
    """
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as package:
        for name, text in parts.items():
            entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = 0o644 << 16
            package.writestr(entry, (XML + text).encode("utf-8"))
    return out.getvalue()


def content_types(part: str, kind: str, more: str = "") -> str:
    return (
        f'<Types xmlns="{OFFICE}/package/2006/content-types">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f'<Override PartName="/{part}" ContentType="{OFFICE_TYPE}.{kind}.main+xml"/>'
        f"{more}</Types>"
    )


def relationship(kind: str, target: str) -> str:
    return (
        f'<Relationships xmlns="{OFFICE}/package/2006/relationships">'
        f'<Relationship Id="rId1" Target="{target}" '
        f'Type="{OFFICE}/officeDocument/2006/relationships/{kind}"/>'
        "</Relationships>"
    )


def xlsx(rows: list[list[str | int]]) -> bytes:
    """Return a workbook with one sheet."""

    def cell(value: str | int) -> str:
        if isinstance(value, int):
            return f"<c><v>{value}</v></c>"
        return f'<c t="inlineStr"><is><t>{value}</t></is></c>'

    main = f"{OFFICE}/spreadsheetml/2006/main"
    sheet = "".join(f"<row>{''.join(map(cell, row))}</row>" for row in rows)
    return office_file(
        {
            "[Content_Types].xml": content_types(
                "xl/workbook.xml",
                "spreadsheetml.sheet",
                '<Override PartName="/xl/worksheets/sheet1.xml" '
                f'ContentType="{OFFICE_TYPE}.spreadsheetml.worksheet+xml"/>',
            ),
            "_rels/.rels": relationship("officeDocument", "xl/workbook.xml"),
            "xl/workbook.xml": (
                f'<workbook xmlns="{main}" '
                f'xmlns:r="{OFFICE}/officeDocument/2006/relationships">'
                '<sheets><sheet name="見積" sheetId="1" r:id="rId1"/></sheets>'
                "</workbook>"
            ),
            "xl/_rels/workbook.xml.rels": relationship(
                "worksheet", "worksheets/sheet1.xml"
            ),
            "xl/worksheets/sheet1.xml": (
                f'<worksheet xmlns="{main}"><sheetData>{sheet}</sheetData></worksheet>'
            ),
        }
    )


def docx(paragraphs: list[str]) -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs)
    return office_file(
        {
            "[Content_Types].xml": content_types(
                "word/document.xml", "wordprocessingml.document"
            ),
            "_rels/.rels": relationship("officeDocument", "word/document.xml"),
            "word/document.xml": (
                f'<w:document xmlns:w="{OFFICE}/wordprocessingml/2006/main">'
                f"<w:body>{body}</w:body></w:document>"
            ),
        }
    )


def quote(unit_price: int, weeks: int) -> bytes:
    return xlsx(
        [
            ["御見積書"],
            ["品名", "数量", "単価", "金額"],
            ["制御盤 A-100", 10, unit_price, 10 * unit_price],
            ["納期", f"{weeks}週間"],
        ]
    )


def email() -> bytes:
    """Return a message as a mail system sent it: ISO-2022-JP, with CRLF lines."""

    def encoded(text: str) -> str:
        data = base64.b64encode(text.encode("iso2022_jp")).decode()
        return f"=?ISO-2022-JP?B?{data}?="

    lines = [
        f"From: {encoded('山田 太郎')} <yamada@example.com>",
        f"To: {encoded('田中 花子')} <{MAILBOX}>",
        f"Subject: {encoded('納期短縮のお願い')}",
        "Date: Thu, 05 Nov 2026 10:12:08 +0900",
        "Message-ID: <20261105101208.4821@example.com>",
        "MIME-Version: 1.0",
        "Content-Type: text/plain; charset=ISO-2022-JP",
        "Content-Transfer-Encoding: 7bit",
        "",
        "田中様",
        "",
        "お世話になっております。",
        "制御盤の納期を6週間から4週間に短縮できますでしょうか。",
        "単価の見直しが必要でしたらご相談ください。",
        "",
        "山田",
        "",
    ]
    return "\r\n".join(lines).encode("iso2022_jp")


class Cell:
    """Writes records in order and keeps the bytes of the embedded Versions."""

    def __init__(self) -> None:
        self.id = uuid7("2026-10-01T09:00:00+09:00", "golden cell")
        self.records: list[dict] = []
        self.content: dict[str, bytes] = {}

    def write(
        self, record_type: str, record_id: str, times: tuple[str, str], /, **fields
    ) -> dict:
        """Write a record. times are its occurred_at and recorded_at."""
        record = {
            "id": record_id,
            "type": record_type,
            "spec_version": "0.2",
            "cell_id": self.id,
            "occurred_at": times[0],
            "recorded_at": times[1],
            "seq": len(self.records),
            "salt": sha512(f"golden salt {record_id}".encode())[:64],
            "labels": fields.pop("labels", {}),
            **fields,
        }
        self.records.append(record)
        return record

    def source(self, kind: str, account: str, times: tuple[str, str]) -> dict:
        return self.write(
            "source",
            uuid5(self.id, f"source:{kind}:{account}"),
            times,
            kind=kind,
            account=account,
            connector={"name": f"mekoria-{kind.replace('_', '-')}", "version": "0.1.0"},
        )

    def person(self, source: dict, name: str, email: str, times) -> dict:
        return self.write(
            "person",
            uuid5(source["id"], f"person:email:{email}"),
            times,
            display_name=name,
            identifiers=[{"scheme": "email", "value": email}],
            source_id=source["id"],
        )

    def document(self, source: dict, native_id: str, times, **fields) -> dict:
        return self.write(
            "document",
            uuid5(source["id"], f"document:{native_id}"),
            times,
            source_id=source["id"],
            native_id=native_id,
            **fields,
        )

    def version(self, document: dict, native_id: str, times, **fields) -> dict:
        return self.write(
            "version",
            uuid5(document["id"], f"version:{native_id}"),
            times,
            document_id=document["id"],
            native_id=native_id,
            **fields,
        )

    def embedded(self, data: bytes) -> dict:
        """Store bytes and return the pointer to them."""
        digest = f"sha512:{sha512(data)}"
        self.content[digest] = data
        return {"kind": "embedded", "digest": digest}

    def event(self, source: dict, action: str, key: str, times, **fields) -> dict:
        return self.write(
            "event",
            uuid5(source["id"], f"event:{action}:{key}"),
            times,
            action=action,
            source_id=source["id"],
            **fields,
        )


def write_records() -> tuple[Cell, dict]:
    """Write the records of the example cell. Return it and who ran the export."""
    cell = Cell()
    start = ("2026-10-01T09:00:00+09:00", "2026-10-01T09:00:01+09:00")
    drive = cell.source("onedrive", ONEDRIVE, start)
    mail = cell.source("m365_mail", MAILBOX, start)
    git = cell.source("git", REPOSITORY, start)
    # Two Sources give two Person records for one human (spec open question 3).
    tanaka = cell.person(drive, "田中 花子", MAILBOX, start)
    sato = cell.person(drive, "佐藤 健", "sato@example.co.jp", start)
    mail_tanaka = cell.person(mail, "田中 花子", MAILBOX, start)
    confidential = {"confidentiality": "confidential"}

    # A customer list that a retention policy destroys before the export.
    made = ("2026-10-20T14:00:00+09:00", "2026-10-20T14:05:00+09:00")
    customers = cell.document(drive, "01GOLDENCUSTOMERS", made)
    customers_1 = cell.version(
        customers,
        "1.0",
        made,
        labels={
            "confidentiality": "restricted",
            "retention": {
                "policy": "customer-lists-30d",
                "delete_after": "2026-11-19T14:00:00+09:00",
            },
        },
        location="/営業/顧客",
        filename="顧客名簿.csv",
        content=cell.embedded(
            "会社名,担当者\r\n架空商事,山田 太郎\r\n".encode("shift_jis")
        ),
    )

    # A script that stays in git. The Version points to it.
    made = ("2026-10-22T11:30:00+09:00", "2026-10-22T11:31:00+09:00")
    script = cell.document(git, "tools/price.py", made)
    commit = hashlib.sha1(b"golden commit", usedforsecurity=False).hexdigest()
    cell.version(
        script,
        commit,
        made,
        location="tools",
        filename="price.py",
        content={
            "kind": "referenced",
            "uri": REPOSITORY,
            "version_id": commit,
            "path": "tools/price.py",
            "digest": f"sha512:{sha512(b'UNIT_PRICE = 120_000' + bytes([10]))}",
        },
    )

    # The quote, version 1.
    made = ("2026-11-02T10:00:00+09:00", "2026-11-02T10:05:00+09:00")
    name = "見積書_v3.xlsx"
    folder = "/営業/見積/架空商事"
    quotes = cell.document(drive, "01GOLDENQUOTE", made, labels=confidential)
    quote_1 = cell.version(
        quotes,
        "1.0",
        made,
        labels=confidential,
        location=folder,
        filename=name,
        content=cell.embedded(quote(120_000, 6)),
    )
    cell.event(
        drive,
        "created",
        "01GOLDENQUOTE:1.0",
        made,
        actor_id=tanaka["id"],
        target_id=quote_1["id"],
    )

    # The customer's email, as the mail system sent it. It has no filename. Its
    # native_id is that of the mailbox item, because two items of one mailbox can
    # have the same Message-ID.
    came = ("2026-11-05T10:12:08+09:00", "2026-11-05T10:15:00+09:00")
    yamada = cell.person(mail, "山田 太郎", "yamada@example.com", came)
    message = cell.document(mail, "AAMkGOLDENRECEIVED", came)
    message_1 = cell.version(
        message,
        "1",
        came,
        location="受信トレイ",
        content=cell.embedded(email()),
    )
    cell.event(
        mail,
        "received",
        message["native_id"],
        came,
        actor_id=mail_tanaka["id"],
        target_id=message_1["id"],
    )

    # The quote, version 2: the same file name, a shorter delivery, a new price.
    made = ("2026-11-06T16:40:00+09:00", "2026-11-06T16:45:00+09:00")
    quote_2 = cell.version(
        quotes,
        "2.0",
        made,
        labels=confidential,
        location=folder,
        filename=name,
        content=cell.embedded(quote(128_000, 4)),
        access=[
            {"principal_kind": "user", "principal": MAILBOX, "person_id": tanaka["id"]},
            {"principal_kind": "group", "principal": "sales-managers@example.co.jp"},
        ],
    )
    cell.event(
        drive,
        "modified",
        "01GOLDENQUOTE:2.0",
        made,
        actor_id=tanaka["id"],
        target_id=quote_2["id"],
    )
    cell.write(
        "edge",
        uuid5(
            cell.id,
            f"edge:derived_from:{quote_2['id']}:{quote_1['id']}:source-version-order",
        ),
        made,
        relation="derived_from",
        subject_id=quote_2["id"],
        object_id=quote_1["id"],
        evidence=[{"description": "Consecutive versions of one OneDrive item."}],
        decided_by={
            "kind": "rule",
            "rule": "source-version-order",
            "rule_version": "1",
        },
    )
    approved = ("2026-11-06T16:58:00+09:00", "2026-11-06T17:00:00+09:00")
    cell.event(
        drive,
        "approved",
        "01GOLDENQUOTE:2.0",
        approved,
        actor_id=sato["id"],
        target_id=quote_2["id"],
    )

    # The quote goes out by email. The attachment is a Document of the mailbox,
    # with the same bytes as the file in OneDrive. The key of the Event names the
    # attachment, so that each attachment of a message has its own Event.
    sent = ("2026-11-06T17:02:31+09:00", "2026-11-06T17:05:00+09:00")
    attachment = cell.document(
        mail, "AAMkGOLDENSENT/attachment/1", sent, labels=confidential
    )
    attachment_1 = cell.version(
        attachment,
        "1",
        sent,
        labels=confidential,
        location="送信済みアイテム",
        filename=name,
        content=cell.embedded(quote(128_000, 4)),
    )
    cell.event(
        mail,
        "sent_external",
        attachment["native_id"],
        sent,
        labels=confidential,
        actor_id=mail_tanaka["id"],
        target_id=attachment_1["id"],
        recipients=[yamada["id"]],
    )
    cell.write(
        "edge",
        uuid5(
            cell.id,
            f"edge:duplicate_of:{attachment_1['id']}:{quote_2['id']}:same-digest",
        ),
        sent,
        relation="duplicate_of",
        subject_id=attachment_1["id"],
        object_id=quote_2["id"],
        evidence=[{"description": "Both Versions have the same digest."}],
        decided_by={"kind": "rule", "rule": "same-digest", "rule_version": "1"},
    )

    # Why the quote changed: what a person said, and what software worked out.
    stated = ("2026-11-06T16:30:00+09:00", "2026-11-06T17:10:02+09:00")
    cell.write(
        "decision",
        uuid7(stated[1], "golden stated decision"),
        stated,
        labels=confidential,
        subject_id=quote_2["id"],
        statement="単価を128,000円に改定し、納期を4週間とする。",
        reason={
            "kind": "stated",
            "text": "納期を2週間短縮するため、残業分を単価に加えた。",
            "stated_by": tanaka["id"],
        },
    )
    # Software does not know when the decision was made. It gives the time of
    # the Version that the decision led to.
    inferred = (quote_2["occurred_at"], "2026-11-06T18:00:00+09:00")
    cell.write(
        "decision",
        uuid5(cell.id, f"decision:quote-change:{quote_2['id']}"),
        inferred,
        labels=confidential,
        subject_id=quote_2["id"],
        statement="見積書を改定した。",
        reason={
            "kind": "inferred",
            "text": "前日のメールで顧客が納期の短縮を依頼している。",
            "evidence": [
                {"record_id": message_1["id"], "description": "納期短縮の依頼"},
                {"record_id": quote_1["id"]},
            ],
            "confidence": "medium",
        },
    )

    # A Word file. The cell kept only a fingerprint of its first two versions.
    made = ("2026-11-09T09:30:00+09:00", "2026-11-09T09:35:00+09:00")
    name = "最新版_修正.docx"
    terms = cell.document(drive, "01GOLDENTERMS", made)
    second = docx(["取引条件", "納期は受注後5週間とする。"])
    third = docx(["取引条件", "納期は受注後4週間とする。"])
    for native_id, data, times in [
        ("1.0", docx(["取引条件", "納期は受注後6週間とする。"]), made),
        (
            "2.0",
            second,
            ("2026-11-10T13:20:00+09:00", "2026-11-10T13:25:00+09:00"),
        ),
        (
            "3.0",
            third,
            ("2026-11-11T10:10:00+09:00", "2026-11-11T10:15:00+09:00"),
        ),
    ]:
        content = {"kind": "fingerprint", "digest": f"sha512:{sha512(data)}"}
        if native_id == "3.0":
            content = cell.embedded(data)
        version = cell.version(
            terms,
            native_id,
            times,
            location=folder,
            filename=name,
            content=content,
        )
        if native_id == "2.0":
            terms_2 = version

    # A rule takes the Word file for one made from the quote, because both are in one
    # folder. Tanaka sees the mistake the next day, withdraws the Edge and says why.
    wrong = cell.write(
        "edge",
        uuid5(
            cell.id,
            f"edge:derived_from:{version['id']}:{quote_2['id']}:same-folder-order",
        ),
        times,
        relation="derived_from",
        subject_id=version["id"],
        object_id=quote_2["id"],
        evidence=[{"description": "The next file that was written in the folder."}],
        decided_by={"kind": "rule", "rule": "same-folder-order", "rule_version": "1"},
    )
    seen = ("2026-11-12T14:00:00+09:00", "2026-11-12T14:00:01+09:00")
    withdrawal = cell.write(
        "event",
        uuid7(seen[1], "golden withdrawal"),
        seen,
        action="relabeled",
        actor_id=tanaka["id"],
        target_id=wrong["id"],
        changes={"set": {"withdrawn": True}},
    )
    cell.write(
        "decision",
        uuid7("2026-11-12T14:02:00+09:00", "golden withdrawal reason"),
        (seen[0], "2026-11-12T14:02:00+09:00"),
        subject_id=withdrawal["id"],
        statement="取引条件が見積書から作られたという関係を取り下げる。",
        reason={
            "kind": "stated",
            "text": "同じフォルダーにあるだけで、見積書をもとに作ったものではない。",
            "stated_by": tanaka["id"],
        },
    )

    # Sato places a hold on the quote, and has the cell copy the second version of
    # the Word file from OneDrive, which no longer has the first one. Later a
    # retention job destroys the customer list, under a policy that Sato is
    # responsible for.
    held = ("2026-11-12T15:00:00+09:00", "2026-11-12T15:00:01+09:00")
    cell.write(
        "event",
        uuid7(held[1], "golden hold"),
        held,
        action="relabeled",
        actor_id=sato["id"],
        target_id=quotes["id"],
        changes={"set": {"hold": ["LH-2026-04"]}},
    )
    cell.write(
        "event",
        uuid5(cell.id, f"event:embedded:{terms_2['id']}"),
        ("2026-11-12T15:10:00+09:00", "2026-11-12T15:10:01+09:00"),
        action="embedded",
        actor_id=sato["id"],
        target_id=terms_2["id"],
        content=cell.embedded(second),
    )
    cell.write(
        "tombstone",
        uuid5(cell.id, f"tombstone:key_deleted:{customers_1['id']}"),
        ("2026-11-20T03:00:00+09:00", "2026-11-20T03:00:01+09:00"),
        target_id=customers_1["id"],
        method="key_deleted",
        actor_id=sato["id"],
        policy={"kind": "retention", "reference": "customer-lists-30d"},
    )
    return cell, tanaka


def build(bag: Path) -> None:
    """Write the golden bag to a directory that does not exist yet."""
    cell, runner = write_records()
    created = "2026-12-01T09:00:00+09:00"
    counts = Counter(record["type"] for record in cell.records)
    manifest = {
        "spec_version": "0.2",
        "export_id": uuid7(created, "golden export"),
        "cell_id": cell.id,
        "created_at": created,
        "actor_id": runner["id"],
        "scope": {"range": "full", "content": "included"},
        "record_counts": {name: counts[name] for name in RECORD_TYPES},
        "tree": {
            "base": 0,
            "size": len(cell.records),
            "root": tree_root([leaf_hash(record) for record in cell.records]),
        },
    }
    # The export holds every record, so tree.jsonl is empty.
    write_bag(bag, manifest, [], cell.records, cell.content)


if __name__ == "__main__":
    if GOLDEN_BAG.exists():
        shutil.rmtree(GOLDEN_BAG)
    build(GOLDEN_BAG)
    sys.stdout.write(f"Wrote {GOLDEN_BAG}\n")
