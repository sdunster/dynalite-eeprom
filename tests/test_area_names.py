"""A site's area names: gathering, the file, and naming in comments."""

from __future__ import annotations

import io
from typing import TYPE_CHECKING

import pytest

from dynalite_eeprom import decode
from dynalite_eeprom.cli import EXIT_ERROR, EXIT_OK, run
from dynalite_eeprom.config import compile_config, export, load
from dynalite_eeprom.program import disassemble
from dynalite_eeprom.site import (
    AreaName,
    Conflict,
    SiteError,
    dump_areas,
    from_devices,
    from_logical_export,
    gather,
    load_areas,
)
from dynalite_eeprom.syntax import assemble, format_program

from .builder import END, MemoryBuilder, recall
from .test_devices import sensor

if TYPE_CHECKING:
    from pathlib import Path

    from dynalite_eeprom.program import Instruction

LOGICAL = """﻿<LogicalExport id="Root" job="site">
<Folder id="Ground">
<Area id="19" name="Office" category="Lighting">
<Channel id="1" name="Office-Channel 1"/>
<Preset id="1" name="High" type="0"><ChannelLevel id="1" level="254"/></Preset>
<Preset id="4" name="Off" type="0"><ChannelLevel id="1" level="0"/></Preset>
</Area>
<Area id="26" name="Deck"><Preset id="2" name=""/></Area>
</Folder>
</LogicalExport>
"""

NAMES = {
    19: AreaName("Office", {1: "High", 4: "Off"}),
    26: AreaName("Deck"),
}


def _relays(names: dict[str, str]) -> MemoryBuilder:
    builder = MemoryBuilder(device_code=0x4C, model_id=949, size=0x8000)
    builder.channels([(26, 1)] + [(1, n) for n in range(2, 13)])
    return builder.text(0x2D00, {"D": "Relays", **names})


def test_from_logical_export(tmp_path: Path) -> None:
    path = tmp_path / "logical.xml"
    path.write_text(LOGICAL, encoding="utf-8")
    assert from_logical_export(path) == NAMES


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("<LogicalExport>", "no element found"),
        ('<LogicalExport><Area name="x"/></LogicalExport>', "an Area without a usable"),
        ('<LogicalExport><Area id="x"/></LogicalExport>', "an Area without a usable"),
    ],
)
def test_bad_logical_exports(tmp_path: Path, text: str, message: str) -> None:
    path = tmp_path / "logical.xml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(SiteError, match=message):
        from_logical_export(path)


def test_from_devices_reads_area_text() -> None:
    relays = decode(_relays({"A26": "Deck", "A111": "Fan", "APM1": "Mode"}).image())
    assert from_devices([("relays", relays)]) == {"relays": {26: "Deck", 111: "Fan"}}


def test_gather_prefers_the_export_and_reports_conflicts() -> None:
    devices = {"r2": {26: "Deck", 111: "Fan"}, "r1": {19: "Study"}}
    areas, conflicts = gather(NAMES, devices)
    assert areas == {**NAMES, 111: AreaName("Fan")}
    assert list(areas) == [19, 26, 111]
    assert conflicts == [Conflict(19, {"logical export": "Office", "r1": "Study"})]


def test_the_file_round_trips() -> None:
    text = dump_areas({**NAMES, 111: AreaName("Fan")})
    assert text.startswith("19:\n  name: Office\n  presets:\n    1: High\n")
    assert load_areas(text) == {**NAMES, 111: AreaName("Fan")}
    assert load_areas("7: Hall\n") == {7: AreaName("Hall")}
    assert load_areas("") == {}


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("a: [", "not YAML"),
        ("- 1\n", "expected a mapping of area numbers"),
        ("x: Hall\n", "'x': area numbers must be whole numbers"),
        ("true: Hall\n", "area numbers must be whole numbers"),
        ("7: {presets: {}}\n", "7: expected a name"),
        ("7: 5\n", "7: expected a name"),
        ("7: {name: Hall, presets: [High]}\n", "7.presets: expected preset numbers"),
        ("7: {name: Hall, presets: {x: High}}\n", "7.presets: expected preset numbers"),
    ],
)
def test_bad_area_files(text: str, message: str) -> None:
    with pytest.raises(SiteError, match=message):
        load_areas(text)


def test_comments_name_areas_and_presets() -> None:
    builder = MemoryBuilder()
    builder.channels([(19, 0), (19, 2), (77, 0)])
    channels = decode(builder.image()).channels
    lines = [
        "RecallPreset(LC=0, P=1, F=0)",
        "RecallPreset(LC=0, P=3, F=0)",
        "StopFade(LC=1)",
        "RecallPreset(LC=2, P=1, F=0)",
        "Preset(A=19, P=4, F=1)",
        "Preset(A=77, P=4, F=1)",
        "PresetToArea(A=19, P=1, F=0)",
        "LDA ^26[LC0]",
        "Null",
    ]
    program = disassemble_text(lines)
    assert format_program(program, channels, NAMES) == [
        "RecallPreset(LC=0, P=1, F=0)  // area 19 Office: High",
        "RecallPreset(LC=0, P=3, F=0)  // area 19 Office",
        "StopFade(LC=1)  // area 19 channel 2 Office",
        "RecallPreset(LC=2, P=1, F=0)  // area 77",
        "Preset(A=19, P=4, F=1)  // area 19 Office: Off",
        "Preset(A=77, P=4, F=1)",
        "PresetToArea(A=19, P=1, F=0)  // area 19 Office: High",
        "LDA ^26[LC0]  // area 19 Office",
        "Null",
    ]


def disassemble_text(lines: list[str]) -> list[Instruction]:
    builder = MemoryBuilder()
    code = assemble(lines, 0x100)
    builder.put(0x100, code)
    return disassemble(builder.image(), 0x100, 0x100 + len(code))


def test_named_exports_compile_back() -> None:
    builder = sensor()
    builder.sensor_settings([(0xFE, 0xFFFF, recall(0, 1, 0) + END, None)])
    image = builder.image()
    names = {26: AreaName("Deck", {1: "High"})}
    text = export(decode(image), names)
    assert "// area 26 Deck: High" in text
    assert compile_config(load(text), image).data == image.data


def test_cli_areas_and_named_export(tmp_path: Path) -> None:
    relays = tmp_path / "relays.bin"
    relays.write_bytes(_relays({"A19": "Study"}).image().data)
    logical = tmp_path / "logical.xml"
    logical.write_text(LOGICAL, encoding="utf-8")
    areas = tmp_path / "areas.yaml"
    out, err = io.StringIO(), io.StringIO()
    args = ["areas", str(relays), "--logical", str(logical), "-o", str(areas)]
    assert run(args, out, err) == EXIT_OK
    assert load_areas(areas.read_text()) == NAMES
    assert err.getvalue() == (
        "dynalite-eeprom: area 19 is named logical export 'Office', relays 'Study'\n"
    )
    out = io.StringIO()
    assert run(["areas", str(relays)], out, io.StringIO()) == EXIT_OK
    assert out.getvalue() == "19:\n  name: Study\n"

    dump = tmp_path / "sensor.bin"
    dump.write_bytes(sensor().image().data)
    out = io.StringIO()
    assert run(["export", str(dump), "--areas", str(areas)], out, err) == EXIT_OK
    assert "// area 26 Deck" in out.getvalue()


def test_cli_area_errors(tmp_path: Path) -> None:
    bad = tmp_path / "areas.yaml"
    bad.write_text("- 1\n")
    dump = tmp_path / "sensor.bin"
    dump.write_bytes(sensor().image().data)
    err = io.StringIO()
    assert run(["export", str(dump), "--areas", str(bad)], io.StringIO(), err) == (
        EXIT_ERROR
    )
    assert "expected a mapping of area numbers" in err.getvalue()
    err = io.StringIO()
    args = ["areas", "--logical", str(tmp_path / "missing.xml")]
    assert run(args, io.StringIO(), err) == EXIT_ERROR
    assert "missing.xml" in err.getvalue()
