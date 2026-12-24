"""The errors that the package defines have one base class."""

import importlib
import inspect
import os
import pkgutil
import subprocess
import sys

import pytest
from golden_bag import GOLDEN_BAG

import mekoria
from mekoria import errors, export, validate
from mekoria.errors import MekoriaError
from mekoria.models import Version

INTERNAL = {
    "mekoria.validate.bag._Malformed",
    "mekoria.validate.ocfl.NotAnInventory",
    "mekoria.sdk.mail.headers.Unreadable",
}
"""Errors that the validator or the mail connector raises and catches itself."""


def defined() -> dict[str, type[BaseException]]:
    """Return every exception class that a module of the package defines."""
    found = {}
    modules = pkgutil.walk_packages(mekoria.__path__, "mekoria.")
    for module in ["mekoria", *(module.name for module in modules)]:
        # A class can be inside another class.
        waiting = [(module, vars(importlib.import_module(module)))]
        while waiting:
            place, names = waiting.pop()
            for name, value in list(names.items()):
                if inspect.isclass(value) and value.__module__ == module:
                    if issubclass(value, BaseException):
                        found[f"{place}.{name}"] = value
                    if value.__qualname__ == f"{place}.{name}"[len(module) + 1 :]:
                        waiting.append((f"{place}.{name}", vars(value)))
    return found


def test_every_error_of_the_package_is_in_one_module_with_one_base():
    found = defined()
    assert INTERNAL < set(found)
    public = {name: value for name, value in found.items() if name not in INTERNAL}
    assert set(public) == {
        "mekoria.errors.MekoriaError",
        "mekoria.errors.NotIJson",
        "mekoria.errors.LimitReached",
        "mekoria.errors.UnsupportedVersion",
        "mekoria.errors.ExportError",
        "mekoria.errors.ContentUnavailable",
    }
    for value in public.values():
        assert issubclass(value, MekoriaError)
    assert not issubclass(MekoriaError, ValueError)


def test_the_errors_are_also_what_they_were_before():
    is_value_error = {"NotIJson": True, "ExportError": True}
    for name in ("NotIJson", "LimitReached", "UnsupportedVersion", "ExportError"):
        error = getattr(errors, name)
        assert issubclass(error, ValueError) == is_value_error.get(name, False)
        for other in ("LimitReached", "UnsupportedVersion", "ExportError"):
            assert issubclass(error, getattr(errors, other)) == (name == other)
    assert not issubclass(errors.ContentUnavailable, ValueError)
    assert errors.MekoriaError.__mro__[1] is Exception


def test_the_other_modules_give_the_same_classes():
    for name in ("ContentUnavailable", "ExportError", "LimitReached"):
        assert getattr(export, name) is getattr(errors, name)
    assert export.UnsupportedVersion is errors.UnsupportedVersion
    assert validate.UnsupportedVersion is errors.UnsupportedVersion


def test_one_except_clause_catches_what_a_reader_raises(tmp_path):
    with pytest.raises(MekoriaError, match="over 1 bytes") as limit:
        export.Export(GOLDEN_BAG, export.Limits(json_bytes=1))
    assert type(limit.value) is errors.LimitReached
    golden = export.Export(GOLDEN_BAG)
    states = {golden.content_state(v): v for v in golden.records(Version)}
    version = states[export.ContentState.DESTROYED]
    with pytest.raises(MekoriaError, match="is intentionally destroyed") as gone:
        golden.read_content(version)
    assert type(gone.value) is errors.ContentUnavailable
    assert (gone.value.version, gone.value.state) == (
        version,
        export.ContentState.DESTROYED,
    )


def test_the_errors_module_imports_nothing_else():
    names = "m for m in sys.modules if 'mekoria' in m or 'pydantic' in m"
    code = f"import sys, mekoria.errors; print(sorted({names}))"
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
        env=environment,
    )
    assert done.stdout.strip() == "['mekoria', 'mekoria.errors']"
