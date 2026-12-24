"""The connector for sent mail with a store. Its own tests are in the package."""

import importlib.util
import sys
from datetime import date
from pathlib import Path
from types import ModuleType

import pytest
from conftest import CELL, READER, conninfo

from mekoria import ids
from mekoria.export import RecordFilter
from mekoria.models import Event, Person, Version
from mekoria.sdk.mail import MailConnector
from mekoria_core import Principal, Reader

ACCOUNT = "tanaka@example.co.jp"
SOURCE = ids.source_id(CELL, "imap", ACCOUNT)


@pytest.fixture(scope="module")
def mail_server() -> ModuleType:
    """The IMAP server in memory of the package's tests."""
    path = Path(__file__).parents[2] / "python/tests/mail_server.py"
    spec = importlib.util.spec_from_file_location("mail_server", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Its dataclasses look the module up by its name.
    sys.modules["mail_server"] = module
    spec.loader.exec_module(module)
    return module


def test_the_sent_mail_of_a_mailbox(store, server, database, mail_server, tmp_path):
    message, file = mail_server.message, mail_server.file
    source = mail_server.FakeServer()
    source.sent.add(
        message(mail_server.TEXT, file("a.pdf", b"the quote"), id="<1@example.co.jp>"),
        message(file("b.pdf", b"terms"), to="Kato@out.example", id="<2@example.co.jp>"),
        message(file("c.pdf"), to="x@example.co.jp", id="<3@example.co.jp>"),
    )
    connector = MailConnector(
        ACCOUNT,
        connect=source.connect,
        inside=["example.co.jp"],
        since=date(2026, 1, 1),
    )
    assert not store.run(connector).skipped
    versions = {
        one.filename: one for one in store.records() if isinstance(one, Version)
    }
    assert versions.keys() == {"a.pdf", "b.pdf"}
    [sent] = store.events(versions["a.pdf"].id)
    assert sent.action == "sent_external" and sent.target_id == versions["a.pdf"].id
    # A second run finds nothing new, and keeps the lists current.
    assert store.run(connector).written == 0

    # Only the owner of the mailbox sees what they sent.
    with Reader(conninfo(server, database, READER)) as reader:
        for name, count in ((ACCOUNT, 2), ("sato@example.co.jp", 0)):
            seen = list(reader.records([Principal(SOURCE, "user", name)]))
            assert sum(isinstance(one, Version) for one in seen) == count
            assert sum(isinstance(one, Event) for one in seen) == count

    # An export that hides a recipient does not name them in an Event.
    kato = ids.person_id(SOURCE, "email", "Kato@out.example")
    hides = RecordFilter("the person Kato", lambda one, labels: one.id != kato)
    export = store.export(tmp_path / "exports", filter=hides)
    assert export is not None
    assert kato not in {one.id for one in export.records(Person)}
    assert [one.id for one in export.records(Event)] == [sent.id]
    for path in export.path.rglob("*.jsonl"):
        assert kato.encode() not in path.read_bytes()
