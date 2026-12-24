"""Checks a value against the schemas of the spec.

This reads the part of JSON Schema 2020-12 that the schemas in mekoria/schema
use. It refuses a keyword it does not know, so a schema cannot ask for more than
is checked.
"""

import re
from functools import cache

from mekoria.schema import load
from mekoria.values import canonical, is_real_date

_ANNOTATIONS = {"$schema", "$id", "$defs", "title", "description"}
_TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
    "null": type(None),
}
_DATE = re.compile("[0-9]{4}-[0-9]{2}-[0-9]{2}T")


@cache
def _compiled(pattern: str) -> re.Pattern:
    return re.compile(pattern)


def _is_type(value, name: str) -> bool:
    if name in ("number", "integer"):
        if isinstance(value, bool) or not isinstance(value, int | float):
            return False
        return name == "number" or float(value).is_integer()
    return isinstance(value, _TYPES[name])


def _is_same(value, other) -> bool:
    """Tell whether two JSON values are the same: 1 and 1.0 are, 1 and true are not."""
    if isinstance(other, str):
        return value == other
    return canonical(value) == canonical(other)


def _show(value) -> str:
    text = canonical(value)
    return text if len(text) <= 60 else f"{text[:57]}..."


class _Check:
    """The errors of one value, and which of its members a schema described."""

    def __init__(self) -> None:
        self.errors: list[str] = []
        self.members: set[str] = set()
        self.own_members: set[str] = set()
        """Those that the schema itself described, and not one inside it."""

    def add(self, other: "_Check") -> None:
        self.errors += other.errors
        self.members |= other.members


def _apply(schema: dict | bool, value, path: str, file: str) -> _Check:
    result = _Check()
    if isinstance(schema, bool):
        if not schema:
            result.errors.append(f"{path}: not allowed")
        return result

    def fail(message: str) -> None:
        result.errors.append(f"{path}: {message}")

    def at(name: str) -> str:
        return f"{path}.{name}" if path else name

    for keyword, rule in schema.items():
        match keyword:
            case "$ref":
                target, _, pointer = rule.partition("#/$defs/")
                target = target or file
                part = load(target)
                part = part["$defs"][pointer] if pointer else part
                result.add(_apply(part, value, path, target))
            case "type":
                if not _is_type(value, rule):
                    fail(f"{_show(value)} is not of type {rule}")
            case "const":
                if not _is_same(value, rule):
                    fail(f"{_show(value)} is not {_show(rule)}")
            case "enum":
                if not any(_is_same(value, one) for one in rule):
                    fail(f"{_show(value)} is not one of {', '.join(rule)}")
            case "format":
                if rule != "date-time":
                    raise NotImplementedError(f"the format {rule}")
                # The pattern beside it checks everything but the calendar.
                if isinstance(value, str) and _DATE.match(value):
                    if not is_real_date(value):
                        fail(f"{_show(value)} names a date that does not exist")
            case "pattern":
                if isinstance(value, str) and not _compiled(rule).search(value):
                    fail(f"{_show(value)} does not have the right form")
            case "minLength":
                if isinstance(value, str) and len(value) < rule:
                    fail("the text is empty")
            case "maxLength":
                if isinstance(value, str) and len(value) > rule:
                    fail(f"the text is longer than {rule} characters")
            case "minimum":
                if _is_type(value, "number") and value < rule:
                    fail(f"{_show(value)} is less than {rule}")
            case "maximum":
                if _is_type(value, "number") and value > rule:
                    fail(f"{_show(value)} is more than {rule}")
            case "minItems":
                if isinstance(value, list) and len(value) < rule:
                    fail("the array is empty")
            case "minProperties":
                if isinstance(value, dict) and len(value) < rule:
                    fail("the object is empty")
            case "uniqueItems":
                if isinstance(value, list):
                    if len(set(map(canonical, value))) != len(value):
                        fail("the array has the same item twice")
            case "items":
                if isinstance(value, list):
                    for index, item in enumerate(value):
                        found = _apply(rule, item, f"{path}[{index}]", file)
                        result.errors += found.errors
            case "required":
                if isinstance(value, dict):
                    for name in rule:
                        if name not in value:
                            result.errors.append(f"{at(name)}: missing")
            case "properties":
                if isinstance(value, dict):
                    for name in rule.keys() & value.keys():
                        found = _apply(rule[name], value[name], at(name), file)
                        result.errors += found.errors
                        result.own_members.add(name)
            case "patternProperties":
                if isinstance(value, dict):
                    for pattern, part in rule.items():
                        for name in value:
                            if _compiled(pattern).search(name):
                                found = _apply(part, value[name], at(name), file)
                                result.errors += found.errors
                                result.own_members.add(name)
            case "propertyNames":
                if isinstance(value, dict):
                    for name in value:
                        result.errors += _apply(rule, name, at(name), file).errors
            case "allOf":
                for part in rule:
                    result.add(_apply(part, value, path, file))
            case "anyOf" | "oneOf":
                _choose(keyword, rule, value, path, file, result)
            case "not":
                if not _apply(rule, value, path, file).errors:
                    names = rule.get("required")
                    if names and not rule.keys() - {"required"}:
                        result.errors += [f"{at(name)}: not allowed" for name in names]
                    else:
                        fail(f"{_show(value)} has a form that is not allowed")
            case "if":
                condition = _apply(rule, value, path, file)
                if not condition.errors:
                    result.members |= condition.members
                branch = schema.get("else" if condition.errors else "then", True)
                result.add(_apply(branch, value, path, file))
            case "then" | "else" | "additionalProperties" | "unevaluatedProperties":
                pass  # Handled with if, and after the other keywords.
            case _:
                if keyword not in _ANNOTATIONS:
                    raise NotImplementedError(f"the keyword {keyword}")

    result.members |= result.own_members
    for keyword, known in (
        ("additionalProperties", result.own_members),
        ("unevaluatedProperties", result.members),
    ):
        if keyword in schema and isinstance(value, dict):
            if schema[keyword] is not False:
                raise NotImplementedError(f"{keyword} with a schema")
            for name in value.keys() - known:
                result.errors.append(f"{at(name)}: not a field of this object")
    return result


def _choose(keyword, parts, value, path, file, result: _Check) -> None:
    tried = [_apply(part, value, path, file) for part in parts]
    good = [found for found in tried if not found.errors]
    for found in good:
        result.members |= found.members
    if len(good) == 1 or (good and keyword == "anyOf"):
        return
    if good:
        result.errors.append(f"{path}: it has {len(good)} of the forms, not one")
        return
    # Show the errors of the form that the value comes closest to: the one that
    # its "kind" names, or else the one with the fewest errors.
    closest = min(
        tried,
        key=lambda found: (
            any(error.startswith(f"{path}.kind:") for error in found.errors),
            len(found.errors),
        ),
    )
    result.errors += closest.errors


def errors(file: str, value, *, shape_only: bool = False) -> list[str]:
    """Return what a schema finds wrong with a value, each with its path.

    shape_only leaves out the schema's top-level allOf. For the manifest, these
    are the rules that compare its members.
    """
    schema = load(file)
    if shape_only:
        schema = {name: rule for name, rule in schema.items() if name != "allOf"}
    found = _apply(schema, value, "", file).errors
    return sorted(dict.fromkeys(error.removeprefix(": ") for error in found))
