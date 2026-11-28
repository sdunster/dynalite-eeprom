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
    DeviceMemory,
    Gateway,
    Image,
    Panel,
    RecallPreset,
    RelayController,
    Sensor,
    changes,
    decode,
    encode,
)
from dynalite_eeprom.config import compile_config, export, load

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
