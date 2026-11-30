"""Check the decoder against a real site's dumps and System Builder's export.

Skipped unless ``DYNALITE_EEPROM_SITE`` names a folder with ``*.bin`` dumps
(named like ``fd-023-pantry.bin``: device code, box) and a System Builder
device export, ``*Devices.xml``. Real dumps never go in this repository: they
hold a site's names and, on gateways, credentials.
"""

from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from dynalite_eeprom import (
    Channel,
    DeviceMemory,
    Gateway,
    Image,
    Instruction,
    Panel,
    RecallPreset,
    RelayController,
    Sensor,
    changes,
    decode,
    encode,
)
from dynalite_eeprom.config import (
    INDICATOR_DEFAULTS,
    OFF_PRESET_FUNCTIONS,
    compile_config,
    export,
    load,
)
from dynalite_eeprom.devices import button_records
from dynalite_eeprom.functions import expand, recognise
from dynalite_eeprom.link import (
    ButtonPrograms,
    LinkError,
    link_buttons,
    link_light_bands,
    link_sensor_presets,
    link_text,
)
from dynalite_eeprom.syntax import assemble, format_program

SITE = os.environ.get("DYNALITE_EEPROM_SITE")
pytestmark = pytest.mark.skipif(not SITE, reason="DYNALITE_EEPROM_SITE isn't set")


def _int(element: ET.Element, name: str) -> int:
    return int(element.get(name, "0"))


def _site() -> tuple[dict[tuple[int, int], Path], dict[tuple[int, int], ET.Element]]:
    assert SITE is not None
    root = Path(SITE)
    dumps = {
        (int(p.name[:2], 16), int(p.name[3:6])): p
        for p in root.glob("**/*.bin", recurse_symlinks=True)
    }
    (export,) = root.glob("**/*Devices.xml", recurse_symlinks=True)
    details = {}
    for device in ET.parse(export).getroot().iter("DeviceDetails"):  # noqa: S314
        info = device.find("DeviceInfo")
        assert info is not None
        details[(_int(info, "device_code"), _int(info, "box_number"))] = device
    return dumps, details


def _check_panel(memory: Panel, export: ET.Element) -> int:
    for button in export.iter("PanelButton"):
        decoded = memory.buttons[_int(button, "button_index") - 1]
        recalls = [
            i for e in decoded.events for i in e.program if isinstance(i, RecallPreset)
        ]
        areas = {memory.channels[i.channel].area for i in recalls}
        function = button.get("function_name")
        if function == "RecallUserPresetFunction":
            (first,) = recalls
            assert areas == {_int(button, "logical_area")}
            assert first.preset == _int(button, "preset")
            assert first.fade_ms == _int(button, "fade")
        if function == "TogglePresetFunction":
            assert areas == {_int(button, "logical_area")}
            assert {i.preset for i in recalls} == {
                _int(button, "on_preset"),
                _int(button, "off_preset"),
            }
    return len(memory.buttons)


def _check_relay_controller(memory: RelayController, export: ET.Element) -> int:
    channels = list(export.iter("LoadControlChannel"))
    for output, channel in zip(memory.outputs, channels, strict=True):
        assert output.channel.area == _int(channel, "logical_area")
        assert output.channel.channel == _int(channel, "logical_channel")
    return len(memory.outputs)


def _check_sensor(memory: Sensor, export: ET.Element) -> int:
    settings = export.find("SensorDetails")
    assert settings is not None
    assert memory.motion_area == _int(settings, "motion_detector_area")
    timeout = _int(settings, "motion_detector_no_motion_timeout")
    assert memory.no_motion_timeout_s == timeout
    light = memory.light
    assert light is not None
    assert len(light.bands) == _int(settings, "light_detector_band_count")
    # The export stores the closed-loop period in 200 ms units.
    closed = _int(settings, "light_detector_closed_loop_update_period") * 200
    assert light.closed_loop_update_ms == closed
    opened = _int(settings, "light_detector_open_loop_update_period")
    assert light.open_loop_update_ms == opened
    return 1


def _check_gateway(memory: Gateway, export: ET.Element) -> int:
    names = {_int(t, "number"): t.get("name") for t in export.iter("Task")}
    for task in memory.tasks:
        assert task.name == names[task.number]
    return len(memory.tasks)


def _check(memory: DeviceMemory, export: ET.Element) -> tuple[str, int]:
    match memory:
        case Panel():
            return "buttons", _check_panel(memory, export)
        case RelayController():
            return "outputs", _check_relay_controller(memory, export)
        case Sensor():
            return "sensors", _check_sensor(memory, export)
        case Gateway():
            return "tasks", _check_gateway(memory, export)
    assert memory.notes
    return "unsupported", 1


def test_every_device_matches_the_export() -> None:
    dumps, details = _site()
    checked = dict.fromkeys(("buttons", "outputs", "sensors", "tasks"), 0)
    for key, path in sorted(dumps.items()):
        memory = decode(Image.from_file(path))
        kind, count = _check(memory, details[key])
        checked[kind] = checked.get(kind, 0) + count
        assert not [n for n in memory.notes if "layout" not in n], (path, memory.notes)
    assert all(checked.values()), checked


def test_every_dump_round_trips() -> None:
    dumps, _ = _site()
    for path in sorted(dumps.values()):
        image = Image.from_file(path)
        assert encode(decode(image), image).data == image.data, path


def test_motion_led_is_one_bit_on_every_sensor() -> None:
    """As System Builder's LED-only write was: one byte, bit 2."""
    dumps, _ = _site()
    sensors = 0
    for path in sorted(dumps.values()):
        image = Image.from_file(path)
        memory = decode(image)
        if not isinstance(memory, Sensor) or memory.motion_led is None:
            continue
        memory.motion_led = not memory.motion_led
        (change,) = changes(image, encode(memory, image))
        assert len(change.data) == 1, path
        assert change.data[0] ^ image.data[change.address] == 0x04, path
        sensors += 1
    assert sensors


def test_every_dump_exports_and_compiles_back() -> None:
    dumps, _ = _site()
    for path in sorted(dumps.values()):
        image = Image.from_file(path)
        document = load(export(decode(image)))
        assert compile_config(document, image).data == image.data, path


def _programs(memory: DeviceMemory) -> list[list[Instruction]]:
    match memory:
        case Panel() | Gateway():
            programs = [t.program for t in memory.tasks]
            if isinstance(memory, Panel):
                programs += [e.program for b in memory.buttons for e in b.events]
            return programs
        case Sensor():
            programs = [
                p for s in memory.presets for p in (s.on_motion, s.on_no_motion) if p
            ]
            if memory.light is not None:
                programs += [b.actions for b in memory.light.bands if b.actions]
            return programs
    return []


def test_every_program_round_trips_through_text() -> None:
    dumps, _ = _site()
    count = 0
    for path in sorted(dumps.values()):
        memory = decode(Image.from_file(path))
        for program in _programs(memory):
            lines = format_program(program, memory.channels)
            raw = b"".join(i.raw for i in program)
            assert assemble(lines, program[0].address) == raw, (path, lines)
            count += 1
    assert count


# What each System Builder function's export attributes say, as our settings.
_FUNCTION_SETTINGS = {
    "RecallUserPresetFunction": lambda b: {
        "name": "RecallUserPreset",
        "preset": _int(b, "preset"),
        "fade": _int(b, "fade") / 1000,
    },
    "TogglePresetFunction": lambda b: {
        "name": "TogglePreset",
        "on_preset": _int(b, "on_preset"),
        "off_preset": _int(b, "off_preset"),
        "fade": _int(b, "fade") / 1000,
    },
    "OneTouchRampOnlyFunction": lambda b: {
        "name": "OneTouchRampOnly",
        "on_preset": _int(b, "on_preset"),
        "off_preset": _int(b, "off_preset"),
        "fade": _int(b, "fade") / 1000,
        "ramp_time": _int(b, "ramp_rate") / 1000,
        "min_level": f"{_int(b, 'min_ramp_level')}%",
    },
    "TaskControlFunction": lambda b: {
        "name": "TaskControl",
        "device": _int(b, "device_code"),
        "box": _int(b, "box_number"),
        "task": _int(b, "task_number"),
        "action": {1: "start"}[_int(b, "control_type")],
    },
    "LocalTaskControlFunction": lambda b: {
        "name": "LocalTaskControl",
        "task": _int(b, "task_number"),
    },
}


def test_button_functions_match_the_export() -> None:
    dumps, details = _site()
    checked = 0
    for key, path in sorted(dumps.items()):
        memory = decode(Image.from_file(path))
        if not isinstance(memory, Panel):
            continue
        for exported in details[key].iter("PanelButton"):
            expected = _FUNCTION_SETTINGS.get(exported.get("function_name", ""))
            if expected is None:
                continue
            button = memory.buttons[_int(exported, "button_index") - 1]
            settings = recognise(button, memory.channels)
            assert settings is not None, (path, button.number)
            wanted = expected(exported)
            assert {k: settings[k] for k in wanted} == wanted, (path, button.number)
            if "lc" in settings:
                assert settings["lc"] == _int(exported, "proxy_channel_index")
                assert settings["area"] == _int(exported, "logical_area")
            for event, lines in expand(settings).items():
                (program,) = [e for e in button.events if e.name == event]
                raw = b"".join(i.raw for i in program.program)
                assert assemble(lines, program.address) == raw
            checked += 1
    assert checked


def test_every_panel_relinks_to_the_same_bytes() -> None:
    dumps, _ = _site()
    panels = 0
    for path in sorted(dumps.values()):
        image = Image.from_file(path)
        memory = decode(image)
        if not isinstance(memory, Panel):
            continue
        for as_functions in (False, True):
            buttons = []
            for button in memory.buttons:
                settings = recognise(button, memory.channels) if as_functions else None
                events = (
                    expand(settings)
                    if settings
                    else {
                        e.name: format_program(e.program, memory.channels)
                        for e in button.events
                    }
                )
                buttons.append(ButtonPrograms(button.flags, events))
            assert link_buttons(image, buttons).data == image.data, path
        panels += 1
    assert panels


def test_every_text_section_relinks_to_the_same_bytes() -> None:
    dumps, _ = _site()
    relinked = 0
    for path in sorted(dumps.values()):
        image = Image.from_file(path)
        memory = decode(image)
        try:
            linked = link_text(image, memory.text)
        except LinkError:
            assert isinstance(memory, Gateway) or not memory.text, path
            continue
        assert linked.data == image.data, path
        relinked += 1
    assert relinked


def test_every_panel_pairs_its_button_records() -> None:
    """Button n's target is in records 13+n and 109+n, matching the export."""
    dumps, details = _site()
    checked = 0
    for key, path in sorted(dumps.items()):
        memory = decode(Image.from_file(path))
        if not isinstance(memory, Panel):
            continue
        records = button_records(memory)
        assert records is not None, path
        for exported in details[key].iter("PanelButton"):
            number = _int(exported, "button_index")
            record, _ = records[number]
            assert record == _int(exported, "proxy_channel_index"), path
            target = memory.channels[record]
            assert (target.area, target.channel) == (
                _int(exported, "logical_area"),
                _int(exported, "logical_channel"),
            ), (path, number)
            checked += 1
    assert checked


def test_indicators_follow_the_button_functions() -> None:
    dumps, _ = _site()
    checked, different = 0, []
    for path in sorted(dumps.values()):
        memory = decode(Image.from_file(path))
        if not isinstance(memory, Panel):
            continue
        records = button_records(memory)
        assert records is not None, path
        for button, indicator in zip(memory.buttons, memory.indicators, strict=True):
            settings = recognise(button, memory.channels)
            if settings is None:
                continue
            mode, option, key = INDICATOR_DEFAULTS[str(settings["name"])]
            preset = None if key is None else settings[key]
            assert indicator.preset == preset, (path, button.number)
            assert indicator.raw[6] == indicator.raw[7], (path, button.number)
            first, mirror = (memory.channels[r] for r in records[button.number])
            if settings["name"] in OFF_PRESET_FUNCTIONS:
                assert first.off_preset == settings["off_preset"], path
                assert mirror.off_preset in {settings["off_preset"], 4}, path
            if (indicator.mode, indicator.option) != (mode, option):
                different.append((path.name[:6], button.number, indicator.raw.hex()))
            checked += 1
    assert checked > 100
    # The ensuite's button 1 is a Custom function in System Builder that has
    # the same programs as a toggle; the hall's button 2 is a toggle with
    # option 0.
    assert sorted(different) == [
        ("fd-001", 2, "7f701100fe000303"),
        ("fd-021", 1, "7f3f1100feff0000"),
    ]


def test_indicator_leds_and_levels() -> None:
    dumps, _ = _site()
    seen, unlit = 0, []
    for path in sorted(dumps.values()):
        memory = decode(Image.from_file(path))
        if not isinstance(memory, Panel):
            continue
        for indicator in memory.indicators:
            assert indicator.led, (path, indicator.number)
            assert (indicator.inactive_level, indicator.active_level) == (0x11, 0xFE)
            if not indicator.lights:
                unlit.append((path.name[:6], indicator.number))
            seen += 1
    assert seen > 100
    # Only the ensuite fan's LED ever had bit 0 clear, and it's fixed now.
    assert unlit == []


def _text(
    program: list[Instruction] | None, channels: list[Channel]
) -> list[str] | None:
    return None if program is None else format_program(program, channels)


def test_every_sensor_relinks_to_the_same_bytes() -> None:
    dumps, _ = _site()
    checked = 0
    for path in sorted(dumps.values()):
        image = Image.from_file(path)
        memory = decode(image)
        if not isinstance(memory, Sensor) or memory.light is None:
            continue
        channels = memory.channels
        presets = [
            (_text(p.on_motion, channels), _text(p.on_no_motion, channels))
            for p in memory.presets
        ]
        assert link_sensor_presets(image, presets).data == image.data, path
        bands = [_text(band.actions, channels) for band in memory.light.bands]
        assert link_light_bands(image, bands).data == image.data, path
        checked += 1
    assert checked == 12
