from importlib.metadata import version
from pathlib import Path

import pytest

from mekoria.cli import main


def test_version_flag_prints_installed_version(capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(["--version"])

    assert exit_info.value.code == 0
    assert capsys.readouterr().out == f"mekoria {version('mekoria')}\n"


def test_no_arguments_prints_help(capsys):
    assert main([]) == 0
    assert "usage: mekoria" in capsys.readouterr().out


def test_package_license_is_a_copy_of_the_repository_license():
    python_dir = Path(__file__).resolve().parents[1]
    packaged = (python_dir / "LICENSE").read_bytes()

    assert packaged == (python_dir.parent / "LICENSE").read_bytes()
