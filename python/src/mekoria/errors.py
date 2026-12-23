"""The errors that this package defines.

    from mekoria.errors import MekoriaError

    try:
        export = Export("path/to/export")
    except MekoriaError as error:
        print(error)

Every one of them is a `MekoriaError`. A function of this package also raises
`TypeError` or `ValueError` for an argument that it cannot use, `OSError` for a
file that it cannot read or write, and Pydantic's `ValidationError` for a record
that a model rejects. Those are not `MekoriaError`.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mekoria.export.reader import ContentState
    from mekoria.models import Version


class MekoriaError(Exception):
    """An error that this package defines."""


class NotIJson(MekoriaError, ValueError):
    """The bytes are not an I-JSON message."""


class LimitReached(MekoriaError):
    """Something was not read or not written because it is over a limit."""


class UnsupportedVersion(MekoriaError):
    """An export follows a version of the spec that this package does not know."""


class ExportError(MekoriaError, ValueError):
    """An export does not follow the spec where it was read.

    The message names the file and the line.
    """


class ContentUnavailable(MekoriaError):
    """An export does not have the right bytes of a Version. state says why."""

    def __init__(self, version: "Version", state: "ContentState") -> None:
        super().__init__(version, state)
        self.version = version
        self.state = state

    def __str__(self) -> str:
        return f"the content of Version {self.version.id} is {self.state}"
