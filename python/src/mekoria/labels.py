"""The labels that a record has after it was written (spec section 3.4).

A record is never rewritten. A `relabeled` Event changes the labels of its target, and
`Relabels` puts these changes together.
"""

from typing import Any

from mekoria.models import Event, Labels, Record

_REMOVED = object()
"""The value of a label that an Event removed. A label can be null."""


class Relabels:
    """What `relabeled` Events changed, to give effective labels.

    Add the records in any order: their `seq` says which change came last.
    """

    def __init__(self) -> None:
        self._last: dict[str, dict[str, tuple[int, Any]]] = {}
        """The last value that an Event gave each label, after the `seq` of that Event,
        by the target's id."""
        self._seqs: set[int] = set()

    def add(self, record: Record) -> None:
        """Add a record. One that is not a `relabeled` Event changes no label.

        Raises ValueError if another `relabeled` Event with its `seq` was added: nothing
        says then which one came first.
        """
        if not isinstance(record, Event) or record.changes is None:
            return
        if record.seq in self._seqs:
            raise ValueError(f"two relabeled Events have the seq {record.seq}")
        self._seqs.add(record.seq)
        changes = record.changes.to_dict()
        given = dict.fromkeys(changes.get("unset", ()), _REMOVED)
        given.update(changes.get("set", {}))
        last = self._last.setdefault(record.target_id, {})
        for name, value in given.items():
            if name not in last or last[name][0] < record.seq:
                last[name] = (record.seq, value)

    def labels(self, record: Record) -> Labels:
        """Return the labels of a record after the Events that were added."""
        last = self._last.get(record.id)
        if last is None:
            return record.labels
        labels = record.labels.to_dict()
        labels.update({name: value for name, (_, value) in last.items()})
        return Labels.model_validate(
            {name: value for name, value in labels.items() if value is not _REMOVED}
        )
