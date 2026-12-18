import argparse
import json
import sys
from collections.abc import Sequence
from itertools import groupby

from mekoria import __version__
from mekoria.errors import MekoriaError
from mekoria.validate import Report, validate

EXIT_CODES = {"valid": 0, "invalid": 1, "incomplete": 3}
CANNOT_VALIDATE = 2
SHOWN = 10


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mekoria",
        description="Tools for the Mekoria open format.",
    )
    parser.add_argument("--version", action="version", version=f"mekoria {__version__}")
    commands = parser.add_subparsers(title="commands")
    _add_validate(commands)
    options = parser.parse_args(argv)
    if "run" not in options:
        parser.print_help()
        return 0
    return options.run(options)


def _add_validate(commands) -> None:
    command = commands.add_parser(
        "validate",
        help="check one or more exports against the spec",
        description=(
            "Check one or more exports against spec v0.1. Give all the exports "
            "you have of one cell together, so that each can be checked against "
            "the others."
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
        "--head",
        action="append",
        default=[],
        metavar="EXPORT_ID=HASH",
        help=(
            "the cell's chain hash at the time of an export, if you have it from "
            "somewhere else. Can be repeated."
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
    try:
        heads = {}
        for text in options.head:
            id, equals, digest = text.partition("=")
            if not equals:
                raise ValueError(f"--head {text} is not EXPORT_ID=HASH")
            heads[id] = digest
        report = validate(options.exports, heads=heads)
    except (OSError, MekoriaError, ValueError) as error:
        print(f"mekoria validate: {_printable(str(error))}", file=sys.stderr)
        return CANNOT_VALIDATE
    if options.json:
        # ASCII only, so that no name in an export can upset the terminal.
        print(json.dumps(report.as_dict(), indent=2))
    else:
        for line in _lines(report, None if options.all else SHOWN):
            print(_printable(line))
    return EXIT_CODES[report.result]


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


def _lines(report: Report, limit: int | None):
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
