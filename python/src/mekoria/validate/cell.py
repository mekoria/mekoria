"""The checks across runs of one cell: spec section 8.5."""

from collections import defaultdict

from mekoria.bag import MANIFEST
from mekoria.validate.export import Export
from mekoria.validate.report import Recorder
from mekoria.validate.run import UNREADABLE, Run
from mekoria.values import body_digest, canonical, instant


def _exports(runs: list[Run]) -> list[Export]:
    """Return each export once, because runs can share exports."""
    found = {id(export): export for run in runs for export in run.exports}
    return list(found.values())


def check_cell(runs: list[Run], report: Recorder) -> None:
    """Make the checks of section 8.5 on all the runs of one cell."""
    _check_destroyed(_exports(runs), report)
    if len(runs) < 2:
        return
    _check_records(runs, report)
    _check_kept(runs, report)
    good = [run for run in runs if run.chain_ok]
    for run in runs:
        if not run.chain_ok:
            checks = ("cell-chain", "cell-chain-kept", "cell-filter-kept")
            reason = "a chain check failed or was not made"
            report.skip(checks, run.exports[-1].path, reason)
    _check_chain(good, report)
    _check_filter(good, runs, report)


def _check_destroyed(exports: list[Export], report: Recorder) -> None:
    for holder in exports:
        if not holder.complete:
            report.skip("cell-destroyed", holder.path, UNREADABLE)
        for record in holder.records:
            if record["type"] != "tombstone":
                continue
            occurred = instant(record["occurred_at"])
            recorded = instant(record["recorded_at"])
            for export in exports:
                if occurred <= export.created < recorded:
                    message = (
                        "its recorded_at is later than the created_at of export "
                        f"{export.id}, and its occurred_at is not"
                    )
                    report.fail("cell-destroyed", holder.path, record["id"], message)


def _check_records(runs: list[Run], report: Recorder) -> None:
    first: dict[str, tuple[Run, dict]] = {}
    for run in runs:
        for id, record in run.held.items():
            _, other = first.setdefault(id, (run, record))
            # Runs that share an export share its record objects.
            if other is not record and canonical(other) != canonical(record):
                export = run.exports[run.place[id]]
                message = "another run has a different record with this id"
                report.fail("cell-record", export.path, id, message)
        if not run.is_complete:
            report.skip("cell-record", run.exports[-1].path, UNREADABLE)


def _check_kept(runs: list[Run], report: Recorder) -> None:
    exports = _exports(runs)
    for run in runs:
        if not run.is_whole or run.is_filtered:
            continue
        last = run.exports[-1]
        if not all(other.is_complete for other in runs):
            report.skip("cell-record-kept", last.path, UNREADABLE)
        if not run.is_complete:
            continue
        message = (
            f"the run that ends with export {last.id} does not have this record, "
            "and it must"
        )
        for export in exports:
            for record in export.records:
                id = record["id"]
                if id not in run.held and instant(record["recorded_at"]) <= (
                    last.created
                ):
                    report.fail("cell-record-kept", export.path, id, message)


def _check_chain(runs: list[Run], report: Recorder) -> None:
    following: dict[str | None, str] = {}
    hashes: list[set[str | None]] = []
    for run in runs:
        previous = run.exports[0].run_manifest["chain"]["base"]
        own = {previous}
        for export in run.exports:
            for number, digest in enumerate(export.hashes, start=1):
                if following.setdefault(previous, digest) != digest:
                    message = "another run has a different record at this place"
                    where = f"data/chain.jsonl:{number}"
                    report.fail("cell-chain", export.path, where, message)
                previous = digest
                own.add(digest)
        hashes.append(own)

    # Each chain hash that a whole run needs if it ends at the time or later.
    needed: list[tuple[int, str | None, str, str, str]] = []
    for export in _exports(runs):
        head = export.run_manifest["chain"]["head"]
        needed.append((export.created, head, export.path, MANIFEST, "in chain.head"))
        for record, digest in zip(export.chained, export.chained_hashes, strict=True):
            time, id = instant(record["recorded_at"]), record["id"]
            needed.append((time, digest, export.path, id, "of this record"))
    for run, own in zip(runs, hashes, strict=True):
        if not run.is_whole:
            continue
        last = run.exports[-1]
        for time, digest, path, where, what in needed:
            if time <= last.created and digest not in own:
                message = (
                    f"the run that ends with export {last.id} does not have the "
                    f"chain hash {what}, and it must"
                )
                report.fail("cell-chain-kept", path, where, message)


def _check_filter(good: list[Run], runs: list[Run], report: Recorder) -> None:
    filtered = [run for run in good if run.is_filtered]
    if not filtered:
        return
    targeting: dict[str, dict] = {}
    for export in _exports(runs):
        for record in export.records:
            if record["type"] == "tombstone" or record.get("action") == "relabeled":
                targeting[body_digest(record)] = record
    for run in filtered:
        for export in run.exports:
            assert export.lines is not None  # The chain of a good run was read.
            for number, line in enumerate(export.lines, start=1):
                record = targeting.get(line.get("omitted", ""))
                if record and record["target_id"] in run.held:
                    message = (
                        f"the filter left out {record['id']}, and the run has "
                        "the record it targets"
                    )
                    where = f"data/chain.jsonl:{number}"
                    report.fail("cell-filter-kept", export.path, where, message)


def by_cell(runs: list[Run]) -> list[list[Run]]:
    """Group runs by the cell of their first export."""
    found = defaultdict(list)
    for run in runs:
        found[run.exports[0].run_manifest["cell_id"]].append(run)
    return list(found.values())
