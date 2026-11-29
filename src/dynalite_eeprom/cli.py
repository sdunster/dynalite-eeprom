"""``dynalite-eeprom``: describe dumps, export them as YAML, compile YAML back.

- ``dynalite-eeprom [show] FILE… [--json]`` describes dumps.
- ``dynalite-eeprom export FILE [-o OUT] [--areas AREAS]`` writes a device's
  configuration as YAML; with the site's area names, program comments name
  the areas and presets they act on.
- ``dynalite-eeprom areas FILE… [--logical XML] [-o OUT]`` gathers the site's
  area names, from the dumps' ``A<area>`` text and System Builder's logical
  export, into one file, and reports areas that are named differently.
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
from .site import SiteError, dump_areas, from_devices, from_logical_export, gather
from .site import load_areas as load_area_names

if TYPE_CHECKING:
    from collections.abc import Sequence

EXIT_OK = 0
EXIT_ERROR = 1
COMMANDS = frozenset({"show", "export", "compile", "areas"})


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
    exporter.add_argument(
        "--areas", metavar="AREAS", help="the site's area names (from `areas`)"
    )
    areas = commands.add_parser(
        "areas", help="gather the site's area names from dumps and System Builder"
    )
    areas.add_argument("files", nargs="*", metavar="FILE")
    areas.add_argument(
        "--logical", metavar="XML", help="System Builder's logical export"
    )
    areas.add_argument("-o", "--output", metavar="OUT", help="default: stdout")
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


def _export(path: str, output: str | None, areas: str | None, out: TextIO) -> None:
    names = None
    if areas is not None:
        names = load_area_names(Path(areas).read_text(encoding="utf-8"))
    text = export(decode(Image.from_file(path)), names)
    if output is None:
        out.write(text)
    else:
        Path(output).write_text(text, encoding="utf-8")


def _areas(args: argparse.Namespace, out: TextIO, err: TextIO) -> None:
    logical = {} if args.logical is None else from_logical_export(Path(args.logical))
    devices = from_devices(
        (Path(path).stem, decode(Image.from_file(path))) for path in args.files
    )
    names, conflicts = gather(logical, devices)
    for conflict in conflicts:
        named = ", ".join(f"{k} {v!r}" for k, v in conflict.names.items())
        print(f"dynalite-eeprom: area {conflict.area} is named {named}", file=err)
    text = dump_areas(names)
    if args.output is None:
        out.write(text)
    else:
        Path(args.output).write_text(text, encoding="utf-8")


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
            _export(args.file, args.output, args.areas, out)
        elif args.command == "areas":
            _areas(args, out, err)
        else:
            _compile(args, out)
    except (OSError, DecodeError, ConfigError, SiteError) as error:
        print(f"dynalite-eeprom: {error}", file=err)
        return EXIT_ERROR
    return EXIT_OK


def main() -> None:
    """Entry point for the ``dynalite-eeprom`` command."""
    sys.exit(run(sys.argv[1:], sys.stdout, sys.stderr))
