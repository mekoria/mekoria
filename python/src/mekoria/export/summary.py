"""What `mekoria inspect` shows of one export, or of the exports of a series."""

import os
from collections.abc import Sequence
from typing import Any

from mekoria.export.reader import Export
from mekoria.export.series import Series
from mekoria.models import Document, Source, Version


def summarize(paths: Sequence[str | os.PathLike]) -> dict[str, Any]:
    """Return what the exports say they are and hold, as JSON values.

    One export is read alone, and can be an incremental one. Several are read as a
    series, so they need to be a whole one. This reads every Source, Document,
    Version, Event and Tombstone, and no content. It raises what `Export`, `Series`
    and their `records` raise.

    - `exports` has the path, the manifest and the checkpoint of each export, in the
      order of the series.
    - `sources` has the number of Documents and Versions of each Source. If a
      Document is of a Source that is not in the exports, `kind` and `account` of
      that Source are null.
    - `versions_without_document` is the number of Versions whose Document is not
      in the exports, so their Source is not known. `sources` does not count them.
    - `content` has the number of Versions with each kind of content pointer. Each
      Version has one: that of the `embedded` Event that targets it, if there is
      one, or its own.
    - `destroyed` is the number of those Versions that a Tombstone targets, and
      `destroyed_not_here` the number of targets that are not in the exports.
    """
    opened = Export(paths[0]) if len(paths) == 1 else Series(paths)
    exports = opened.exports if isinstance(opened, Series) else (opened,)

    sources: dict[str, dict[str, Any]] = {}

    def entry(id: str, kind: str | None = None, account: str | None = None):
        empty = {"kind": kind, "account": account, "documents": 0, "versions": 0}
        return sources.setdefault(id, {"id": id, **empty})

    for source in opened.records(Source):
        entry(source.id, source.kind, source.account)
    source_of: dict[str, dict[str, Any]] = {}
    for document in opened.records(Document):
        source_of[document.id] = entry(document.source_id)
        source_of[document.id]["documents"] += 1

    orphans = 0
    content = {"embedded": 0, "referenced": 0, "fingerprint": 0}
    embedded = {target for one in exports for target in one._embedded()}
    targets = opened.destroyed()
    destroyed = set()
    for version in opened.records(Version):
        if version.document_id in source_of:
            source_of[version.document_id]["versions"] += 1
        else:
            orphans += 1
        content["embedded" if version.id in embedded else version.content.kind] += 1
        if version.id in targets:
            destroyed.add(version.id)

    def order(found: dict[str, Any]) -> tuple:
        # Those without a Source record are last.
        texts = (found[name] or "" for name in ("kind", "account", "id"))
        return (found["kind"] is None, *texts)

    return {
        "exports": [
            {
                "path": str(one.path),
                "manifest": one.manifest.to_dict(),
                "checkpoint": one.manifest.checkpoint().to_dict(),
            }
            for one in exports
        ],
        "sources": sorted(sources.values(), key=order),
        "versions_without_document": orphans,
        "content": content,
        "destroyed": len(destroyed),
        "destroyed_not_here": len(targets - destroyed),
    }
