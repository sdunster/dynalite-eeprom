"""``dynalite-eeprom FILE…``: describe dumps written by ``dynet dump -o``."""

from __future__ import annotations

import argparse
import json
import sys
from typing import TYPE_CHECKING, TextIO

from .devices import decode
from .image import DecodeError, Image
from .report import render, to_data

if TYPE_CHECKING:
    from collections.abc import Sequence

EXIT_OK = 0
EXIT_ERROR = 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dynalite-eeprom",
        description="Decode memory dumps of Signify Dynalite DyNet devices "
        "(raw files from `dynet dump -o`). Reads files only; never touches "
        "the bus.",
    )
    parser.add_argument("files", nargs="+", metavar="FILE")
    parser.add_argument("--json", action="store_true", help="print JSON instead")
    return parser


def run(argv: Sequence[str], out: TextIO, err: TextIO) -> int:
    """Run the command line with `argv`, writing to `out` and `err`."""
    args = _parser().parse_args(argv)
    status = EXIT_OK
    results: list[object] = []
    for path in args.files:
        try:
            memory = decode(Image.from_file(path))
        except (OSError, DecodeError) as error:
            print(f"dynalite-eeprom: {path}: {error}", file=err)
            status = EXIT_ERROR
            continue
        if args.json:
            results.append({"file": path, "memory": to_data(memory)})
        else:
            if len(args.files) > 1:
                print(f"== {path}", file=out)
            print(render(memory), file=out)
    if args.json:
        print(json.dumps(results, indent=2), file=out)
    return status


def main() -> None:
    """Entry point for the ``dynalite-eeprom`` command."""
    sys.exit(run(sys.argv[1:], sys.stdout, sys.stderr))
