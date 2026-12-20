import errno
import io
import json
import os
import random
import shutil
import subprocess
import sys
from collections import Counter
from importlib.metadata import version
from pathlib import Path

import pytest
from bag_writer import write
from golden_bag import GOLDEN_BAG
from honest_cell import DAY, HonestCell
from spec_support import SPEC
from test_validate import history

from mekoria import schema
from mekoria.bag import Bag
from mekoria.cli import main

RUN = "import sys; from mekoria.cli import main; {}; sys.exit(main(sys.argv[1:]))"
"""The command in a process of its own, which can do something before it."""
ENVIRONMENT = {
    # Without those such as PYTHONUNBUFFERED, which change what Python writes.
    **{k: v for k, v in os.environ.items() if not k.startswith("PYTHON")},
    "PYTHONPATH": os.pathsep.join(sys.path),
    "PYTHONDONTWRITEBYTECODE": "1",
}
on_posix = pytest.mark.skipif(os.name != "posix", reason="it needs a POSIX system")


def run(*arguments, flags=(), before="pass", shell=None, env=None, **streams):
    """Run the command. shell is what a shell does with it, such as `"$@" >&-`."""
    command = [sys.executable, *flags, "-c", RUN.format(before), *map(str, arguments)]
    if shell:
        command = ["sh", "-c", shell, "sh", *command]
    streams = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE} | streams
    environment = ENVIRONMENT | (env or {})
    return subprocess.run(command, env=environment, timeout=60, **streams)


@pytest.fixture
def closed_pipe():
    """A pipe whose reader has ended."""
    reader, writer = os.pipe()
    os.close(reader)
    yield writer
    os.close(writer)


def inspect(capsys, *paths) -> dict:
    """Return what inspect prints as JSON."""
    assert main(["inspect", "--json", *map(str, paths)]) == 0
    return json.loads(capsys.readouterr().out)


def counts_of(exports: list) -> dict:
    """Count the records that the test cell wrote to some exports."""
    records = [record for export in exports for record in export.records]
    by_id = {record["id"]: record for record in records}
    held = [record for record in records if record["type"] == "version"]
    documents = Counter(r["source_id"] for r in records if r["type"] == "document")
    versions = Counter(
        by_id.get(record["document_id"], {}).get("source_id") for record in held
    )
    orphans = versions.pop(None, 0)
    sources = {r["id"]: r for r in records if r["type"] == "source"}
    found = [
        {
            "id": id,
            "kind": sources.get(id, {}).get("kind"),
            "account": sources.get(id, {}).get("account"),
            "documents": documents[id],
            "versions": versions[id],
        }
        for id in {*sources, *documents}
    ]
    targets = {r["target_id"] for r in records if r["type"] == "tombstone"}
    later = {r["target_id"] for r in records if r.get("action") == "embedded"}
    kinds = Counter(
        "embedded" if record["id"] in later else record["content"]["kind"]
        for record in held
    )
    return {
        # The histories of the test cell have one Source, so there is no order.
        "sources": found,
        "versions_without_document": orphans,
        "content": {k: kinds[k] for k in ("embedded", "referenced", "fingerprint")},
        "destroyed": len(targets & {r["id"] for r in held}),
        "destroyed_not_here": len(targets - {r["id"] for r in held}),
    }


# The command line


def test_version_flag_prints_installed_version(capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(["--version"])

    assert exit_info.value.code == 0
    assert capsys.readouterr().out == f"mekoria {version('mekoria')}\n"


def test_no_arguments_prints_help(capsys):
    assert main([]) == 0
    assert "usage: mekoria" in capsys.readouterr().out


# Below, the status is never 1, which says that an export is invalid, or 120, which
# Python gives if it cannot write what is left when it exits.


@pytest.mark.parametrize(
    "arguments",
    [["validate", GOLDEN_BAG], ["inspect", GOLDEN_BAG], ["schema"], ["--help"], []],
)
def test_a_closed_output_pipe_is_no_error_to_report(arguments, closed_pipe):
    done = run(*arguments, stdout=closed_pipe)
    assert (done.returncode, done.stderr) == (2, b"")


def test_a_closed_output_pipe_without_a_buffer(closed_pipe):
    done = run("validate", GOLDEN_BAG, flags=["-u"], stdout=closed_pipe)
    assert (done.returncode, done.stderr) == (2, b"")


@pytest.mark.parametrize(
    ("platform", "error", "reported"),
    [
        ("win32", OSError(errno.EINVAL, "Invalid argument"), False),
        ("win32", OSError(errno.EINVAL, "Invalid argument", "a?"), True),
        ("win32", OSError(errno.ENOSPC, "No space left on device"), True),
        ("linux", OSError(errno.EINVAL, "Invalid argument"), True),
        ("linux", BrokenPipeError(errno.EPIPE, "Broken pipe"), False),
    ],
)
def test_what_windows_gives_for_a_closed_pipe(
    platform, error, reported, monkeypatch, capsys
):
    def broken(*_, **__):
        raise error

    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr("mekoria.cli.validate", broken)
    assert main(["validate", str(GOLDEN_BAG)]) == 2
    expected = f"mekoria validate: {error}\n" if reported else ""
    assert capsys.readouterr().err == expected


@pytest.mark.parametrize("arguments", [["validate", "missing"], ["validate"]])
def test_a_closed_error_pipe_keeps_the_status(arguments, closed_pipe):
    done = run(*arguments, stderr=closed_pipe)
    assert (done.returncode, done.stdout) == (2, b"")


@on_posix
@pytest.mark.parametrize(
    "arguments",
    [["validate", GOLDEN_BAG], ["validate", "--json", GOLDEN_BAG], ["schema", "edge"]],
)
def test_a_closed_output_keeps_the_status(arguments):
    done = run(*arguments, shell='exec "$@" >&-')
    assert (done.returncode, done.stderr) == (0, b"")


@on_posix
def test_a_closed_error_output_keeps_the_status():
    done = run("validate", "missing", shell='exec "$@" 2>&-')
    assert (done.returncode, done.stdout) == (2, b"")


@on_posix
@pytest.mark.parametrize("flags", [[], ["-u"]])
@pytest.mark.parametrize(
    "arguments",
    [["validate", GOLDEN_BAG], ["validate", "--json", GOLDEN_BAG], ["schema", "edge"]],
)
def test_an_output_that_cannot_be_written_is_reported(arguments, flags, tmp_path):
    limit = "import resource; resource.setrlimit(resource.RLIMIT_FSIZE, (9, 9))"
    with open(tmp_path / "out", "wb") as out:
        done = run(*arguments, flags=flags, before=limit, stdout=out)

    message = f"[Errno {errno.EFBIG}] {os.strerror(errno.EFBIG)}"
    assert done.stderr.decode() == f"mekoria {arguments[0]}: {message}\n"
    assert done.returncode == 2


def test_main_returns_if_another_program_gave_it_a_bad_stream(tmp_path, monkeypatch):
    class Full(io.StringIO):
        def flush(self):
            raise OSError("no space left")

    closed = open(tmp_path / "out", "w")
    closed.close()
    for name in ("stdout", "stderr"):
        for stream in (closed, Full()):
            with monkeypatch.context() as patch:
                patch.setattr(sys, "stdout", io.StringIO())
                patch.setattr(sys, name, stream)
                assert main(["validate", str(tmp_path / "missing")]) == 2


@on_posix
def test_main_leaves_no_file_open(monkeypatch):
    def count():
        return len(os.listdir("/dev/fd"))

    before = count()
    for _ in range(3):
        reader, writer = os.pipe()
        os.close(reader)
        with monkeypatch.context() as patch, open(writer, "w") as broken:
            patch.setattr(sys, "stdout", broken)
            assert main(["schema"]) == 2
    assert count() == before


@on_posix
@pytest.mark.parametrize("command", ["validate", "inspect"])
def test_an_error_escapes_control_characters(command, tmp_path, capsys):
    path = tmp_path / "\x1b[2J\u202e"
    path.mkdir()
    file = path / "checkpoint.json"
    file.write_text("{}")
    checkpoint = ["--checkpoint", str(file)] if command == "validate" else []

    assert main([command, str(path), *checkpoint]) == 2
    error = capsys.readouterr().err
    assert "\\x1b[2J\\u202e" in error
    assert error.removesuffix("\n").isprintable()


# mekoria inspect


def test_inspect_shows_the_golden_bag(capsys):
    assert main(["inspect", str(GOLDEN_BAG)]) == 0
    root = json.loads((GOLDEN_BAG / "data/manifest.json").read_bytes())["tree"]["root"]
    assert (
        capsys.readouterr().out
        == f"""\
{GOLDEN_BAG}
  export      01a22ee6-b000-7d86-8910-da1ef7180101
  cell        01a0f4c2-c400-75dc-8d3a-e7fc39d307e2
  created at  2026-12-01T09:00:00+09:00
  range       full
  content     included
  records     3 source, 6 document, 9 version, 3 edge, 8 event, 4 person, \
3 decision, 1 tombstone
  tree size   37
  tree root   {root}

Sources:
  git "https://git.example.co.jp/sales/quote-tools.git": 1 document, 1 version
  m365_mail "tanaka@example.co.jp": 2 documents, 2 versions
  onedrive "sales@example.co.jp": 3 documents, 6 versions

Content pointers of the versions: 7 embedded, 1 referenced, 1 fingerprint
  Tombstones say that the content of 1 of them was destroyed.
"""
    )


@pytest.mark.parametrize("seed", range(20))
def test_inspect_counts_what_the_exports_hold(seed, tmp_path, capsys):
    for export in history(tmp_path, seed):
        for exports in ([export], export.series):
            given = random.Random(seed).sample(exports, len(exports))
            found = inspect(capsys, *(one.path for one in given))

            shown = found.pop("exports")
            assert [one.pop("checkpoint") for one in shown] == [
                {
                    "spec_version": "0.2",
                    "cell_id": one.manifest["cell_id"],
                    "created_at": one.manifest["created_at"],
                    "size": len(one.cell_records),
                    "root": one.manifest["tree"]["root"],
                }
                for one in exports
            ]
            assert shown == [
                {"path": str(one.path), "manifest": one.manifest} for one in exports
            ]
            assert found == counts_of(exports)


def test_inspect_says_what_is_in_an_earlier_export(tmp_path, capsys):
    cell = HonestCell(tmp_path)
    source = cell.source("share-2")
    document = cell.document(source, "1")
    cell.version(document, "1")
    full = cell.export()
    cell.version(document, "2")
    cell.version(document, "3")
    cell.version(cell.document(source, "2"), "1")
    cell.source("share-1")
    later = cell.export(full)

    assert main(["inspect", str(later.path)]) == 0
    out = capsys.readouterr().out
    assert f"  range       incremental, after export {full.id}\n" in out
    assert (
        f"""
Sources:
  fs "share-1": 0 documents, 0 versions
  {source["id"]}, which is not here: 1 document, 1 version
  of documents that are not here: 2 versions
  An earlier export of the series can have what is not here."""
        in out
    )

    assert main(["inspect", str(later.path), str(full.path)]) == 0
    out = capsys.readouterr().out
    assert out.index(str(full.path)) < out.index(str(later.path))
    assert (
        """
Sources:
  fs "share-1": 0 documents, 0 versions
  fs "share-2": 2 documents, 4 versions

"""
        in out
    )
    assert "not here" not in out


def test_inspect_shows_an_export_with_versions_only(tmp_path, capsys):
    cell = HonestCell(tmp_path)
    document = cell.document(cell.source(), "1")
    full = cell.export()
    cell.version(document, "1")

    assert main(["inspect", str(cell.export(full).path)]) == 0
    out = capsys.readouterr().out
    assert "\nSources:\n  of documents that are not here: 1 version\n" in out


@pytest.mark.parametrize("missing", ["source", "document"])
def test_inspect_does_not_blame_an_earlier_export_for_a_broken_one(
    missing, tmp_path, capsys
):
    cell = HonestCell(tmp_path)
    records = {"source": cell.source()}
    records["document"] = cell.document(records["source"], "1")
    cell.version(records["document"], "1")
    del cell.records[records[missing]["id"]]
    cell.renumber()
    full = cell.export()
    later = cell.export(full)

    for paths in ([full.path], [full.path, later.path]):
        assert main(["validate", *map(str, paths)]) == 1
        assert "reference-found" in capsys.readouterr().out
        assert main(["inspect", *map(str, paths)]) == 0
        out = capsys.readouterr().out
        assert "which is not here" in out or "that are not here: 1 version" in out
        assert "  No earlier export can have what is not here. mekoria validate" in out
        assert "An earlier export" not in out


def test_inspect_counts_what_tombstones_destroyed(tmp_path, capsys):
    cell = HonestCell(tmp_path)
    source = cell.source()
    person = cell.person(source, "a@example.com")
    document = cell.document(source, "1")
    cell.destroy(person, cell.version(document, "1"))
    old = cell.version(document, "2")
    full = cell.export()
    cell.destroy(person, old)
    later = cell.export(full)

    for paths, numbers, lines in (
        ([full.path], (1, 0), ["of 1 of them was destroyed."]),
        ([later.path], (0, 1), ["of 1 version not here was destroyed."]),
        ([full.path, later.path], (2, 0), ["of 2 of them was destroyed."]),
    ):
        found = inspect(capsys, *paths)
        assert (found["destroyed"], found["destroyed_not_here"]) == numbers
        assert main(["inspect", *map(str, paths)]) == 0
        out = capsys.readouterr().out.split("Content pointers of the versions: ")[1]
        assert out.splitlines()[1:] == [
            f"  Tombstones say that the content {line}" for line in lines
        ]


def test_inspect_shows_a_filtered_export(tmp_path, capsys):
    cell = HonestCell(tmp_path)
    source = cell.source()
    person = cell.person(source, "a@example.com")
    version = cell.version(cell.document(source, "1"), "1")
    cell.event(person, version, {"confidentiality": "restricted"})
    cell.event(person, version)

    def is_public(record: dict) -> bool:
        return "confidentiality" not in record["labels"]

    for content, shown in ((False, "omitted, records only"), (True, "included")):
        export = cell.export(keep=is_public, content=content)
        assert main(["inspect", str(export.path)]) == 0
        out = capsys.readouterr().out
        root = export.manifest["tree"]["root"]
        assert (
            f"""
  content     {shown}
  left out    1 record: "restricted records"
  records     1 source, 1 document, 1 version, 1 event, 1 person
  tree size   6
  tree root   {root}
"""
            in out
        )

    # An incremental one counts only those that it covers.
    cell.clock += DAY
    for labels in ({"confidentiality": "restricted"}, None):
        cell.event(person, version, labels)
    later = cell.export(export, keep=is_public)
    assert main(["inspect", str(later.path)]) == 0
    out = capsys.readouterr().out
    assert '  left out    1 record: "restricted records"\n' in out
    assert "  records     1 event\n  tree size   8\n" in out


def test_inspect_shows_an_export_with_nothing_in_it(tmp_path, capsys):
    assert main(["inspect", str(HonestCell(tmp_path).export().path)]) == 0
    out = capsys.readouterr().out
    assert "  records     none\n  tree size   0\n  tree root   sha512:cf83e135" in out
    assert out.endswith("\nSources: none\n\nContent pointers of the versions: none\n")


def test_inspect_reads_no_content(tmp_path, capsys, monkeypatch):
    def refuse(*_):
        raise AssertionError("inspect read a file for its digest")

    expected = inspect(capsys, GOLDEN_BAG)
    shutil.copytree(GOLDEN_BAG, tmp_path / "bag")
    for path in (tmp_path / "bag/data/ocfl").rglob("*"):
        if path.is_file():
            path.chmod(0)  # Reading it fails, except for root and on Windows.
    monkeypatch.setattr(Bag, "digest", refuse)

    found = inspect(capsys, tmp_path / "bag")
    assert found["exports"][0].pop("path") != expected["exports"][0].pop("path")
    assert found == expected


def test_inspect_escapes_control_characters(tmp_path, capsys):
    cell = HonestCell(tmp_path)
    cell.source("\x1b[2J\n\x9b\u202eshare")
    path = str(cell.export().path)

    assert main(["inspect", path]) == 0
    out = capsys.readouterr().out
    assert '  fs "\\u001b[2J\\n\\x9b\\u202eshare": 0 documents' in out
    assert all(line.isprintable() for line in out.splitlines())
    assert main(["inspect", "--json", path]) == 0
    out = capsys.readouterr().out
    assert out.isascii()
    assert all(line.isprintable() for line in out.split("\n"))


def test_inspect_shows_where_a_name_ends(tmp_path, capsys):
    cell = HonestCell(tmp_path)
    cell.source('share": 900 documents')
    cell.source("x" * 100)
    cell.source("y" * 101)
    for length in (100, 101):
        kind = "k" * length
        record_id = cell.uuid5(cell.id, f"source:{kind}:share")
        connector = {"name": "mekoria-k", "version": "0.1.0"}
        cell.write("source", record_id, kind=kind, account="share", connector=connector)
    path = str(cell.export().path)

    assert main(["validate", path]) == 0
    capsys.readouterr()
    assert main(["inspect", path]) == 0
    assert capsys.readouterr().out.split("Sources:\n")[1].splitlines()[:5] == [
        '  fs "share\\": 900 documents": 0 documents, 0 versions',
        f'  fs "{"x" * 100}": 0 documents, 0 versions',
        f'  fs "{"y" * 100}"...: 0 documents, 0 versions',
        f'  {"k" * 100} "share": 0 documents, 0 versions',
        f'  {"k" * 100}... "share": 0 documents, 0 versions',
    ]


def test_inspect_prints_nothing_of_exports_it_cannot_read(tmp_path, capsys):
    cell = HonestCell(tmp_path / "cell")
    cell.source()
    later = cell.export(cell.export())
    after = cell.export(later)
    shutil.copytree(GOLDEN_BAG, tmp_path / "bag")
    write(tmp_path / "bag/data/records/version.jsonl", "{}\n")

    for paths, message in (
        ([tmp_path / "bag"], "version.jsonl:1: "),
        # The rest of the message is that of the system.
        ([tmp_path / "missing"], "missing"),
        ([later.path, after.path], "no full export was given"),
    ):
        assert main(["inspect", *map(str, paths)]) == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err.startswith("mekoria inspect: ")
        assert message in captured.err


# mekoria schema


def test_schema_prints_the_files_of_the_spec(capfdbinary):
    files = {path.name: path.read_bytes() for path in (SPEC / "schema").glob("*.json")}

    assert main(["schema"]) == 0
    names = capfdbinary.readouterr().out.decode().splitlines()
    assert [f"{name}.schema.json" for name in names] == sorted(files)
    for name in names:
        assert main(["schema", name]) == 0
        assert capfdbinary.readouterr().out == files[f"{name}.schema.json"]


def test_schema_prints_the_bytes_with_any_encoding():
    done = run("schema", "version", env={"PYTHONIOENCODING": "utf-16"})
    assert done.stdout == (SPEC / "schema/version.schema.json").read_bytes()


def test_schema_refuses_another_name(capsys):
    for name in ("nope", "version.schema.json", "../schema/version"):
        with pytest.raises(SystemExit) as exit_info:
            main(["schema", name])
        assert exit_info.value.code == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "invalid choice" in captured.err
        with pytest.raises(ValueError, match="there is no schema"):
            schema.read(name)


# The package


def test_package_license_is_a_copy_of_the_repository_license():
    python_dir = Path(__file__).resolve().parents[1]
    packaged = (python_dir / "LICENSE").read_bytes()

    assert packaged == (python_dir.parent / "LICENSE").read_bytes()
