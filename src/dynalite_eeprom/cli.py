"""``dynalite-eeprom``: describe dumps, export them as YAML, compile YAML back.

- ``dynalite-eeprom [show] FILE… [--json]`` describes dumps.
- ``dynalite-eeprom export FILE [-o OUT] [--areas AREAS]`` writes a device's
  configuration as YAML; with the site's area names, program comments name
  the areas and presets they act on. ``export FILE… -d DIR`` writes one file
  per dump into DIR, each named like its dump.
- ``dynalite-eeprom areas FILE… [--logical XML] [-o OUT]`` gathers the site's
  area names, from the dumps' ``A<area>`` text and System Builder's logical
  export, into one file, and reports areas that are named differently.
- ``dynalite-eeprom compile CONFIG --base FILE -o OUT`` applies an edited
  configuration to the dump it came from and writes the new image, listing
  the bytes that changed. ``compile CONFIG… --base DIR -d OUT_DIR`` does it
  for several devices, matching each file to the dump of its device, and
  writes images only for the devices that change.
- ``dynalite-eeprom check PATH…`` compares configuration files with dumps
  (both given as files or folders, matched by device) and lists what
  differs: drift between a site's files and its devices.

It reads and writes files only, and never touches the bus.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

import yaml

from .config import (
    STAMP_KEY,
    ConfigError,
    Difference,
    compare,
    compile_config,
    export,
    load,
)
from .container import read_header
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
EXIT_DIFFERENT = 2
"""From ``check``: a file and its device differ, or one has no partner."""
COMMANDS = frozenset({"show", "export", "compile", "areas", "check"})
CONFIG_SUFFIXES = frozenset({".yaml", ".yml"})
BLANK_CODE = 0xFF
"""The device code of erased memory: a dump that doesn't start at 0."""

type DeviceKey = tuple[int, int]
"""A device's (device code, box)."""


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
    exporter = commands.add_parser("export", help="write dumps' config as YAML")
    exporter.add_argument("files", nargs="+", metavar="FILE")
    where = exporter.add_mutually_exclusive_group()
    where.add_argument("-o", "--output", metavar="OUT", help="default: stdout")
    where.add_argument(
        "-d", "--directory", metavar="DIR", help="write DIR/<dump name>.yaml for each"
    )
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
    compiler.add_argument("configs", nargs="+", metavar="CONFIG")
    compiler.add_argument(
        "--base",
        required=True,
        metavar="FILE",
        help="the dump it was exported from (a folder of dumps: each config's device)",
    )
    out_to = compiler.add_mutually_exclusive_group(required=True)
    out_to.add_argument("-o", "--output", metavar="OUT")
    out_to.add_argument(
        "-d",
        "--directory",
        metavar="DIR",
        help="write DIR/<config name>.bin for each device that changes",
    )
    compiler.add_argument(
        "--keep-stamp",
        action="store_true",
        help="don't set the programming stamp to now when something changes",
    )
    checker = commands.add_parser(
        "check", help="list what differs between config files and dumps"
    )
    checker.add_argument(
        "paths",
        nargs="+",
        metavar="PATH",
        help="config files (.yaml), dumps (.bin), or folders of them",
    )
    return parser


class UsageError(ValueError):
    """Arguments that don't fit together."""


def _files(paths: Sequence[str], suffixes: frozenset[str]) -> list[tuple[Path, bool]]:
    """Return the files among `paths`, and those in folders among them.

    Each with whether it was found in a folder (rather than named).
    """
    found = []
    for name in paths:
        path = Path(name)
        if path.is_dir():
            found += [(p, True) for p in sorted(path.iterdir()) if p.suffix in suffixes]
        elif path.suffix in suffixes:
            found.append((path, False))
    return found


def _dumps(paths: Sequence[str] | Sequence[Path]) -> dict[DeviceKey, Path]:
    """Return the dumps among `paths` (files or folders), by device."""
    found: dict[DeviceKey, Path] = {}
    for path, in_folder in _files([str(p) for p in paths], frozenset({".bin"})):
        header = read_header(Image.from_file(path))
        key = (header.device_code, header.box)
        if in_folder and header.device_code == BLANK_CODE:
            continue  # not a whole device: a dump of upper memory, say
        if key in found:
            msg = f"{found[key]} and {path} are both dumps of {_device(key)}"
            raise UsageError(msg)
        found[key] = path
    return found


def _config_key(data: dict[str, object], path: Path) -> DeviceKey:
    device = data.get("device")
    if isinstance(device, dict):
        code, box = device.get("code"), device.get("box")
        if type(code) is int and type(box) is int:
            return code, box
    msg = f"{path}: device.code and device.box are missing"
    raise ConfigError(msg)


def _configs(paths: Sequence[str]) -> dict[DeviceKey, tuple[Path, dict[str, object]]]:
    """Return the config files among `paths` (files or folders), by device."""
    found: dict[DeviceKey, tuple[Path, dict[str, object]]] = {}
    for path, in_folder in _files(paths, CONFIG_SUFFIXES):
        text = path.read_text(encoding="utf-8")
        if in_folder and not _is_config(text):
            continue  # another YAML file, such as the site's area names
        try:
            data = load(text)
        except ConfigError as error:
            msg = f"{path}: {error}"
            raise ConfigError(msg) from error
        key = _config_key(data, path)
        if key in found:
            msg = f"{found[key][0]} and {path} are both for {_device(key)}"
            raise UsageError(msg)
        found[key] = path, data
    return found


def _is_config(text: str) -> bool:
    """Return whether `text` looks like a device configuration document."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return True  # so that the error is reported
    return isinstance(data, dict) and "format" in data


def _device(key: DeviceKey) -> str:
    return f"0x{key[0]:02x} box {key[1]}"


def _value(value: object) -> str | None:
    """Return `value` for a one-line report, or None if it's too big."""
    if isinstance(value, dict | list):
        return None
    shown = repr(value) if isinstance(value, str) else str(value)
    return shown if len(shown) <= 60 else None


def _describe(difference: Difference) -> str:
    if difference.note == "missing":
        return f"{difference.path}: only on the device"
    if difference.note == "unknown":
        return f"{difference.path}: only in the file"
    document, device = _value(difference.document), _value(difference.device)
    if document is None or device is None:
        return difference.path
    return f"{difference.path}: {document} in the file, {device} on the device"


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


def _export(args: argparse.Namespace, out: TextIO) -> None:
    names = None
    if args.areas is not None:
        names = load_area_names(Path(args.areas).read_text(encoding="utf-8"))
    if args.directory is None and len(args.files) > 1:
        msg = "give a folder (-d DIR) to export more than one dump"
        raise UsageError(msg)
    for name in args.files:
        path = Path(name)
        text = export(decode(Image.from_file(path)), names)
        if args.directory is not None:
            folder = Path(args.directory)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / path.with_suffix(".yaml").name).write_text(text, encoding="utf-8")
        elif args.output is not None:
            Path(args.output).write_text(text, encoding="utf-8")
        else:
            out.write(text)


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


def _compile_one(
    config: Path, data: dict[str, object], base: Path, stamp: datetime | None
) -> tuple[Image, list[str]]:
    """Compile `config` against `base`: the image and the lines to print."""
    image = Image.from_file(base)
    try:
        result = compile_config(data, image, stamp=stamp)
    except ConfigError as error:
        msg = f"{config}: {error}"
        raise ConfigError(msg) from error
    runs = changes(image, result)
    lines = [f"0x{run.address:04x}: {run.data.hex(' ')}" for run in runs]
    return result, lines or ["no changes"]


def _compile(args: argparse.Namespace, out: TextIO) -> None:
    stamp = None if args.keep_stamp else datetime.now(UTC).replace(microsecond=0)
    base = Path(args.base)
    if not base.is_dir():
        if len(args.configs) > 1:
            msg = "give a folder of dumps (--base DIR) to compile more than one file"
            raise UsageError(msg)
        config = Path(args.configs[0])
        data = load(config.read_text(encoding="utf-8"))
        result, lines = _compile_one(config, data, base, stamp)
        output = Path(args.output or Path(args.directory) / f"{config.stem}.bin")
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(result.data)
        print("\n".join(lines), file=out)
        return
    if args.directory is None:
        msg = "give a folder (-d DIR) for the images when --base is a folder"
        raise UsageError(msg)
    dumps = _dumps([base])
    folder = Path(args.directory)
    configs = _configs(args.configs)
    changed = 0
    for key, (config, data) in sorted(configs.items()):
        if key not in dumps:
            msg = f"{config}: no dump of {_device(key)} in {base}"
            raise UsageError(msg)
        image = Image.from_file(dumps[key])
        result, lines = _compile_one(config, data, dumps[key], stamp)
        if result.data == image.data:
            continue
        changed += 1
        folder.mkdir(parents=True, exist_ok=True)
        output = folder / f"{config.stem}.bin"
        output.write_bytes(result.data)
        print(f"{config.name} ({_device(key)}): wrote {output}", file=out)
        for difference in compare(data, decode(image)):
            if difference.path != STAMP_KEY:
                print(f"  {_describe(difference)}", file=out)
        for line in lines:
            print(f"  {line}", file=out)
    print(f"{changed} of {len(configs)} devices change", file=out)


def _check(paths: Sequence[str], out: TextIO) -> int:
    configs, dumps = _configs(paths), _dumps(paths)
    if not configs and not dumps:
        msg = "no config files (.yaml) or dumps (.bin) found"
        raise UsageError(msg)
    status, same = EXIT_OK, 0
    for key in sorted(configs.keys() | dumps.keys()):
        if key not in dumps:
            print(f"{_device(key)}: no dump ({configs[key][0]})", file=out)
            status = EXIT_DIFFERENT
            continue
        if key not in configs:
            print(f"{_device(key)}: no config file ({dumps[key]})", file=out)
            status = EXIT_DIFFERENT
            continue
        config, data = configs[key]
        memory = decode(Image.from_file(dumps[key]))
        try:
            differences = compare(data, memory)
        except ConfigError as error:
            msg = f"{config}: {error}"
            raise ConfigError(msg) from error
        if not differences:
            same += 1
            continue
        status = EXIT_DIFFERENT
        name = f" ({memory.name})" if memory.name else ""
        print(
            f"{_device(key)}{name}: {config.name} differs from {dumps[key].name}",
            file=out,
        )
        for difference in differences:
            print(f"  {_describe(difference)}", file=out)
    total = len(configs.keys() | dumps.keys())
    print(f"{same} of {total} devices match their config files", file=out)
    return status


def run(argv: Sequence[str], out: TextIO, err: TextIO) -> int:
    """Run the command line with `argv`, writing to `out` and `err`."""
    argv = list(argv)
    if argv and argv[0] not in COMMANDS and argv[0] not in {"-h", "--help"}:
        argv.insert(0, "show")
    args = _parser().parse_args(argv)
    if args.command == "show":
        return _show(args.files, as_json=args.json, out=out, err=err)
    status = EXIT_OK
    try:
        if args.command == "export":
            _export(args, out)
        elif args.command == "areas":
            _areas(args, out, err)
        elif args.command == "check":
            status = _check(args.paths, out)
        else:
            _compile(args, out)
    except (OSError, DecodeError, ConfigError, SiteError, UsageError) as error:
        print(f"dynalite-eeprom: {error}", file=err)
        return EXIT_ERROR
    return status


def main() -> None:
    """Entry point for the ``dynalite-eeprom`` command."""
    sys.exit(run(sys.argv[1:], sys.stdout, sys.stderr))
