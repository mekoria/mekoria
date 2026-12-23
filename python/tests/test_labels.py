"""The effective labels of a record, from `relabeled` Events in any order."""

from itertools import permutations

import pytest
from spec_support import example
from test_spec_schema import changed

from mekoria.labels import Relabels
from mekoria.models import Event, Record, record_from_dict


def relabeled(seq: int, target: Record, **changes: object) -> Event:
    event = changed(
        "event", action="relabeled", seq=seq, target_id=target.id, changes=changes
    )
    return Event.model_validate(event)


def document(**labels: object) -> Record:
    return record_from_dict({**example("document"), "labels": labels})


def test_the_events_can_be_added_in_any_order():
    record = document(**{"x-a": 0, "x-b": 0, "confidentiality": "internal"})
    events = [
        relabeled(11, record, set={"x-a": 1}, unset=["x-b"]),
        relabeled(12, record, set={"x-b": 2, "x-c": None}),
        # Positions are numbers: as text, 9 comes after 11.
        relabeled(9, record, unset=["x-a", "confidentiality"]),
        relabeled(100, record, set={"x-d": 3}, unset=["x-b"]),
    ]

    for order in permutations(events):
        relabels = Relabels()
        for event in order:
            relabels.add(event)
        # A label can have the value null.
        assert relabels.labels(record).to_dict() == {"x-a": 1, "x-c": None, "x-d": 3}


def test_only_relabeled_events_of_the_record_change_its_labels():
    record = document(confidentiality="internal")
    other = record_from_dict(example("version"))
    sent = record_from_dict(changed("event", target_id=record.id))
    relabels = Relabels()

    for one in (record, other, sent):
        relabels.add(one)
    relabels.add(relabeled(1, other, set={"confidentiality": "restricted"}))

    assert relabels.labels(record) == record.labels
    assert relabels.labels(other).confidentiality == "restricted"


@pytest.mark.parametrize("target", ["document", "version"])
def test_two_events_cannot_have_one_seq(target):
    relabels = Relabels()
    relabels.add(relabeled(5, document(), set={"x-a": 1}))

    with pytest.raises(ValueError, match="two relabeled Events have the seq 5"):
        relabels.add(relabeled(5, record_from_dict(example(target)), unset=["x-a"]))
