"""The record types of spec v0.2 as Pydantic models.

A model takes the values that the record's JSON Schema accepts and that follow the
rules of the spec for one record. The rules that compare records need
`mekoria.validate`.

    record = read_record(line)
    line = record.to_json()

Identifiers, timestamps and digests are the text that the record has, so a record
that is read and written again keeps its hash. `mekoria.values.instant` gives the
nanoseconds since 1970 of a timestamp.
"""

import json
import re
from collections.abc import Callable, Generator, Mapping
from copy import deepcopy
from functools import cache
from itertools import islice
from typing import TYPE_CHECKING, Annotated, Any, ClassVar, Literal, Self, TypeVar

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    ValidationError,
    ValidationInfo,
    model_serializer,
    model_validator,
)
from pydantic_core import core_schema

from mekoria.errors import LimitReached
from mekoria.rules import broken_rules, can_be_held, references
from mekoria.tree import leaf_hash, to_text
from mekoria.values import (
    MAX_INTEGER,
    Limits,
    canonical,
    check_i_json,
    check_length,
    is_real_date,
    json_text,
    parse,
)

__all__ = [
    "AccessEntry",
    "Connector",
    "Decision",
    "Document",
    "Edge",
    "Embedded",
    "Event",
    "Evidence",
    "Fingerprint",
    "Identifier",
    "InferredReason",
    "LabelChanges",
    "Labels",
    "Person",
    "PersonDecided",
    "Policy",
    "Record",
    "Referenced",
    "Retention",
    "RuleDecided",
    "Source",
    "StatedReason",
    "Tombstone",
    "Version",
    "read_record",
    "record_from_dict",
]

_UUID = "[0-9a-f]{8}-[0-9a-f]{4}-[57][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
_UUID_V7 = _UUID.replace("[57]", "7")
_CUSTOM_LABEL = re.compile("x-[a-z0-9][a-z0-9_-]*")


def _text(value: str) -> str:
    check_i_json(value)
    return value


def _timestamp(value: str) -> str:
    if value.startswith("0000") or not is_real_date(value):
        raise ValueError("it names a date that does not exist")
    return value


def _array(values: Any) -> tuple:
    # Not a set: its order changes between runs, and the record's hash with it.
    if not isinstance(values, list | tuple):
        raise ValueError("it is not a list or a tuple")
    return tuple(values)


# All up to the next comma, [ or { outside a string, which is the group, or up to
# the end. It matches at every place, also where a string has no end, so a search
# reads each byte once.
_UP_TO_AN_ITEM = re.compile(
    rb'(?:[^",\[{]++|"[^"\\]*+(?:\\.[^"\\]*+)*+"?)*+(?:([,\[{])|\Z)', re.S
)


def _has_over(most: int, data: bytes) -> bool:
    """Tell whether a JSON text has over `most` commas, [ and { outside strings."""
    if sum(map(data.count, (b",", b"[", b"{"))) <= most:
        return False
    found = (match for match in _UP_TO_AN_ITEM.finditer(data) if match.lastindex)
    return next(islice(found, most, None), None) is not None


def _check_items(data: bytes, limits: Limits) -> None:
    # The items of a text that is too long are not counted.
    check_length(data, limits)
    if _has_over(limits.model_items, data):
        raise LimitReached(f"it has over {limits.model_items} commas, [ and {{")


def check_limits(data: bytes, limits: Limits) -> None:
    """Raise LimitReached if `read_record` would, for a line without its line feed."""
    _check_items(data, limits)
    json_text(data, limits)


def _parse(data: bytes, limits: Limits) -> Any:
    """Return the JSON value of a text with no more items than a model takes."""
    _check_items(data, limits)
    return parse(data, limits)


def _parse_line(line: bytes, limits: Limits) -> Any:
    """Return the JSON value of one line, which can have its line feed."""
    line = line.removesuffix(b"\n")
    # First, because a reader cuts a line that is too long, maybe after a space.
    check_length(line, limits)
    if line != line.strip(b" \t\r\n"):
        raise ValueError("the line has white space before or after the object")
    if b"\n" in line:
        raise ValueError("it is more than one line")
    return _parse(line, limits)


def _distinct(values: tuple) -> tuple:
    if len(set(values)) != len(values):
        raise ValueError("it has the same item twice")
    return values


def _true(value: bool) -> bool:
    if not value:
        raise ValueError("it can only be true")
    return value


def _whole(value: Any) -> Any:
    # JSON has one kind of number, and the schemas take 1.0 for an integer.
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


# A type has one pattern. Pydantic keeps only the last one if there are two.
Uuid = Annotated[str, Field(pattern=f"^{_UUID}$")]
CellId = Annotated[str, Field(pattern=f"^{_UUID_V7}$")]
Timestamp = Annotated[
    str,
    Field(
        pattern=(
            r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])"
            r"T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](\.[0-9]{1,9})?"
            r"(Z|[+-]([01][0-9]|2[0-3]):[0-5][0-9])$"
        )
    ),
    AfterValidator(_timestamp),
]
Digest = Annotated[str, Field(pattern="^sha512:[0-9a-f]{128}$")]
Count = Annotated[int, BeforeValidator(_whole), Field(ge=0, le=MAX_INTEGER)]
Salt = Annotated[str, Field(pattern="^[0-9a-f]{64}$")]
Name = Annotated[str, Field(pattern="^[a-z][a-z0-9_]*$")]
Text = Annotated[str, Field(min_length=1), AfterValidator(_text)]
LabelName = Annotated[
    str,
    Field(pattern="^(confidentiality|retention|hold|withdrawn|x-[a-z0-9][a-z0-9_-]*)$"),
]
Uri = Annotated[
    str,
    Field(
        pattern=(
            r"^[a-zA-Z][a-zA-Z0-9+.-]*:"
            r"([a-zA-Z0-9._~:/?#\[\]@!$&'()*+,;=-]|%[0-9a-fA-F]{2})+$"
        )
    ),
]
# An array is a tuple here, so that a record cannot change. It can be given as a list.
_ARRAY = BeforeValidator(_array)
_FILLED = Field(min_length=1)
_READING = object()


@cache
def _defaults(model: type[BaseModel]) -> dict[str, Any]:
    """Return the default of each field that a model does not require: None if an
    object can lack the field, and else the one value that the field can have.

    The answer, and the model with it, is kept until the program ends.
    """
    fields = model.model_fields.items()
    return {name: field.default for name, field in fields if not field.is_required()}


@cache
def _written(model: type[BaseModel]) -> frozenset[str]:
    """Return the names of the fields that a model does not exclude from its JSON.

    The answer, and the model with it, is kept until the program ends.
    """
    fields = model.model_fields.items()
    return frozenset(name for name, field in fields if not field.exclude)


class _Object(BaseModel):
    """A JSON object of the spec. It cannot be changed.

    A field that the object does not have is None. Two objects are equal if their
    canonical JSON is. Every way to make one checks it, except the two for which
    Pydantic says that they do not: `model_construct` and the deprecated `copy`.

    Read JSON with `read_record` or `model_validate_json`. Where Pydantic parses
    the JSON itself, as a `TypeAdapter` and a model that has one of these as a
    field do, it takes the last of two members with the same name.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        # An object inside another can come from model_construct.
        revalidate_instances="always",
    )
    _is_one_line: ClassVar[bool] = True
    """Whether the JSON text is a line. That of an export's manifest is a file."""

    @classmethod
    def model_validate_json(
        cls,
        json_data: str | bytes | bytearray,
        *,
        strict: bool | None = None,
        extra: Literal["allow", "ignore", "forbid"] | None = None,
        context: Any = None,
        by_alias: bool | None = None,
        by_name: bool | None = None,
    ) -> Self:
        """Return the object that a JSON text holds, checked as `read_record` does.

        The options are those of Pydantic. They change nothing here: the check is
        always strict, and no field has an alias. A `context` raises a TypeError,
        because the validators would not get it.
        """
        if context is not None:
            raise TypeError("model_validate_json does not take a context here")
        data = json_data.encode() if isinstance(json_data, str) else bytes(json_data)
        return read_object(cls, data, Limits())

    @classmethod
    def parse_raw(cls, *args: Any, **options: Any) -> Self:
        """Refuse Pydantic's deprecated method, which does not check the JSON text."""
        raise TypeError("use model_validate_json, which checks the JSON text too")

    parse_file = parse_raw

    def model_copy(
        self, *, update: Mapping[str, Any] | None = None, deep: bool = False
    ) -> Self:
        """Return a copy with other values in some fields, and check it."""
        return type(self).model_validate({**dict(self), **(update or {})})

    def __eq__(self, other: object) -> bool:
        if type(other) is not type(self):
            return NotImplemented
        return canonical(self.to_dict()) == canonical(other.to_dict())

    def __hash__(self) -> int:
        return hash(canonical(self.to_dict()))

    @model_validator(mode="before")
    @classmethod
    def _check_read(cls, data: Any, info: ValidationInfo) -> Any:
        """Refuse what only code may leave out or give as None."""
        is_read = info.context is _READING or info.mode == "json"
        if is_read and isinstance(data, dict):
            for name, default in _defaults(cls).items():
                if name not in data:
                    if default is not None:
                        raise ValueError(f"{name} is missing")
                elif default is None and data[name] is None:
                    raise ValueError(f"{name} is null")
        return data

    @model_validator(mode="wrap")
    @classmethod
    def _check_unknown(cls, data: Any, handler: Any) -> Any:
        """Refuse an unknown field also if the caller gives Pydantic's `extra`."""
        made = handler(data)
        if isinstance(data, Mapping):
            known = cls.model_fields.keys()
            if cls.model_config.get("extra") == "allow":
                known = known | (made.__pydantic_extra__ or {}).keys()
            for name in data:
                if name not in known:
                    raise ValueError(f"{str(name)[:60]!r} is not one of its fields")
        return made

    @model_serializer(mode="wrap")
    def _leave_out_absent(self, handler) -> dict[str, Any]:
        # For Pydantic's own ways to write an object, which `to_dict` does not use.
        defaults = _defaults(type(self))
        return {
            name: value
            for name, value in handler(self).items()
            if value is not None or name not in defaults
        }

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON object, with only the fields that it has.

        A field that a subclass adds is in it as it is, unless it has `exclude`. The
        other ways to change what Pydantic writes, such as an alias or a
        `field_serializer`, do nothing here.
        """
        # Not with Pydantic: it turns a KeyboardInterrupt in a serializer into a
        # ValueError, and a good record then looks broken.
        return _to_json(self)


def _to_json(value: Any) -> Any:
    """Return an object, or a value in one, as JSON has it, in new lists and dicts."""
    if isinstance(value, _Object):
        defaults, written = _defaults(type(value)), _written(type(value))
        fields = {
            # Most values are a str, and a call for each takes time.
            name: item if type(item) is str else _to_json(item)
            # This also has what a cached_property of a subclass has returned.
            for name, item in vars(value).items()
            if name in written and (item is not None or name not in defaults)
        }
        extra = value.__pydantic_extra__
        return fields | _to_json(extra) if extra else fields
    if isinstance(value, dict):
        return {name: _to_json(item) for name, item in value.items()}
    if isinstance(value, tuple | list):
        return [_to_json(item) for item in value]
    return value


T = TypeVar("T", bound=_Object)


def read_object(
    model: type[T],
    data: bytes,
    limits: Limits,
    check: Callable[[Any], None] | None = None,
) -> T:
    """Return the object of one model that a JSON text holds.

    check gets the JSON value before the model does. Raises a ValueError if the
    text does not follow the spec, and LimitReached if it is over a limit.
    """
    value = (_parse_line if model._is_one_line else _parse)(data, limits)
    if check:
        check(value)
    return model.model_validate(value, context=_READING)


def short_message(error: ValueError) -> str:
    """Return the message of an error that a model raised, at a limited length.

    Of the errors of a Pydantic `ValidationError`, it gives the first one and the
    number of the others: one line can have very many.
    """
    more = ""
    if not isinstance(error, ValidationError):
        message = str(error)
    else:
        [first, *others] = error.errors(include_url=False, include_input=False)
        place = ".".join(map(str, first["loc"]))
        message = f"{place[:100]}: {first['msg']}" if place else first["msg"]
        more = f" (and {len(others)} more)" if others else ""
    return (message if len(message) <= 300 else f"{message[:300]}…") + more


class Retention(_Object):
    """The `retention` label (section 3.4)."""

    policy: Text
    delete_after: Timestamp | None = None


class Labels(_Object):
    """The labels of a record (section 3.4).

    The name of a custom label has a hyphen, so give such labels in a dict:
    `Labels.model_validate({"confidentiality": "internal", "x-project": "A-104"})`.
    """

    model_config = ConfigDict(extra="allow")
    # Pydantic checks the custom labels by this hint, and takes a dict only.
    __pydantic_extra__: dict[str, JsonValue]  # ty: ignore[incompatible-mutable-override]

    confidentiality: (
        Literal["public", "internal", "confidential", "restricted"] | None
    ) = None
    retention: Retention | None = None
    hold: (
        Annotated[tuple[Text, ...], _ARRAY, _FILLED, AfterValidator(_distinct)] | None
    ) = None
    # Literal[True] takes the number 1 too.
    withdrawn: Annotated[bool, AfterValidator(_true)] | None = None
    """True if the claim of the record is wrong. Only a `relabeled` Event gives a
    record this label, so no record is written with it."""

    # Pydantic's own ways to get a custom label give the value, not a copy. The value
    # can be a list or a dict, and changing it would change the record's hash.

    @property
    def custom(self) -> dict[str, JsonValue]:
        """A copy of the custom labels, whose names start with `x-`."""
        return deepcopy(self.__pydantic_extra__ or {})

    @property
    def model_extra(self) -> dict[str, JsonValue]:
        """The same as `custom`."""
        return self.custom

    def __iter__(self) -> Generator[tuple[str, Any], None, None]:
        """Give the name and the value of each label, for `dict(labels)`."""
        for name, value in super().__iter__():
            yield name, deepcopy(value)

    # A type checker that saw this method would accept a wrong name of a field.
    if not TYPE_CHECKING:

        def __getattr__(self, name: str) -> Any:
            # Python calls this for a name that is not a field, such as "x-project".
            return deepcopy(super().__getattr__(name))

    @model_validator(mode="after")
    def _check_custom(self) -> Self:
        for name, value in self.custom.items():
            if not _CUSTOM_LABEL.fullmatch(name):
                raise ValueError(f"{name[:60]!r} is not the name of a label")
            check_i_json(value)
        return self


class Evidence(_Object):
    """One thing that supports a claim: a record, a description, or both."""

    record_id: Uuid | None = None
    description: Text | None = None

    @model_validator(mode="after")
    def _check_filled(self) -> Self:
        if self.record_id is None and self.description is None:
            raise ValueError("it needs a record_id or a description")
        return self


class Record(_Object):
    """The fields that every record has (section 3).

    It is there for `isinstance` and for type hints, also those of a Pydantic
    model. Such a model is written with every field of the record, but its field
    takes records only: make them with `record_from_dict` when you read it again.
    A record is made with the class of its type.
    """

    id: Uuid
    type: str
    spec_version: Literal["0.2"] = "0.2"
    cell_id: CellId
    occurred_at: Timestamp
    recorded_at: Timestamp
    seq: Count
    """The record's position in the cell's record tree (section 3.5)."""
    salt: Salt
    labels: Labels

    @classmethod
    def __get_pydantic_core_schema__(cls, source: Any, handler: Any) -> Any:
        schema = handler(source)
        if cls.model_fields["type"].is_required():
            # Write a record by its own type, as Pydantic's SerializeAsAny does.
            # Pydantic writes a field by its type hint, which leaves out the rest.
            schema["serialization"] = core_schema.wrap_serializer_function_ser_schema(
                lambda record, write: write(record), schema=core_schema.any_schema()
            )
        return schema

    @model_validator(mode="wrap")
    @classmethod
    def _check_class(cls, data: Any, handler: Any) -> Any:
        if not cls.model_fields["type"].is_required():
            return handler(data)
        if isinstance(data, cls) and type(data) is not cls:
            return type(data).model_validate(data)
        raise ValueError("a record is made with the class of its type")

    @model_validator(mode="after")
    def _check_rules(self) -> Self:
        record = self.to_dict()
        if self.labels.hold and not can_be_held(record):
            raise ValueError("only a Version or a Document can have a hold label")
        if self.labels.withdrawn:
            raise ValueError("only a relabeled Event can give the label withdrawn")
        broken = [message for _, message in broken_rules(record)]
        for path, target in references(record):
            if target == self.id:
                broken.append(f"its {path} names the record itself")
        if broken:
            raise ValueError("; ".join(broken))
        return self

    def to_json(self) -> str:
        """Return the record as one line of a records file, with no line feed."""
        return json.dumps(self.to_dict(), ensure_ascii=False, separators=(",", ":"))

    def leaf_hash(self) -> str:
        """Return the hash that the record has in the record tree (section 3.5)."""
        return to_text(leaf_hash(self.to_dict()))


class Connector(_Object):
    """The connector that reads a Source."""

    name: Text
    version: Text


class Source(Record):
    """One account in one source system, read by one connector (section 4.1)."""

    type: Literal["source"] = "source"
    kind: Name
    account: Text
    connector: Connector


class Document(Record):
    """The logical thing that exists across versions (section 4.2)."""

    type: Literal["document"] = "document"
    source_id: Uuid
    native_id: Text


class Embedded(_Object):
    """The digest of bytes that the cell keeps (section 4.3).

    It does not say where they are. `content_path` of an `Export` or a `Series`
    gives the file that an export has them in.
    """

    kind: Literal["embedded"] = "embedded"
    digest: Digest


class Referenced(_Object):
    """A pointer to bytes in a system the customer controls (section 4.3)."""

    kind: Literal["referenced"] = "referenced"
    uri: Uri
    version_id: Text
    path: Text | None = None
    digest: Digest


class Fingerprint(_Object):
    """The digest of bytes that are not kept (section 4.3)."""

    kind: Literal["fingerprint"] = "fingerprint"
    digest: Digest


class AccessEntry(_Object):
    """One principal that can read a Version in its source (section 4.3)."""

    principal_kind: Literal["user", "group", "domain", "anyone"]
    principal: Text | None = None
    person_id: Uuid | None = None

    @model_validator(mode="after")
    def _check_principal(self) -> Self:
        if (self.principal is None) != (self.principal_kind == "anyone"):
            raise ValueError("it has a principal unless its kind is anyone")
        if self.person_id is not None and self.principal_kind != "user":
            raise ValueError("it has a person_id only if its kind is user")
        return self


class Version(Record):
    """One version of a Document (section 4.3).

    `content` is the pointer that the Version was written with. An `embedded`
    Event can give it another one: `pointer` of an `Export` or a `Series` gives the
    effective one. `access` is None if the source reported no access list.
    """

    type: Literal["version"] = "version"
    document_id: Uuid
    native_id: Text
    location: Text
    filename: Text | None = None
    content: Annotated[Embedded | Referenced | Fingerprint, Field(discriminator="kind")]
    access: Annotated[tuple[AccessEntry, ...], _ARRAY] | None = None


class RuleDecided(_Object):
    """The rule that decided an Edge."""

    kind: Literal["rule"] = "rule"
    rule: Text
    rule_version: Text | None = None


class PersonDecided(_Object):
    """The Person who decided an Edge."""

    kind: Literal["person"] = "person"
    person_id: Uuid


class Edge(Record):
    """A relation between two Versions (section 4.4)."""

    type: Literal["edge"] = "edge"
    relation: Literal["derived_from", "duplicate_of", "near_duplicate_of"]
    subject_id: Uuid
    object_id: Uuid
    similarity: Annotated[float, Field(ge=0, le=1)] | None = None
    evidence: Annotated[tuple[Evidence, ...], _ARRAY, _FILLED]
    decided_by: Annotated[RuleDecided | PersonDecided, Field(discriminator="kind")]

    @model_validator(mode="after")
    def _check_similarity(self) -> Self:
        if (self.similarity is None) != (self.relation != "near_duplicate_of"):
            raise ValueError("it has a similarity only if it is near_duplicate_of")
        return self


class LabelChanges(_Object):
    """The label changes of a `relabeled` Event (section 4.5)."""

    set: Labels | None = None
    unset: (
        Annotated[tuple[LabelName, ...], _ARRAY, _FILLED, AfterValidator(_distinct)]
        | None
    ) = None

    @model_validator(mode="after")
    def _check_filled(self) -> Self:
        if self.set is None and self.unset is None:
            raise ValueError("it needs set or unset")
        if self.set is not None and not self.set.to_dict():
            raise ValueError("set needs a label")
        return self


class Event(Record):
    """Something a person did, a change to a record's labels, or the copying of a
    Version's bytes after its record was written (section 4.5)."""

    type: Literal["event"] = "event"
    action: Literal[
        "created",
        "modified",
        "sent_external",
        "shared_link",
        "received",
        "approved",
        "relabeled",
        "embedded",
    ]
    actor_id: Uuid
    target_id: Uuid
    recipients: (
        Annotated[tuple[Uuid, ...], _ARRAY, AfterValidator(_distinct)] | None
    ) = None
    source_id: Uuid | None = None
    changes: LabelChanges | None = None
    content: Embedded | None = None
    """The pointer that an `embedded` Event gives its target."""

    @model_validator(mode="after")
    def _check_action(self) -> Self:
        if (self.changes is None) != (self.action != "relabeled"):
            raise ValueError("it has changes only if it is relabeled")
        if (self.content is None) != (self.action != "embedded"):
            raise ValueError("it has content only if it is embedded")
        if self.content and self.source_id is not None:
            raise ValueError("an embedded Event has no source_id")
        return self


class Identifier(_Object):
    """How one source system identifies a Person."""

    scheme: Name
    value: Text


class Person(Record):
    """Someone who acts on, receives or can read documents (section 4.6)."""

    type: Literal["person"] = "person"
    display_name: Text
    identifiers: Annotated[tuple[Identifier, ...], _ARRAY, _FILLED]
    source_id: Uuid | None = None


class StatedReason(_Object):
    """A reason that a Person gave (section 4.7)."""

    kind: Literal["stated"] = "stated"
    text: Text
    stated_by: Uuid


class InferredReason(_Object):
    """A reason that software worked out (section 4.7)."""

    kind: Literal["inferred"] = "inferred"
    text: Text
    evidence: Annotated[tuple[Evidence, ...], _ARRAY, _FILLED]
    confidence: Literal["low", "medium", "high"]


class Decision(Record):
    """What was decided about a record, and why (section 4.7)."""

    type: Literal["decision"] = "decision"
    subject_id: Uuid
    statement: Text
    reason: Annotated[StatedReason | InferredReason, Field(discriminator="kind")]


class Policy(_Object):
    """Why content was destroyed (section 4.8)."""

    kind: Literal["retention", "deletion_request"]
    reference: Text | None = None

    @model_validator(mode="after")
    def _check_reference(self) -> Self:
        if self.kind == "retention" and self.reference is None:
            raise ValueError("a retention policy needs a reference")
        return self


class Tombstone(Record):
    """The deliberate destruction of a Version's content (section 4.8)."""

    type: Literal["tombstone"] = "tombstone"
    target_id: Uuid
    method: Literal["key_deleted", "content_purged"]
    actor_id: Uuid
    policy: Policy


MODELS: dict[Any, type[Record]] = {
    "source": Source,
    "document": Document,
    "version": Version,
    "edge": Edge,
    "event": Event,
    "person": Person,
    "decision": Decision,
    "tombstone": Tombstone,
}


def record_from_dict(value: dict[str, Any]) -> Record:
    """Return the record that a JSON object holds, as an instance of its own type.

    Raises a ValueError if the object does not follow the spec.
    """
    name = value.get("type") if isinstance(value, dict) else None
    if not isinstance(name, str) or name not in MODELS:
        raise ValueError("it is not a JSON object with the type of a record")
    return MODELS[name].model_validate(value, context=_READING)


def read_record(line: bytes, limits: Limits | None = None) -> Record:
    """Return the record that a line of a records file holds.

    The line can have its line feed. Raises a ValueError if the line does not
    follow the spec, and LimitReached if it is over a limit.
    """
    if not isinstance(line, bytes):
        raise TypeError(f"a line is bytes, not {type(line).__name__}")
    return record_from_dict(_parse_line(line, Limits() if limits is None else limits))
