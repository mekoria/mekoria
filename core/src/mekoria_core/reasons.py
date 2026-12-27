"""The labels of a reason that a person shares with everyone who can open the file.

A shared reason is in the cell twice. The one Decision is about the send, as for every
reason, and the other one about the file. Only those who can read the message see the
first one. Each of the two has a label of its own (section 3.4), so that a program finds
the second one from the first, and knows that a person chose to share it. Decision 0013
has the reasons for this.

`Reader.decisions` and `take_back` read these labels as they were written, also if an
Event changed one later. The filter of an export gets them as they are at that time.

Sections named here are those of the spec, in `spec/spec.md`.
"""

from mekoria.models import Event
from mekoria.sdk import Draft

SHARED_AS = "x-shared-as"
"""The label of the Decision about the send. Its value is the id of the one about the
file. That one comes before it, so whoever reads the last ones first meets this one
first."""
SHARED_REASON = "x-shared-reason"
"""The label of the Decision about the file. Its value is `true`. A Decision about a
file that does not have it is one of another program, and nobody chose to share it."""


def withdrawal(id: str, target_id: str, person_id: str) -> Draft:
    """Return the Event, with this id, with which a person withdraws a record."""
    fields = {
        "action": "relabeled",
        "actor_id": person_id,
        "target_id": target_id,
        "changes": {"set": {"withdrawn": True}},
    }
    return Draft(Event, id, fields)
