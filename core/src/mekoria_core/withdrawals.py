"""Take back an answer or a send that was wrong, and what is wrong because of it.

    store.append(take_back(store, claim, person_id))

A shared reason is about a file, and not about the send. If the send or the file was a
wrong one, the shared reason is wrong too, and those who see it cannot notice. The
person who takes something back can often not see it either: the file was moved, or the
reason is one of a colleague. So this looks for it with the role of the app, which reads
every record. Decision 0013 has the reasons.

Sections named here are those of the spec, in `spec/spec.md`.
"""

from collections.abc import Iterable, Iterator, Sequence
from typing import Any

from mekoria import ids
from mekoria.models import (
    Decision,
    Edge,
    Event,
    Labels,
    StatedReason,
    record_from_dict,
)
from mekoria.sdk import Draft
from mekoria_core.reasons import SHARED_AS, SHARED_REASON, withdrawal
from mekoria_core.store import Store, _closing
from mekoria_core.texts import _EQUAL_TEXT, _MAILBOX, _kind, _versions
from mekoria_core.triage import _claims, _ends, _withdrawn

type _Claim = Decision | Edge | Event


def take_back(
    store: Store, claim: _Claim, person_id: str, *, instead: str | None = None
) -> list[Draft]:
    """Return the Events that withdraw a claim, and what is wrong because of it. Write
    them in one call of `Store.append`. If the connection was lost, give it the same
    drafts again.

    claim is one of these, as `Reader` gives it:

    - A reason. If it is shared, both Decisions are withdrawn. claim can be either of
      the two.
    - The Edge of a "yes". Then the file was a wrong one. So this also withdraws the
      shared reasons about a file with the same bytes that belong to a send of the same
      copy. It leaves them if another Edge still connects such a copy with such a file:
      one that a person decided, or one of the rule `equal-text`.
    - The Event of a send, because the message never left. The shared reasons about it
      are withdrawn too.

    In the last two cases, the reasons about the sends stay.

    instead has other words for a reason. Then there is a new Decision too, about the
    same send, stated by this person. It is not shared. It gets the labels that the old
    one has now, such as `confidentiality`. This works at any time. The question about
    the reason can be gone: it comes for 14 days after the send, and only as long as the
    person can read both files.

    person_id is the id of the Person who takes the claim back. The store does not check
    that they may do so. The drafts can name records that this person cannot see, so do
    not show them.

    This leaves out what is withdrawn already, so the list can be empty. What was
    withdrawn stays in the cell. If a reason was about two files, this does not withdraw
    the Edge between them. For a "yes", it does not compare texts. So it does not find
    the sends of another copy with the same text and other bytes, and a "yes" for such a
    copy does not keep a reason.

    Raises ValueError if claim is an Edge that no person decided, or an Event that
    cannot be withdrawn (section 3.4). With instead, also raises it if claim is no
    reason that a person stated, if the words are empty, or if the reason was taken
    back already.
    """
    wrong = _wrong(store, claim)
    [reason, labels] = wrong[0]
    left = [one for one, labels in wrong if not labels.withdrawn]
    drafts = [withdrawal(ids.uuid7(), one.id, person_id) for one in left]
    if instead is None:
        return drafts
    if not isinstance(reason, Decision) or not isinstance(reason.reason, StatedReason):
        raise ValueError("this is no reason that a person stated")
    if not instead.strip():
        raise ValueError("the reason is empty")
    if labels.withdrawn:
        raise ValueError("this reason was taken back already")
    ours = (SHARED_AS, SHARED_REASON)
    kept = {name: one for name, one in labels.to_dict().items() if name not in ours}
    fields = {
        "subject_id": reason.subject_id,
        "statement": reason.statement,
        "reason": {"kind": "stated", "text": instead, "stated_by": person_id},
        "occurred_at": reason.occurred_at,
        "labels": kept,
    }
    return [*drafts, Draft(Decision, ids.uuid7(), fields)]


@_closing
def _wrong(store: Store, claim: _Claim) -> list[tuple[_Claim, Labels]]:
    """Return a claim that is wrong, or for a shared reason the one about the send, and
    then the other claims that are wrong too, each with the labels that it has now."""
    claims = _claims(store)
    pairs = list(_shared(claims))
    found: list[_Claim] = [claim]
    match claim:
        case Decision():
            for reason, shared in pairs:
                if claim.id in (reason["id"], shared["id"]):
                    found = [_decision(reason), _decision(shared)]
        case Edge() if claim.decided_by.kind == "person":
            found += map(_decision, _of_wrong_file(store, claim, claims, pairs))
        case Event() if claim.action not in ("relabeled", "embedded"):
            found += [
                _decision(shared)
                for reason, shared in pairs
                if reason["subject_id"] == claim.id
            ]
        case _:
            raise ValueError(f"a person cannot take back this {claim.type}")
    relabels = store._relabels(one.id for one in found)
    return [(one, relabels.labels(one)) for one in found]


def _decision(body: dict[str, Any]) -> Decision:
    record = record_from_dict(body)
    assert isinstance(record, Decision)
    return record


def _shared(
    claims: Iterable[dict[str, Any]],
) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
    """Yield the Decision about the send and the one about the file of each reason that
    a person shared. The label of another program can have any value."""
    decisions = {one["id"]: one for one in claims if one["type"] == "decision"}
    for one in decisions.values():
        id = one["labels"].get(SHARED_AS)
        shared = decisions.get(id) if isinstance(id, str) else None
        if shared is not None and SHARED_REASON in shared["labels"]:
            yield one, shared


def _of_wrong_file(
    store: Store,
    yes: Edge,
    claims: Iterable[dict[str, Any]],
    pairs: Iterable[tuple[dict[str, Any], dict[str, Any]]],
) -> Iterator[dict[str, Any]]:
    """Yield the shared reasons that are about the file of a yes, and no longer right
    without it. As for the questions, an answer counts for every file with its bytes and
    for every copy with those of the sent one."""
    edges = [
        one
        for one in claims
        if one["type"] == "edge" and one["id"] != yes.id
        # One of a person has no rule. The questions do not count other rules.
        if one["decided_by"].get("rule") in (None, _EQUAL_TEXT)
    ]
    for copy_id, file_id in _copy_and_file(yes.to_dict()):
        [copy, file] = _digests(store, [copy_id, file_id])
        # An Edge between two files of a folder says that they are versions of one file,
        # also if one of them has the bytes of the copy.
        copies = {
            one["id"]
            for _, one, document in _versions(store, "digest", [copy])
            if _kind(store, document["source_id"]) == _MAILBOX
        }
        if copy_id not in copies:
            continue
        others = [
            (record_from_dict(one), other)
            for one in edges
            for id, other in _copy_and_file(one)
            if id in copies
        ]
        # Somebody can have taken back one of these too.
        withdrawn = _withdrawn(store, [edge for edge, _ in others])
        known = [other for edge, other in others if edge.id not in withdrawn]
        if file in (copy, *_digests(store, known)):
            continue
        sends = {one.id for one in store.events(copy_id)}
        of_sends = [shared for reason, shared in pairs if reason["subject_id"] in sends]
        named = _digests(store, [shared["subject_id"] for shared in of_sends])
        for shared, digest in zip(of_sends, named, strict=True):
            if digest == file:
                yield shared


def _copy_and_file(edge: dict[str, Any]) -> Iterator[tuple[str, str]]:
    """Yield the ids of the sent copy and of the file that an Edge connects, in each way
    in which the questions read it."""
    ends = _ends(edge)
    yield ends
    if edge["relation"] != "derived_from":
        # Another program can name the file first.
        yield ends[::-1]


def _digests(store: Store, version_ids: Sequence[str]) -> list[str]:
    """Return the digest of each of some Versions."""
    versions = {one["id"]: one for _, one, _ in _versions(store, "id", version_ids)}
    # A Decision with the label of a shared reason can be about another record, if
    # another program wrote it.
    return [
        versions[id]["content"]["digest"] if id in versions else ""
        for id in version_ids
    ]
