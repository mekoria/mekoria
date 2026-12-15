import argparse
from collections.abc import Sequence

from mekoria import __version__


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mekoria",
        description="Tools for the Mekoria open format.",
    )
    parser.add_argument("--version", action="version", version=f"mekoria {__version__}")
    parser.parse_args(argv)
    parser.print_help()
    return 0
