import argparse
import errno
import json
import os
import sys
from collections.abc import Iterable, Iterator, Sequence
from contextlib import suppress
from itertools import groupby
from typing import Any, TextIO

from mekoria import __version__, schema
from mekoria.errors import MekoriaError
from mekoria.validate import Report, validate
from mekoria.validate.checkpoint import read_checkpoint
from mekoria.values import Limits, parse

EXIT_CODES = {"valid": 0, "invalid": 1, "incomplete": 3}
NO_RESULT = 2
"""The exit status of a command that could not do its work. argparse uses it too."""
SHOWN = 10
"""How many findings of each check or note validate prints without --all."""
LONGEST = 100
"""How many characters of a name from an export inspect prints as text."""
CHECKPOINT_BYTES = 1024 * 1024
"""The largest file that validate takes as a checkpoint. One needs about 300."""


def main(argv: Sequence[str] | None = None) -> int:
    for name in ("stdout", "stderr"):
        # Python has None for a stream that was closed when it started.
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w"))
    program = "mekoria"
    try:
        try:
            parser = _parser()
            options = parser.parse_args(argv)
            if options.command is None:
                parser.print_help()
                return 0
            program = f"mekoria {options.command}"
            return options.run(options)
        finally:
            # Here, so that an error of the last write is caught below.
            sys.stdout.flush()
            sys.stderr.flush()
    except (OSError, MekoriaError, ValueError) as error:
        if not _is_closed_pipe(error):
            with suppress(OSError, ValueError):
                print(f"{program}: {_printable(str(error))}", file=sys.stderr)
        _drop_unwritten(sys.stdout)
        _drop_unwritten(sys.stderr)
        return NO_RESULT


def _is_closed_pipe(error: Exception) -> bool:
    """Tell whether the program that read the output, such as head, has ended.

    That is no error to report. Windows gives EINVAL for it, as it does for a file
    name that it does not accept. An error about a file has its name.
    """
    if isinstance(error, BrokenPipeError):
        return True
    return (
        sys.platform == "win32"
        and isinstance(error, OSError)
        and error.errno == errno.EINVAL
        and error.filename is None
    )


def _drop_unwritten(stream: TextIO) -> None:
    """Drop what cannot be written to a stream.

    Python would write it again when it exits, and exit with status 120.
    """
    try:
        stream.flush()
    except (OSError, ValueError):
        # A stream that is closed or has no descriptor, which another program can
        # put in place of the real one, raises again: there is nothing to do.
        with suppress(OSError, ValueError), open(os.devnull, "wb") as nowhere:
            os.dup2(nowhere.fileno(), stream.fileno())


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mekoria",
        description="Tools for the Mekoria open format.",
    )
    parser.add_argument("--version", action="version", version=f"mekoria {__version__}")
    commands = parser.add_subparsers(title="commands", dest="command")
    _add_validate(commands)
    _add_inspect(commands)
    _add_schema(commands)
    return parser


def _add_validate(commands) -> None:
    command = commands.add_parser(
        "validate",
        help="check one or more exports against the spec",
        description=(
            f"Check one or more exports against spec v{schema.SPEC_VERSION}. Give all "
            "the exports you have of one cell together, so that each can be checked "
            "against the others."
        ),
        epilog=(
            "Exit status: 0 if the exports are valid, 1 if a check failed, 3 if no "
            "check failed and some were not made, 2 if there is no result."
        ),
    )
    command.add_argument(
        "exports", nargs="+", metavar="EXPORT", help="the directory of an export"
    )
    command.add_argument(
        "--checkpoint",
        action="append",
        default=[],
        metavar="FILE",
        help=(
            "a JSON file with a checkpoint of the cell, if you have one from "
            "somewhere else than the exports. Can be repeated."
        ),
    )
    command.add_argument(
        "--json", action="store_true", help="print the whole report as JSON"
    )
    command.add_argument(
        "--all",
        action="store_true",
        help=f"print every finding, not the first {SHOWN} of each check or note",
    )
    command.set_defaults(run=_validate)


def _validate(options: argparse.Namespace) -> int:
    checkpoints = [_read_checkpoint(path) for path in options.checkpoint]
    report = validate(options.exports, checkpoints=checkpoints)
    if options.json:
        _print_json(report.as_dict())
    else:
        _print_lines(_report_lines(report, None if options.all else SHOWN))
    return EXIT_CODES[report.result]


def _read_checkpoint(path: str) -> dict[str, Any]:
    """Return the JSON object of a file, with the path in the message of an error."""
    with open(path, "rb") as file:
        # One byte more than parse takes, so that it refuses a larger file.
        data = file.read(CHECKPOINT_BYTES + 1)
    try:
        value = parse(data, Limits(json_bytes=CHECKPOINT_BYTES))
        read_checkpoint(value)
    except (MekoriaError, TypeError, ValueError) as error:
        raise ValueError(f"{path}: {error}") from None
    return value


def _add_inspect(commands) -> None:
    command = commands.add_parser(
        "inspect",
        help="show what an export covers and holds",
        description=(
            "Show what an export covers and holds: its manifest, its sources and the "
            "kinds of content. Give the full export of a series and every one after "
            "it to see them as one. This reads no content, and it does not check "
            "that the export is right: validate does."
        ),
        epilog=(
            "Exit status: 0, or 2 if the exports cannot be read or the output cannot "
            "be written."
        ),
    )
    command.add_argument(
        "exports", nargs="+", metavar="EXPORT", help="the directory of an export"
    )
    command.add_argument(
        "--json", action="store_true", help="print the manifests and the counts as JSON"
    )
    command.set_defaults(run=_inspect)


def _inspect(options: argparse.Namespace) -> int:
    # Here, because it imports Pydantic, which the other commands do not need.
    from mekoria.export.summary import summarize

    summary = summarize(options.exports)
    if options.json:
        _print_json(summary)
    else:
        _print_lines(_summary_lines(summary))
    return 0


def _add_schema(commands) -> None:
    names = schema.names()
    command = commands.add_parser(
        "schema",
        help="print the JSON Schemas of the spec",
        description=(
            f"Print a JSON Schema of spec v{schema.SPEC_VERSION}, or the names of all "
            "of them. A schema refers to others by their file name, which is the "
            "name with .schema.json after it."
        ),
    )
    command.add_argument(
        "name",
        nargs="?",
        choices=names,
        metavar="NAME",
        help=f"one of {', '.join(names)}. Without it, the names are printed.",
    )
    command.set_defaults(run=_schema)


def _schema(options: argparse.Namespace) -> int:
    if options.name is None:
        _print_lines(schema.names())
    else:
        # The bytes, so that a file made from the output is the same on each system.
        # Not sys.stdout.buffer: if Python runs without buffers, its write can write
        # a part only, and raises no error.
        with open(sys.stdout.fileno(), "wb", closefd=False) as out:
            out.write(schema.read(options.name))
    return 0


def _print_json(value: dict[str, Any]) -> None:
    # ASCII only, so that no name in an export can upset the terminal.
    print(json.dumps(value, indent=2))


def _print_lines(lines: Iterable[str]) -> None:
    for line in lines:
        print(_printable(line))


def _printable(text: str) -> str:
    """Escape what could control a terminal: an export can hold any name."""
    encoding = sys.stdout.encoding or "utf-8"
    shown = "".join(
        character
        if character.isprintable()
        else character.encode("unicode_escape", "surrogatepass").decode()
        for character in text
    )
    return shown.encode(encoding, "backslashreplace").decode(encoding)


def _summary_lines(summary: dict[str, Any]) -> Iterator[str]:
    """Yield the lines of what inspect found for a person to read."""
    for export in summary["exports"]:
        manifest = export["manifest"]
        scope, tree = manifest["scope"], manifest["tree"]
        covers = scope["range"]
        if covers == "incremental":
            covers += f", after export {scope['previous_export_id']}"
        records = ", ".join(
            f"{number} {name}"
            for name, number in manifest["record_counts"].items()
            if number
        )
        yield export["path"]
        yield f"  export      {manifest['export_id']}"
        yield f"  cell        {manifest['cell_id']}"
        yield f"  created at  {manifest['created_at']}"
        yield f"  range       {covers}"
        is_included = scope["content"] == "included"
        yield f"  content     {'included' if is_included else 'omitted, records only'}"
        if "filter" in scope:
            held = sum(manifest["record_counts"].values())
            number = _count(tree["size"] - tree["base"] - held, "record")
            yield f"  left out    {number}: {_quoted(scope['filter']['description'])}"
        yield f"  records     {records or 'none'}"
        yield f"  tree size   {tree['size']}"
        yield f"  tree root   {tree['root']}"
        yield ""
    sources, orphans = summary["sources"], summary["versions_without_document"]
    yield "Sources:" if sources or orphans else "Sources: none"
    for source in sources:
        name = f"{source['id']}, which is not here"
        if source["kind"] is not None:
            kind = source["kind"]
            name = f"{kind[:LONGEST]}{_dots(kind)} {_quoted(source['account'])}"
        documents = _count(source["documents"], "document")
        yield f"  {name}: {documents}, {_count(source['versions'], 'version')}"
    if orphans:
        yield f"  of documents that are not here: {_count(orphans, 'version')}"
    if orphans or any(source["kind"] is None for source in sources):
        if summary["exports"][0]["manifest"]["scope"]["range"] == "incremental":
            yield "  An earlier export of the series can have what is not here. Give"
            yield "  the full export and every one after it to see them as one."
        else:
            yield "  No earlier export can have what is not here. mekoria validate says"
            yield "  what is wrong."
    content = summary["content"]
    kinds = [
        f"{content[kind]} {kind}"
        for kind in ("embedded", "referenced", "fingerprint")
        if content[kind]
    ]
    yield ""
    yield f"Content pointers of the versions: {', '.join(kinds) or 'none'}"
    if here := summary["destroyed"]:
        yield f"  Tombstones say that the content of {here} of them was destroyed."
    if elsewhere := summary["destroyed_not_here"]:
        versions = _count(elsewhere, "version")
        yield f"  Tombstones say that the content of {versions} not here was destroyed."


def _quoted(text: str) -> str:
    """Return the start of a text in quotes, so that it ends where it seems to."""
    return json.dumps(text[:LONGEST], ensure_ascii=False) + _dots(text)


def _dots(text: str) -> str:
    """Return what stands for the rest of a text that is cut."""
    return "..." if len(text) > LONGEST else ""


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _report_lines(report: Report, limit: int | None) -> Iterator[str]:
    """Yield the lines of a report for a person to read."""
    yield f"Result: {report.result}"
    yield ""
    for export in report.exports:
        about = "no usable manifest"
        if export.export_id:
            about = f"{export.range} export {export.export_id} of {export.created_at}"
        yield f"{export.path}: {about}, {export.records} records"
    many = len(report.exports) > 1
    for title, findings in (
        ("Failed checks", report.failed),
        ("Notes, which are not errors", report.notes),
    ):
        if not findings:
            continue
        yield ""
        yield f"{title}:"
        for name, group in groupby(findings, key=lambda finding: finding.name):
            found = list(group)
            yield f"  {name} ({len(found)})"
            for finding in found[:limit]:
                place = f"{finding.export}: " if many else ""
                yield f"    {place}{finding.where}: {finding.message}"
            if limit is not None and len(found) > limit:
                yield f"    and {len(found) - limit} more. Use --all to see them."
    if report.not_made:
        yield ""
        yield "Checks not made, or not on everything:"
        by_reason: dict[tuple[str, str], list[str]] = {}
        for skipped in report.not_made:
            key = (skipped.export, skipped.reason)
            by_reason.setdefault(key, []).append(skipped.name)
        for (export, reason), names in by_reason.items():
            place = f"{export}: " if many else ""
            yield f"  {place}{reason}: {', '.join(names)}"
