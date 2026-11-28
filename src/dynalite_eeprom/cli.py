"""``dynalite-eeprom``: describe dumps, export them as YAML, compile YAML back.

- ``dynalite-eeprom [show] FILE… [--json]`` describes dumps.
- ``dynalite-eeprom export FILE [-o OUT]`` writes a device's configuration
  as YAML.
- ``dynalite-eeprom compile CONFIG --base FILE -o OUT`` applies an edited
  configuration to the dump it came from and writes the new image, listing
  the bytes that changed.

It reads and writes files only, and never touches the bus.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

from .config import ConfigError, compile_config, export, load
from .devices import decode
from .encode import changes
from .image import DecodeError, Image
from .report import render, to_data

if TYPE_CHECKING:
    from collections.abc import Sequence

EXIT_OK = 0
EXIT_ERROR = 1
COMMANDS = frozenset({"show", "export", "compile"})


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dynalite-eeprom",
        description="Decode memory dumps of Signify Dynalite DyNet devices "
        "(raw files from `dynet dump -o`), and turn them into YAML and back. "
        "Reads and writes files only; never touches the bus.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    show = commands.add_parser("show", help="describe dumps (the default)")
    show.add_argument("files", nargs="+", metavar="FILE")
    show.add_argument("--json", action="store_true", help="print JSON instead")
    exporter = commands.add_parser("export", help="write a dump's config as YAML")
    exporter.add_argument("file", metavar="FILE")
    exporter.add_argument("-o", "--output", metavar="OUT", help="default: stdout")
    compiler = commands.add_parser(
        "compile", help="apply a YAML config to its dump, writing a new image"
    )
    compiler.add_argument("config", metavar="CONFIG")
    compiler.add_argument(
        "--base", required=True, metavar="FILE", help="the dump it was exported from"
    )
    compiler.add_argument("-o", "--output", required=True, metavar="OUT")
    compiler.add_argument(
        "--keep-stamp",
        action="store_true",
        help="don't set the programming stamp to now when something changes",
    )
    return parser


def _show(files: Sequence[str], *, as_json: bool, out: TextIO, err: TextIO) -> int:
    status = EXIT_OK
    results: list[object] = []
    for path in files:
        try:
            memory = decode(Image.from_file(path))
        except (OSError, DecodeError) as error:
            print(f"dynalite-eeprom: {path}: {error}", file=err)
            status = EXIT_ERROR
            continue
        if as_json:
            results.append({"file": path, "memory": to_data(memory)})
        else:
            if len(files) > 1:
                print(f"== {path}", file=out)
            print(render(memory), file=out)
    if as_json:
        print(json.dumps(results, indent=2), file=out)
    return status


def _export(path: str, output: str | None, out: TextIO) -> None:
    text = export(decode(Image.from_file(path)))
    if output is None:
        out.write(text)
    else:
        Path(output).write_text(text, encoding="utf-8")


def _compile(args: argparse.Namespace, out: TextIO) -> None:
    base = Image.from_file(args.base)
    data = load(Path(args.config).read_text(encoding="utf-8"))
    stamp = None if args.keep_stamp else datetime.now(UTC).replace(microsecond=0)
    result = compile_config(data, base, stamp=stamp)
    runs = changes(base, result)
    Path(args.output).write_bytes(result.data)
    if not runs:
        print("no changes", file=out)
    for run in runs:
        print(f"0x{run.address:04x}: {run.data.hex(' ')}", file=out)


def run(argv: Sequence[str], out: TextIO, err: TextIO) -> int:
    """Run the command line with `argv`, writing to `out` and `err`."""
    argv = list(argv)
    if argv and argv[0] not in COMMANDS and argv[0] not in {"-h", "--help"}:
        argv.insert(0, "show")
    args = _parser().parse_args(argv)
    if args.command == "show":
        return _show(args.files, as_json=args.json, out=out, err=err)
    try:
        if args.command == "export":
            _export(args.file, args.output, out)
        else:
            _compile(args, out)
    except (OSError, DecodeError, ConfigError) as error:
        print(f"dynalite-eeprom: {error}", file=err)
        return EXIT_ERROR
    return EXIT_OK


def main() -> None:
    """Entry point for the ``dynalite-eeprom`` command."""
    sys.exit(run(sys.argv[1:], sys.stdout, sys.stderr))
