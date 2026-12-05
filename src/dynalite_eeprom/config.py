"""Device configuration as YAML: export it from memory, compile it back.

`export` turns decoded memory into a YAML document that shows everything the
decoder understands. `compile_config` takes an edited document and the dump
it was exported from, and returns the new memory image.

Compiling never rebuilds memory from scratch. The document's writable
settings are applied to the dump (see `encode`), and every other byte stays
as read. The compiled image is then exported again, and compiling fails
unless that gives back the same document (apart from ``programmed``). So an
edit to anything that can't be written yet, such as a button program or a
name, is refused with its path, never dropped.

A setting the document leaves out stays as it is, so a document exported
by an older version (which doesn't show everything a newer one does) still
compiles. `compare` still reports such settings, as only on the device.

The ``programmed`` stamp is set by compiling, not by the document: when
anything else changes, it's set to the time given (System Builder does the
same on each write).
"""

from __future__ import annotations

import re
from contextlib import suppress
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final, override

import yaml

from .devices import (
    CASCADE_FLAGS,
    DAY_RHYTHM_RECORDS,
    LIGHTWASH_RECORD,
    METRIC_RECORD,
    METRIC_TYPES,
    PANIC_PRESET,
    PRESET_DISABLED,
    PREVIOUS_PRESET,
    SENSOR_METRICS_SLOT,
    SENSOR_TASK_SLOT,
    TEMPERATURE_NO_BROADCAST,
    TEMPERATURE_NO_CONTROL,
    CascadeRecord,
    Channel,
    ClosedLoopPreset,
    DeviceMemory,
    DeviceSettings,
    Gateway,
    Indicator,
    IRReceiver,
    LightBand,
    LightDetector,
    Listener,
    OffsetRow,
    Output,
    Panel,
    RelayController,
    Sensor,
    SensorPreset,
    Task,
    button_records,
    channel_role,
    decode,
    level_percent,
)
from .encode import EncodeError, encode, write_stamp
from .functions import expand, recognise
from .image import BLANK, NO_POINTER, Image
from .link import (
    TASK_SLOT,
    ButtonPrograms,
    LinkError,
    link_buttons,
    link_light_bands,
    link_sensor_presets,
    link_tasks,
    link_text,
    resize_closed_loop_presets,
    resize_light_bands,
    resize_sensor_presets,
)
from .listeners import ENTRY_SIZE, format_listener, parse_listener
from .report import startup_preset_text
from .syntax import (
    FULL_LEVEL,
    ProgramSyntaxError,
    assemble,
    format_level,
    format_program,
    parse_level,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime

    from .devices import Button, Channel
    from .program import Instruction
    from .site import AreaNames

type Data = dict[str, object]

FORMAT: Final = 1
"""The document format version, stored as ``format``."""
GLOBAL: Final = "global"
"""A sensor preset that uses the sensor's global no-motion timeout."""
STAMP_KEY: Final = "programmed"
MISSING: Final = "missing"
"""`Difference.note` for a setting only the device has."""
TENTH_TOLERANCE: Final = 1e-6
"""How far ``delta_c`` x 10 may be from a whole number (float rounding)."""
WRITABLE: Final = """\
Writable now: the device name, `text`, `channels` (each record's area,
channel and join; `role` is for reference), `settings` (on panels the
start-up preset, area zero transmit, default to DyNet2 and area link; on
relay controllers all but the start-up preset; on sensors the start-up
preset), relay outputs' area, channel, join, switching, levels and delays,
panel buttons (label, join, flags,
enable_when_panel_disabled, and a `function`, with dynet_mute, or `events`
programs), panel indicators (mode, preset, led,
lights, brightness levels and fade_s; a
button whose function changes gets the indicator System Builder gives that
function, unless its indicator is edited too, and a toggle or ramp gets
its off preset in its channel records), panel tasks (number, name and
program), sensor tasks (number and program), panel and sensor listeners
(`listen` in System Builder's Start(…)/Stop(…) syntax, or a raw entry),
panel proximity_timeout_s, lightwash and lightwash_area, panel
temperature (control, broadcast, respond, offset_c from 0 to 12.7,
min_trigger_s, max_trigger_s, delta_c; flags follows control and
broadcast),
sensor motion_led, no_motion_timeout_s, action_delay_s, resend_inhibit_s,
day_rhythm_areas, ir (ramp_down_level as a byte when changed), each
preset's enabled (a never-used one is set up when enabled), timeout_s,
on_motion and on_no_motion
programs, and the light settings (reporting, measurement, closed-loop
settings, offset rows and closed_loop_presets) and each band's limits and
actions; presets, bands, closed-loop presets and metrics can be added or
removed at the end; and area_cascading timeouts, heartbeats and
same-length programs. Everything else is shown for reference: compiling
refuses changes to it, and keeps the bytes it doesn't understand as they
were. Programs are in System Builder's
task syntax (see dynalite_eeprom.syntax); a function's area must match its
lc, the logical channel record it acts on.\
"""


_SHOWN_ELSEWHERE: Final = re.compile(r"D|SW\d+|T\d+|PMN\d+")
"""Text keys the document shows as fields instead: the device name, button
labels, task names and persistent memory names."""


INDICATOR_DEFAULTS: Final[dict[str, tuple[int, int, str | None]]] = {
    "RecallUserPreset": (0x30, 0xFF, "preset"),
    "TogglePreset": (0x70, 0xFF, "off_preset"),
    "OneTouchRampOnly": (0x4F, 0x00, "off_preset"),
    "LocalTaskControl": (0xFF, 0xFF, None),
    "TaskControl": (0xFF, 0xFF, None),
}
"""The indicator System Builder gives each button function: its mode, its
option byte, and the function setting that holds the preset it follows (none
for a task). Every such button at the test site matches, except two toggles
whose option byte is 0x00."""


OFF_PRESET_FUNCTIONS: Final = frozenset({"TogglePreset", "OneTouchRampOnly"})
"""Functions whose channel records hold their off preset (byte 13): every
toggle and ramp at the test site, confirmed on hardware 2026-11-29."""


class ConfigError(ValueError):
    """A configuration document that can't be compiled."""


class Hex(int):
    """An int that YAML shows in hex, such as a device code or flags."""

    __slots__ = ()


class _Dumper(yaml.SafeDumper):
    @override
    def ignore_aliases(self, data: object) -> bool:
        return True


def _represent_hex(dumper: yaml.SafeDumper, value: Hex) -> yaml.Node:
    return dumper.represent_scalar("tag:yaml.org,2002:int", f"0x{value:02x}")


class Inline(dict[str, object]):
    """A small mapping that YAML shows on one line, such as a channel."""

    __slots__ = ()


def _represent_inline(dumper: yaml.SafeDumper, value: Inline) -> yaml.Node:
    return dumper.represent_mapping(
        "tag:yaml.org,2002:map", value.items(), flow_style=True
    )


_Dumper.add_representer(Hex, _represent_hex)
_Dumper.add_representer(Inline, _represent_inline)


# Export.


def _program(
    program: Sequence[Instruction] | None,
    channels: Sequence[Channel],
    names: AreaNames | None = None,
) -> list[str] | None:
    return None if program is None else format_program(program, channels, names)


def _button(
    button: Button,
    channels: Sequence[Channel],
    record: int | None,
    names: AreaNames | None,
) -> Data:
    data: Data = {"number": button.number, "label": button.label}
    if record is not None:
        data["join"] = Hex(channels[record].join)
    data["flags"] = Hex(button.flags)
    data["enable_when_panel_disabled"] = not button.flags & ENABLED_WHEN_DISABLED
    settings = recognise(button, channels)
    if settings is not None:
        for key in ("join", "device"):
            if isinstance(value := settings.get(key), int):
                settings[key] = Hex(value)
        data["function"] = Inline(settings)
        return data
    if record is not None:
        # What the button's own channel record targets, which its programs
        # reach as LC<record>; a function shows it as its area instead.
        data["area"] = channels[record].area
        if channels[record].channel:
            data["channel"] = channels[record].channel
    data["events"] = {
        event.name: _program(event.program, channels, names) for event in button.events
    }
    return data


def _tasks(
    tasks: Sequence[Task], channels: Sequence[Channel], names: AreaNames | None
) -> list[Data]:
    return [
        {
            "number": task.number,
            "name": task.name,
            "program": _program(task.program, channels, names),
        }
        for task in tasks
    ]


def _listeners(listeners: Sequence[Listener]) -> list[Data]:
    """Each listener in System Builder's syntax, or as its raw entry."""
    result: list[Data] = []
    for listener in listeners:
        text = format_listener(listener)
        if text is None:
            result.append(Inline(raw=listener.raw.hex(" ")))
        else:
            result.append(Inline(task=listener.task, listen=text))
    return result


def _listener_entries(items: object, where: str) -> list[bytes]:
    """Return the 16-byte entries for the document's listeners."""
    if not isinstance(items, list):
        msg = f"{where}: expected a list of listeners"
        raise ConfigError(msg)
    entries = []
    for index, item in enumerate(items):
        path = f"{where}[{index}]"
        if isinstance(item, dict) and set(item) == {"raw"}:
            raw = item["raw"]
            try:
                entry = bytes.fromhex(raw) if isinstance(raw, str) else b""
            except ValueError:
                entry = b""
            if len(entry) != ENTRY_SIZE:
                msg = f"{path}.raw: expected {ENTRY_SIZE} bytes in hex"
                raise ConfigError(msg)
            entries.append(entry)
            continue
        if not isinstance(item, dict) or set(item) != {"task", "listen"}:
            msg = f"{path}: expected task and listen, or raw"
            raise ConfigError(msg)
        text = item["listen"]
        if not isinstance(text, str):
            msg = f"{path}.listen: expected text, got {text!r}"
            raise ConfigError(msg)
        try:
            entries.append(parse_listener(text, _int(item, "task", path)))
        except ProgramSyntaxError as error:
            msg = f"{path}: {error}"
            raise ConfigError(msg) from error
    return entries


def _indicators(indicators: Sequence[Indicator]) -> list[Data]:
    return [
        {
            "number": indicator.number,
            "mode": Hex(indicator.mode),
            "preset": indicator.preset,
            "led": indicator.led,
            "lights": indicator.lights,
            "active_level": format_level(indicator.active_level),
            "inactive_level": format_level(indicator.inactive_level),
            "fade_s": indicator.fade_ms / 1000,
        }
        for indicator in indicators
    ]


def _panel(memory: Panel, names: AreaNames | None) -> Data:
    channels = memory.channels
    records = button_records(memory) or {}
    return {
        "buttons": [
            _button(button, channels, records.get(button.number, (None,))[0], names)
            for button in memory.buttons
        ],
        "indicators": _indicators(memory.indicators),
        "tasks": _tasks(memory.tasks, channels, names),
        "listeners": _listeners(memory.listeners),
        "proximity_timeout_s": memory.proximity_timeout_s,
        "lightwash": memory.lightwash,
        "lightwash_area": memory.channels[LIGHTWASH_RECORD].area
        if len(memory.channels) > LIGHTWASH_RECORD
        else None,
        "temperature": None
        if memory.temperature is None
        else {
            "control": memory.temperature.control,
            "broadcast": memory.temperature.broadcast,
            "respond": memory.temperature.respond,
            "offset_c": memory.temperature.offset_tenths / 10,
            "flags": Hex(memory.temperature.flags),
            "min_trigger_s": memory.temperature.min_trigger_s,
            "max_trigger_s": memory.temperature.max_trigger_s,
            "delta_c": memory.temperature.delta_tenths / 10,
        },
    }


def _sensor_preset(
    preset: SensorPreset, channels: Sequence[Channel], names: AreaNames | None
) -> Data:
    if preset.blank:
        return {"preset": preset.preset, "enabled": False}
    return {
        "preset": preset.preset,
        "enabled": preset.enabled,
        "flags": Hex(preset.flags),
        "timeout_s": GLOBAL if preset.timeout_s is None else preset.timeout_s,
        "on_motion": _program(preset.on_motion, channels, names),
        "on_no_motion": _program(preset.on_no_motion, channels, names),
    }


def sb_percent(level: int, full: int = BLANK) -> int:
    """Return a level byte as the percentage System Builder shows.

    It writes floor(% x 2.54) and shows the byte rounded up again (99 % is
    0xfb, 1 % is 0x02, 79 % is 0xc8, and on relay outputs 10 % is 0x19 and
    90 % 0xe4); `full` (0xFF for no limit on closed-loop levels, 0xFE on
    relay outputs) is 100 %.
    """
    return 100 if level in {full, BLANK} else -(-level * 100 // FULL_LEVEL)


def _sb_level(
    item: object, key: str, where: str, before: int, full: int = BLANK
) -> int:
    """Read a percentage as System Builder writes it (unchanged keeps the byte)."""
    if isinstance(item, dict) and key not in item:
        return before
    percent = _int(item, key, where)
    if percent == sb_percent(before, full):
        return before
    if not 0 <= percent <= 100:
        msg = f"{where}.{key}: {percent} isn't from 0 to 100"
        raise ConfigError(msg)
    return full if percent == 100 else percent * FULL_LEVEL // 100


def _offset_row(row: OffsetRow) -> Data:
    sign = -1 if row.max_offset < 0 else 1
    return {
        "enabled": row.enabled,
        "zero_level_pct": sb_percent(row.zero_level),
        "max_offset_pct": sign * sb_percent(abs(row.max_offset)),
    }


def _closed_loop_preset(preset: ClosedLoopPreset) -> Data:
    return {
        "preset": preset.preset,
        "enabled": preset.enabled,
        "target_lux": preset.target_lux,
        "override_preset_level": preset.override_preset_level,
        "min_level_pct": sb_percent(preset.min_level),
        "max_level_pct": sb_percent(preset.max_level),
        "switch_off_allowed": preset.switch_off_allowed,
        "switch_off_lux": preset.switch_off_lux,
        "switch_on_allowed": preset.switch_on_allowed,
        "switch_on_lux": preset.switch_on_lux,
    }


def _light(
    light: LightDetector, channels: Sequence[Channel], names: AreaNames | None
) -> Data:
    return {
        "reporting": light.reporting,
        "measurement": light.measurement,
        "reporting_min_s": light.reporting_min_s,
        "reporting_max_s": light.reporting_max_s,
        "reporting_delta_lux": light.reporting_delta_lux,
        "control": light.control,
        "presets_wraparound": light.presets_wraparound,
        "proceed_if_level_unknown": light.proceed_if_level_unknown,
        "load_shedding": light.load_shedding,
        "closed_loop_update_ms": light.closed_loop_update_ms,
        "switch_off_delay_min": light.switch_off_delay_min,
        "dead_zone_lux": light.dead_zone_lux,
        "decrement_steps": light.decrement_steps,
        "increment_steps": light.increment_steps,
        "day_rhythm_curve": light.day_rhythm_curve,
        "offset_rows": [_offset_row(row) for row in light.offset_rows],
        "closed_loop_presets": [
            _closed_loop_preset(p) for p in light.closed_loop_presets
        ],
        "open_loop_enabled": light.open_loop_enabled,
        "open_loop_update_ms": light.open_loop_update_ms,
        "bands": [
            {
                "number": band.number,
                "low_lux": band.low_lux,
                "high_lux": band.high_lux,
                "actions": _program(band.actions, channels, names),
            }
            for band in light.bands
        ],
    }


def _sensor(memory: Sensor, names: AreaNames | None) -> Data:
    channels = memory.channels
    return {
        "motion_area": memory.motion_area,
        "motion_led": memory.motion_led,
        "no_motion_timeout_s": memory.no_motion_timeout_s,
        "action_delay_s": memory.action_delay_s,
        "resend_inhibit_s": memory.resend_inhibit_s,
        "presets": [_sensor_preset(p, channels, names) for p in memory.presets],
        "light": None
        if memory.light is None
        else _light(memory.light, channels, names),
        "day_rhythm_areas": memory.day_rhythm_areas,
        "ir": None if memory.ir is None else _ir(memory.ir),
        "metrics": [
            Inline(
                type=metric.name,
                detection_s=metric.detection_s,
                reporting_s=metric.reporting_s,
                update_s=metric.update_s,
            )
            for metric in memory.metrics
        ],
        "tasks": _tasks(memory.tasks, channels, names),
        "listeners": _listeners(memory.listeners),
    }


def _ir(ir: IRReceiver) -> Data:
    return {
        "enabled": ir.enabled,
        "preset_fade_s": ir.preset_fade_ms / 1000,
        "switch_fade_s": ir.switch_fade_ms / 1000,
        "ramp_fade_s": ir.ramp_fade_ms / 1000,
        "ramp_wait_s": ir.ramp_wait_ms / 1000,
        "off_preset": ir.off_preset,
        "ramp_down_level": f"{level_percent(ir.ramp_down_level)}%",
        "temperature_midpoint_c": ir.temperature_midpoint_c,
        "rc5_group": chr(ord("A") + ir.rc5_group),
    }


def _output(output: Output) -> Inline:
    entry = Inline(
        number=output.number,
        area=output.channel.area,
        channel=output.channel.channel,
        join=Hex(output.channel.join),
    )
    if output.raw is not None:
        entry.update(
            name=output.name,
            switching=output.switching,
            min_level_pct=sb_percent(output.min_level, FULL_LEVEL),
            max_level_pct=sb_percent(output.max_level, FULL_LEVEL),
            on_delay_s=output.on_delay_s,
            off_delay_s=output.off_delay_s,
        )
    return entry


def _relay_controller(memory: RelayController) -> Data:
    # Area names are the text's A<n> keys, so they're shown (and edited) there.
    return {"outputs": [_output(output) for output in memory.outputs]}


def _cascading(
    records: Sequence[CascadeRecord],
    channels: Sequence[Channel],
    names: AreaNames | None,
) -> list[Data]:
    def area(index: int) -> int | None:
        return channels[index].area if index < len(channels) else None

    items = []
    for record in records:
        item: Data = {"role": record.role, "lc": record.channel}
        item["area"] = area(record.channel)
        if record.parent_channel is not None:
            item["parent_lc"] = record.parent_channel
            item["parent_area"] = area(record.parent_channel)
        if record.flags != CASCADE_FLAGS:
            item["flags"] = Hex(record.flags)
        if record.time_s is not None:
            key = "heartbeat_s" if record.role == "child" else "timeout_s"
            item[key] = record.time_s
        item["presets"] = record.presets_text
        if record.program is not None:
            item["program"] = _program(record.program, channels, names)
        items.append(item)
    return items


STARTUP_NAMES: Final = {"previous": PREVIOUS_PRESET, "panic": PANIC_PRESET}
"""Start-up presets System Builder names rather than numbers."""


def _settings(settings: DeviceSettings) -> Data:
    data: Data = {}
    if settings.startup_preset is not None:
        data["startup_preset"] = (
            startup_preset_text(settings.startup_preset)
            if settings.startup_preset in STARTUP_NAMES.values()
            else settings.startup_preset
        )
    data["start_delay_s"] = (
        None if settings.start_delay_ms is None else settings.start_delay_ms / 1000
    )
    data["area_zero_transmit"] = settings.area_zero_transmit
    data["default_dynet2"] = settings.default_dynet2
    if settings.area_link is not None:
        data["area_link_optional_opcodes"] = settings.area_link
    return data


def _startup_preset(data: Data, default: int | None) -> int | None:
    if default is None or "startup_preset" not in data:
        return default
    value = data["startup_preset"]
    if isinstance(value, str) and value in STARTUP_NAMES:
        return STARTUP_NAMES[value]
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 1 <= value < PANIC_PRESET
    ):
        msg = (
            "settings.startup_preset: expected previous, panic or a preset "
            f"number, got {value!r}"
        )
        raise ConfigError(msg)
    return value


def _apply_settings(memory: DeviceMemory, data: Data) -> None:
    """Apply ``settings``; each one the document leaves out stays as it is."""
    before = memory.settings
    settings = data.get("settings")
    if before is None or not isinstance(settings, dict):
        return
    where = "settings"
    area_link = before.area_link
    if area_link is not None:
        area_link = _optional_bool(
            settings, "area_link_optional_opcodes", where, area_link
        )
    memory.settings = replace(
        before,
        startup_preset=_startup_preset(settings, before.startup_preset),
        area_zero_transmit=_optional_bool(
            settings, "area_zero_transmit", where, before.area_zero_transmit
        ),
        default_dynet2=_optional_bool(
            settings, "default_dynet2", where, before.default_dynet2
        ),
        area_link=area_link,
    )


def _channel(memory: DeviceMemory, channel: Channel) -> Inline:
    entry = Inline(
        index=channel.index,
        area=channel.area,
        channel=channel.channel,
        join=Hex(channel.join),
    )
    if (role := channel_role(memory, channel.index)) is not None:
        entry["role"] = role  # read-only: it follows from the index
    return entry


def _shown_elsewhere(memory: DeviceMemory) -> set[int]:
    """Channel records the document shows as outputs or button targets."""
    if isinstance(memory, RelayController):
        return set(range(len(memory.outputs)))
    if isinstance(memory, Panel) and (records := button_records(memory)):
        return {index for pair in records.values() for index in pair}
    return set()


def to_config(memory: DeviceMemory, names: AreaNames | None = None) -> Data:
    """Return the configuration document for `memory`, as plain data.

    With the site's area `names`, program comments name the areas and
    presets they act on.
    """
    header = memory.header
    shown = _shown_elsewhere(memory)
    data: Data = {
        "format": FORMAT,
        "device": {
            "code": Hex(header.device_code),
            "box": header.box,
            "model": header.model_id,
            "firmware": header.firmware,
            "pcb": header.pcb,
            "kind": type(memory).__name__,
        },
        STAMP_KEY: memory.stamp.isoformat() if memory.stamp else None,
        "name": memory.name,
        "text": {
            k: v for k, v in memory.text.items() if not _SHOWN_ELSEWHERE.fullmatch(k)
        },
        "channels": [
            _channel(memory, c) for c in memory.channels if c.index not in shown
        ],
    }
    if memory.settings is not None:
        data["settings"] = _settings(memory.settings)
    match memory:
        case Panel():
            data["panel"] = _panel(memory, names)
        case Sensor():
            data["sensor"] = _sensor(memory, names)
        case RelayController():
            data["relay_controller"] = _relay_controller(memory)
        case Gateway():
            data["gateway"] = {
                "tasks": _tasks(memory.tasks, memory.channels, names),
                "listeners": _listeners(memory.listeners),
            }
    if memory.cascading:
        data["area_cascading"] = _cascading(memory.cascading, memory.channels, names)
    if memory.persistent:
        data["persistent"] = {
            index: {"value": Hex(value), "name": memory.persistent_names.get(index)}
            for index, value in sorted(memory.persistent.items())
        }
    if memory.notes:
        data["notes"] = list(memory.notes)
    return data


def export(memory: DeviceMemory, names: AreaNames | None = None) -> str:
    """Return `memory`'s configuration as a YAML document (see `to_config`)."""
    header = memory.header
    name = f" ({memory.name})" if memory.name else ""
    title = f"Device 0x{header.device_code:02x} box {header.box}{name}"
    comment = [
        f"{title}, exported by dynalite-eeprom.",
        *WRITABLE.splitlines(),
    ]
    body = yaml.dump(
        to_config(memory, names),
        Dumper=_Dumper,
        sort_keys=False,
        allow_unicode=True,
        width=130,
    )
    return "".join(f"# {line}\n" for line in comment) + body


# Compile.


def load(text: str) -> Data:
    """Parse a YAML configuration document."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as error:
        msg = f"not valid YAML: {error}"
        raise ConfigError(msg) from error
    if not isinstance(data, dict):
        msg = "the document isn't a mapping"
        raise ConfigError(msg)
    version = data.get("format")
    if type(version) is not int or version != FORMAT:
        msg = f"unknown format {version!r} (expected {FORMAT})"
        raise ConfigError(msg)
    return data


def _get(data: object, key: str, path: str) -> object:
    if not isinstance(data, dict) or key not in data:
        msg = f"{path}.{key}: missing" if path else f"{key}: missing"
        raise ConfigError(msg)
    return data[key]


def _int(data: object, key: str, path: str) -> int:
    value = _get(data, key, path)
    if not isinstance(value, int) or isinstance(value, bool):
        msg = f"{path}.{key}: expected a whole number, got {value!r}"
        raise ConfigError(msg)
    return value


def _optional_int(data: object, key: str, path: str, default: int) -> int:
    """Return `key` as a whole number, or `default` if the document leaves it out."""
    if isinstance(data, dict) and key not in data:
        return default
    return _int(data, key, path)


def _bool(data: object, key: str, path: str) -> bool:
    value = _get(data, key, path)
    if not isinstance(value, bool):
        msg = f"{path}.{key}: expected true or false, got {value!r}"
        raise ConfigError(msg)
    return value


SET_UP_FLAGS: Final = 0xFE
"""The flags System Builder gives a preset it sets up with no on-motion delay
(the pantry sensor's preset 1, 2026-12-01)."""


def _apply_presets(
    presets: list[SensorPreset], data: object, path: str
) -> list[SensorPreset]:
    if not isinstance(data, list) or len(data) != len(presets):
        return presets  # adding or removing presets is refused when compared
    result = []
    for index, (preset, item) in enumerate(zip(presets, data, strict=True)):
        where = f"{path}[{index}]"
        enabled = _bool(item, "enabled", where)
        if preset.blank and not enabled:
            result.append(preset)  # nothing else to write in a blank preset
            continue
        flags = preset.flags & ~PRESET_DISABLED
        if preset.blank:
            # Setting it up, as System Builder does: flags 0xFE ("no delay")
            # unless given, the timeout, and programs (laid out when linked).
            flags = _optional_int(item, "flags", where, SET_UP_FLAGS) & ~PRESET_DISABLED
        timeout: int | None = None
        if _get(item, "timeout_s", where) != GLOBAL:
            timeout = _int(item, "timeout_s", where)
        result.append(
            replace(
                preset,
                enabled=enabled,
                flags=flags if enabled else flags | PRESET_DISABLED,
                timeout_s=timeout,
            )
        )
    return result


def _apply_light(light: LightDetector, data: object, path: str) -> LightDetector:
    numbers = {
        key: _int(data, key, path)
        for key in (
            "reporting_min_s",
            "reporting_max_s",
            "reporting_delta_lux",
            "closed_loop_update_ms",
            "switch_off_delay_min",
            "decrement_steps",
            "increment_steps",
            "open_loop_update_ms",
        )
    }
    bands_data = _get(data, "bands", path)
    bands: list[LightBand] = list(light.bands)
    if isinstance(bands_data, list) and len(bands_data) == len(light.bands):
        bands = [
            _apply_band(band, item, f"{path}.bands[{index}]")
            for index, (band, item) in enumerate(
                zip(light.bands, bands_data, strict=True)
            )
        ]
    flags = {
        key: _optional_bool(data, key, path, getattr(light, key))
        for key in (
            "reporting",
            "measurement",
            "control",
            "presets_wraparound",
            "proceed_if_level_unknown",
            "load_shedding",
        )
    }
    curve = light.day_rhythm_curve
    if isinstance(data, dict) and "day_rhythm_curve" in data:
        value = data["day_rhythm_curve"]
        if value is not None:
            value = _int(data, "day_rhythm_curve", path)
            if not 1 <= value <= BLANK:
                msg = f"{path}.day_rhythm_curve: expected null or 1-255, got {value}"
                raise ConfigError(msg)
        curve = value
    return replace(
        light,
        reporting_min_s=numbers["reporting_min_s"],
        reporting_max_s=numbers["reporting_max_s"],
        reporting_delta_lux=numbers["reporting_delta_lux"],
        closed_loop_update_ms=numbers["closed_loop_update_ms"],
        switch_off_delay_min=numbers["switch_off_delay_min"],
        decrement_steps=numbers["decrement_steps"],
        increment_steps=numbers["increment_steps"],
        open_loop_update_ms=numbers["open_loop_update_ms"],
        open_loop_enabled=_bool(data, "open_loop_enabled", path),
        bands=bands,
        dead_zone_lux=_optional_int(data, "dead_zone_lux", path, light.dead_zone_lux),
        day_rhythm_curve=curve,
        offset_rows=_apply_offset_rows(light.offset_rows, data, path),
        closed_loop_presets=_apply_closed_loop_presets(
            light.closed_loop_presets, data, path
        ),
        reporting=flags["reporting"],
        measurement=flags["measurement"],
        control=flags["control"],
        presets_wraparound=flags["presets_wraparound"],
        proceed_if_level_unknown=flags["proceed_if_level_unknown"],
        load_shedding=flags["load_shedding"],
    )


def _apply_offset_rows(
    rows: list[OffsetRow], data: object, path: str
) -> list[OffsetRow]:
    items = data.get("offset_rows") if isinstance(data, dict) else None
    if not isinstance(items, list) or len(items) != len(rows):
        return rows  # left out, or a different number: reported when compared
    result = []
    for index, (row, item) in enumerate(zip(rows, items, strict=True)):
        where = f"{path}.offset_rows[{index}]"
        magnitude = abs(row.max_offset)
        offset = (
            _int(item, "max_offset_pct", where)
            if isinstance(item, dict) and ("max_offset_pct" in item)
            else None
        )
        if offset is not None:
            sign = -1 if offset < 0 else 1
            magnitude = _sb_level(
                {"pct": abs(offset)}, "pct", f"{where}.max_offset_pct", magnitude
            )
            signed = sign * magnitude
        else:
            signed = row.max_offset
        result.append(
            replace(
                row,
                enabled=_optional_bool(item, "enabled", where, row.enabled),
                zero_level=_sb_level(item, "zero_level_pct", where, row.zero_level),
                max_offset=signed,
            )
        )
    return result


def _apply_closed_loop_presets(
    presets: list[ClosedLoopPreset], data: object, path: str
) -> list[ClosedLoopPreset]:
    items = data.get("closed_loop_presets") if isinstance(data, dict) else None
    if not isinstance(items, list) or len(items) != len(presets):
        return presets  # left out, or a different number: reported when compared
    result = []
    for index, (preset, item) in enumerate(zip(presets, items, strict=True)):
        where = f"{path}.closed_loop_presets[{index}]"
        changes = {
            key: _optional_bool(item, key, where, getattr(preset, key))
            for key in (
                "enabled",
                "override_preset_level",
                "switch_off_allowed",
                "switch_on_allowed",
            )
        }
        lux = {
            key: _optional_int(item, key, where, getattr(preset, key))
            for key in ("target_lux", "switch_off_lux", "switch_on_lux")
        }
        result.append(
            replace(
                preset,
                enabled=changes["enabled"],
                override_preset_level=changes["override_preset_level"],
                switch_off_allowed=changes["switch_off_allowed"],
                switch_on_allowed=changes["switch_on_allowed"],
                target_lux=lux["target_lux"],
                switch_off_lux=lux["switch_off_lux"],
                switch_on_lux=lux["switch_on_lux"],
                min_level=_sb_level(item, "min_level_pct", where, preset.min_level),
                max_level=_sb_level(item, "max_level_pct", where, preset.max_level),
            )
        )
    return result


def _apply_band(band: LightBand, item: object, where: str) -> LightBand:
    return replace(
        band,
        low_lux=_int(item, "low_lux", where),
        high_lux=_int(item, "high_lux", where),
    )


def _apply_relay_controller(memory: RelayController, data: Data) -> None:
    outputs = _get(_get(data, "relay_controller", ""), "outputs", "relay_controller")
    if not isinstance(outputs, list) or len(outputs) != len(memory.outputs):
        count = len(memory.outputs)
        msg = f"relay_controller.outputs: expected a list of {count} outputs"
        raise ConfigError(msg)
    new_outputs = []
    for index, (output, item) in enumerate(zip(memory.outputs, outputs, strict=True)):
        where = f"relay_controller.outputs[{index}]"
        channel = replace(
            output.channel,
            area=_int(item, "area", where),
            channel=_int(item, "channel", where),
            join=_optional_int(item, "join", where, output.channel.join),
        )
        memory.channels[channel.index] = channel
        area_name = memory.text.get(f"A{channel.area}")
        settings: dict[str, object] = {}
        if output.raw is not None:
            settings = {
                "switching": _optional_bool(item, "switching", where, output.switching),
                "min_level": _sb_level(
                    item, "min_level_pct", where, output.min_level, FULL_LEVEL
                ),
                "max_level": _sb_level(
                    item, "max_level_pct", where, output.max_level, FULL_LEVEL
                ),
                "on_delay_s": _optional_int(
                    item, "on_delay_s", where, output.on_delay_s
                ),
                "off_delay_s": _optional_int(
                    item, "off_delay_s", where, output.off_delay_s
                ),
            }
        new_outputs.append(
            replace(output, channel=channel, area_name=area_name, **settings)  # type: ignore[arg-type]
        )
    memory.outputs = new_outputs


def _apply_sensor(memory: Sensor, data: Data) -> None:
    sensor = _get(data, "sensor", "")
    if memory.motion_led is not None:
        memory.motion_led = _bool(sensor, "motion_led", "sensor")
        memory.no_motion_timeout_s = _int(sensor, "no_motion_timeout_s", "sensor")
        memory.action_delay_s = _int(sensor, "action_delay_s", "sensor")
        memory.resend_inhibit_s = _int(sensor, "resend_inhibit_s", "sensor")
        memory.presets = _apply_presets(
            memory.presets, _get(sensor, "presets", "sensor"), "sensor.presets"
        )
    if memory.light is not None:
        memory.light = _apply_light(
            memory.light, _get(sensor, "light", "sensor"), "sensor.light"
        )
    _apply_ir(memory, sensor)


@dataclass(frozen=True, slots=True)
class Difference:
    """A value that differs between a document and a device's configuration."""

    path: str
    """Where, for example ``panel.buttons[1].label``."""
    document: object = None
    device: object = None
    note: str = ""
    """``missing`` if only the device has it, ``unknown`` if only the
    document does; empty when both have it."""

    @override
    def __str__(self) -> str:
        """Return the path, with the note if there is one."""
        return f"{self.path} ({self.note})" if self.note else self.path


def _differences(wanted: object, got: object, path: str = "") -> list[Difference]:
    if isinstance(wanted, dict) and isinstance(got, dict):
        found = []
        for key in [*got, *(k for k in wanted if k not in got)]:
            where = f"{path}.{key}" if path else str(key)
            if key not in wanted:
                found.append(Difference(where, device=got[key], note=MISSING))
            elif key not in got:
                found.append(Difference(where, wanted[key], note="unknown"))
            else:
                found += _differences(wanted[key], got[key], where)
        return found
    if isinstance(wanted, list) and isinstance(got, list) and len(wanted) == len(got):
        return [
            difference
            for index, (mine, theirs) in enumerate(zip(wanted, got, strict=True))
            for difference in _differences(mine, theirs, f"{path}[{index}]")
        ]
    if type(wanted) is bool or type(got) is bool:
        same = type(wanted) is type(got) and wanted == got
    else:
        same = wanted == got
    return [] if same else [Difference(path, wanted, got)]


def _event_lines(events: object, where: str) -> dict[str, list[str]]:
    if not isinstance(events, dict):
        msg = f"{where}: expected a mapping of event names to programs"
        raise ConfigError(msg)
    result = {}
    for name, lines in events.items():
        if not (
            isinstance(lines, list) and all(isinstance(line, str) for line in lines)
        ):
            msg = f"{where}.{name}: expected a list of program lines"
            raise ConfigError(msg)
        result[str(name)] = lines
    return result


def _function_lines(settings: object, where: str) -> dict[str, list[str]]:
    if not isinstance(settings, dict):
        msg = f"{where}: expected a mapping"
        raise ConfigError(msg)
    try:
        return expand(settings)
    except ProgramSyntaxError as error:
        msg = f"{where}: {error}"
        raise ConfigError(msg) from error


def _target(button: object, where: str) -> tuple[tuple[int, int], object] | None:
    """Return the (area, channel) a button's document asks for, and its lc.

    A function gives them in its settings, a button with programs at its
    own level (with no lc). None if the document gives no area.
    """
    if not isinstance(button, dict):
        return None
    function = button.get("function")
    source = function if isinstance(function, dict) else button
    if isinstance(function, dict):
        where = f"{where}.function"
    if "area" not in source:
        return None
    channel = _int(source, "channel", where) if "channel" in source else 0
    lc = source.get("lc") if source is function else None
    return (_int(source, "area", where), channel), lc


def _retarget_buttons(memory: Panel, data: Data) -> None:
    """Point buttons at the areas the document gives them.

    Writes the area and channel into both of the button's channel records
    (see `button_records`), as System Builder does. A target that's already
    there needs nothing; any other change needs the usual record layout.
    """
    buttons = _get(_get(data, "panel", ""), "buttons", "panel")
    records = button_records(memory) or {}
    channels = memory.channels
    for index, button in enumerate(buttons if isinstance(buttons, list) else []):
        where = f"panel.buttons[{index}]"
        wanted = _target(button, where)
        if wanted is None:
            continue
        target, lc = wanted
        pair = records.get(index + 1)
        record = pair[0] if pair and lc in {None, pair[0]} else lc
        if (
            isinstance(record, int)
            and 0 <= record < len(channels)
            and (channels[record].area, channels[record].channel) == target
        ):
            continue
        if pair is None or record != pair[0]:
            msg = (
                f"{where}: can't point this button at area {target[0]}: its "
                "channel records aren't laid out as expected"
            )
            raise ConfigError(msg)
        for index_ in pair:
            channels[index_] = replace(
                channels[index_], area=target[0], channel=target[1]
            )


def _apply_button_joins(memory: Panel, data: Data) -> None:
    """Write each button's `join` to both of its channel records."""
    buttons = _get(_get(data, "panel", ""), "buttons", "panel")
    records = button_records(memory) or {}
    for index, button in enumerate(buttons if isinstance(buttons, list) else []):
        pair = records.get(index + 1)
        if pair is None or not isinstance(button, dict) or "join" not in button:
            continue  # a button without the usual records shows no join
        join = _int(button, "join", f"panel.buttons[{index}]")
        for record in pair:
            memory.channels[record] = replace(memory.channels[record], join=join)


def _follows(settings: Data) -> tuple[object, object] | None:
    """Return the function and preset a button's indicator follows, if known."""
    name = settings.get("name")
    if not isinstance(name, str) or name not in INDICATOR_DEFAULTS:
        return None
    key = INDICATOR_DEFAULTS[name][2]
    return name, None if key is None else settings.get(key)


def _follow_functions(memory: Panel, buttons: list[object]) -> None:
    """Set up each button whose function changed as System Builder does.

    Its indicator gets the mode and preset System Builder gives the function,
    and both of its channel records get the off preset of a toggle or ramp
    (none for other functions): the panel uses that to know when the area is
    off, which the toggle reads.
    """
    records = button_records(memory) or {}
    for index, button in enumerate(buttons[: len(memory.buttons)]):
        function = button.get("function") if isinstance(button, dict) else None
        if not isinstance(function, dict) or (wanted := _follows(function)) is None:
            continue
        before = recognise(memory.buttons[index], memory.channels)
        if before is not None and _follows(before) == wanted:
            continue
        name, preset = wanted
        if preset is not None and not isinstance(preset, int):
            continue  # a bad preset is reported when the function is expanded
        mode, option, _ = INDICATOR_DEFAULTS[str(name)]
        if index < len(memory.indicators):
            memory.indicators[index] = replace(
                memory.indicators[index], mode=mode, option=option, preset=preset
            )
        off = preset if name in OFF_PRESET_FUNCTIONS else None
        if (pair := records.get(index + 1)) is None:
            if off is not None:
                msg = (
                    f"panel.buttons[{index}]: can't make this button a {name}: "
                    "its channel records aren't laid out as expected"
                )
                raise ConfigError(msg)
            continue
        for record in pair:
            memory.channels[record] = replace(memory.channels[record], off_preset=off)


INDICATOR_KEYS: Final = frozenset(
    {
        "number",
        "mode",
        "preset",
        "led",
        "lights",
        "active_level",
        "inactive_level",
        "fade_s",
    }
)


def _level(data: object, key: str, path: str) -> int:
    """Read a 0-0xFE level, written as a percentage (``100%``) or a number."""
    value = _get(data, key, path)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str):
        try:
            return parse_level(value, f"{path}.{key}")
        except ProgramSyntaxError as error:
            raise ConfigError(str(error)) from None
    msg = f"{path}.{key}: expected a level such as 100% or 0x11, got {value!r}"
    raise ConfigError(msg)


def _edit_indicators(memory: Panel, original: list[Indicator], items: object) -> None:
    """Apply the mode and preset the document gives each indicator."""
    if not isinstance(items, list) or len(items) != len(original):
        msg = f"panel.indicators: expected a list of {len(original)} indicators"
        raise ConfigError(msg)
    for index, (item, before) in enumerate(zip(items, original, strict=True)):
        where = f"panel.indicators[{index}]"
        if _int(item, "number", where) != before.number:
            msg = f"{where}.number: expected {before.number}"
            raise ConfigError(msg)
        if unknown := sorted(set(item) - INDICATOR_KEYS):
            msg = f"{where}: unknown keys {', '.join(map(str, unknown))}"
            raise ConfigError(msg)
        mode = _int(item, "mode", where)
        preset = (
            None if _get(item, "preset", where) is None else _int(item, "preset", where)
        )
        if (mode, preset) != (before.mode, before.preset):
            memory.indicators[index] = replace(
                memory.indicators[index], mode=mode, preset=preset
            )
        memory.indicators[index] = replace(
            memory.indicators[index],
            led=_bool(item, "led", where),
            lights=_bool(item, "lights", where),
            active_level=_level(item, "active_level", where),
            inactive_level=_level(item, "inactive_level", where),
            fade_ms=_milliseconds(item, "fade_s", where, before.fade_ms),
        )


def _apply_indicators(memory: Panel, data: Data) -> None:
    """Set indicators from changed button functions, then from the document.

    An indicator the document edits keeps the edit, even if its button's
    function changed too.
    """
    panel = _get(data, "panel", "")
    original = list(memory.indicators)
    buttons = _get(panel, "buttons", "panel")
    if isinstance(buttons, list):
        _follow_functions(memory, buttons)
    if isinstance(panel, dict) and "indicators" in panel:
        _edit_indicators(memory, original, panel["indicators"])


def _tenths(data: object, key: str, where: str, default: int) -> int:
    """Return a value given in degrees (such as 0.2) in tenths, checked."""
    if isinstance(data, dict) and key not in data:
        return default
    value = _get(data, key, where)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        msg = f"{where}.{key}: expected a number of degrees, got {value!r}"
        raise ConfigError(msg)
    tenths = round(value * 10)
    if abs(tenths - value * 10) > TENTH_TOLERANCE:
        msg = f"{where}.{key}: must be a multiple of 0.1 °C, got {value!r}"
        raise ConfigError(msg)
    return tenths


def _milliseconds(data: object, key: str, where: str, default: int) -> int:
    """Return a time given in seconds as whole milliseconds (or `default`)."""
    if isinstance(data, dict) and key not in data:
        return default
    value = _get(data, key, where)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        msg = f"{where}.{key}: expected a number of seconds, got {value!r}"
        raise ConfigError(msg)
    return round(value * 1000)


def _optional_bool(data: object, key: str, path: str, default: bool) -> bool:  # noqa: FBT001
    """Return `key` as true or false, or `default` if the document leaves it out."""
    if isinstance(data, dict) and key not in data:
        return default
    return _bool(data, key, path)


def _apply_panel_temperature(memory: Panel, data: Data) -> None:
    """Apply ``panel.temperature``: its flags, offset, trigger times and delta.

    ``flags`` is shown for reference; bits 0 and 1 follow ``control`` and
    ``broadcast``.
    """
    before = memory.temperature
    panel = _get(data, "panel", "")
    if before is None or not isinstance(panel, dict):
        return
    if panel.get("temperature") is None:
        return
    where = "panel.temperature"
    settings = panel["temperature"]
    control = _optional_bool(settings, "control", where, before.control)
    broadcast = _bool(settings, "broadcast", where)
    respond = before.respond
    if before.respond is not None:
        respond = _optional_bool(settings, "respond", where, before.respond)
    flags = before.flags & ~(TEMPERATURE_NO_BROADCAST | TEMPERATURE_NO_CONTROL)
    flags |= 0 if broadcast else TEMPERATURE_NO_BROADCAST
    flags |= 0 if control else TEMPERATURE_NO_CONTROL
    memory.temperature = replace(
        before,
        control=control,
        broadcast=broadcast,
        respond=respond,
        offset_tenths=_tenths(settings, "offset_c", where, before.offset_tenths),
        flags=flags,
        min_trigger_s=_int(settings, "min_trigger_s", where),
        max_trigger_s=_int(settings, "max_trigger_s", where),
        delta_tenths=_tenths(settings, "delta_c", where, before.delta_tenths),
    )


def _apply_channels(memory: DeviceMemory, data: Data) -> None:
    """Apply ``channels``: each listed record's area, channel and join.

    Records shown elsewhere (relay outputs, button targets) aren't listed
    here; a listed index that isn't one of these is reported when compared.
    """
    entries = data.get("channels")
    if not isinstance(entries, list):
        return
    listed = {c.index for c in memory.channels} - _shown_elsewhere(memory)
    for position, item in enumerate(entries):
        where = f"channels[{position}]"
        index = _int(item, "index", where)
        if index not in listed:
            continue  # reported as a difference
        before = memory.channels[index]
        memory.channels[index] = replace(
            before,
            area=_optional_int(item, "area", where, before.area),
            channel=_optional_int(item, "channel", where, before.channel),
            join=_optional_int(item, "join", where, before.join),
        )


def _shown_twice(memory: DeviceMemory) -> list[tuple[tuple[str | int, ...], int]]:
    """Return the settings that are also a channel record's area, with the record.

    A panel's Lightwash area, and a sensor's day rhythm areas.
    """
    if isinstance(memory, Panel) and len(memory.channels) > LIGHTWASH_RECORD:
        return [(("panel", "lightwash_area"), LIGHTWASH_RECORD)]
    if isinstance(memory, Sensor) and memory.day_rhythm_areas:
        return [
            (("sensor", "day_rhythm_areas", n), record)
            for n, record in enumerate(DAY_RHYTHM_RECORDS)
        ]
    return []


def _at(data: object, path: tuple[str | int, ...]) -> tuple[bool, object]:
    """Return whether the document has `path`, and its value there."""
    for key in path:
        # Two branches so the type checker knows each index's type.
        if isinstance(key, int) and isinstance(data, list) and key < len(data):  # noqa: SIM114
            data = data[key]
        elif isinstance(key, str) and isinstance(data, dict) and key in data:
            data = data[key]
        else:
            return False, None
    return True, data


def _apply_shown_twice(
    memory: DeviceMemory, data: Data, original: list[Channel]
) -> None:
    """Apply areas shown both as a setting and as a channel record.

    An edit to either one counts; edits to both must agree.
    """
    for path, record in _shown_twice(memory):
        found, value = _at(data, path)
        if not found:
            continue
        where = ".".join(f"[{k}]" if isinstance(k, int) else k for k in path)
        where = where.replace(".[", "[")
        if isinstance(value, bool) or not isinstance(value, int):
            msg = f"{where}: expected a whole number, got {value!r}"
            raise ConfigError(msg)
        before, current = original[record].area, memory.channels[record]
        if value != before and current.area not in {before, value}:
            msg = (
                f"{where}: {value} disagrees with channel record {record} "
                f"({current.area})"
            )
            raise ConfigError(msg)
        if value != before:
            memory.channels[record] = replace(current, area=value)


def _apply_ir(memory: Sensor, sensor: object) -> None:
    """Apply the IR settings that can be written (see `encode`)."""
    before = memory.ir
    if before is None or not isinstance(sensor, dict) or "ir" not in sensor:
        return
    ir, where = sensor["ir"], "sensor.ir"
    level = before.ramp_down_level
    if isinstance(ir, dict) and "ramp_down_level" in ir:
        value = ir["ramp_down_level"]
        if value != f"{level_percent(level)}%":
            # System Builder's percentages for this byte aren't a simple scale
            # (30 % is 0x4b, 40 % 0x65), so a new level is given as the byte.
            if isinstance(value, str) and value.startswith("0x"):
                value = int(value, 16)
            if isinstance(value, bool) or not isinstance(value, int):
                msg = (
                    f"{where}.ramp_down_level: give a new level as a byte, such "
                    f"as 0x65 (System Builder's 40 %), got {value!r}"
                )
                raise ConfigError(msg)
            level = value
    group = before.rc5_group
    if isinstance(ir, dict) and "rc5_group" in ir:
        letter = ir["rc5_group"]
        if not isinstance(letter, str) or len(letter) != 1 or not letter.isupper():
            msg = f"{where}.rc5_group: expected a letter such as A, got {letter!r}"
            raise ConfigError(msg)
        group = ord(letter) - ord("A")
    memory.ir = replace(
        before,
        enabled=_optional_bool(ir, "enabled", where, before.enabled),
        preset_fade_ms=_milliseconds(ir, "preset_fade_s", where, before.preset_fade_ms),
        switch_fade_ms=_milliseconds(ir, "switch_fade_s", where, before.switch_fade_ms),
        ramp_fade_ms=_milliseconds(ir, "ramp_fade_s", where, before.ramp_fade_ms),
        ramp_wait_ms=_milliseconds(ir, "ramp_wait_s", where, before.ramp_wait_ms),
        off_preset=_optional_int(ir, "off_preset", where, before.off_preset),
        temperature_midpoint_c=_optional_int(
            ir, "temperature_midpoint_c", where, before.temperature_midpoint_c
        ),
        ramp_down_level=level,
        rc5_group=group,
    )


def _apply_panel_features(memory: Panel, data: Data) -> None:
    """Apply the proximity timeout and whether Lightwash is on."""
    panel = data.get("panel")
    if not isinstance(panel, dict):
        return
    if memory.proximity_timeout_s is not None:
        memory.proximity_timeout_s = _optional_int(
            panel, "proximity_timeout_s", "panel", memory.proximity_timeout_s
        )
    if memory.lightwash is not None:
        memory.lightwash = _optional_bool(panel, "lightwash", "panel", memory.lightwash)


def _apply_cascading(memory: DeviceMemory, data: Data) -> None:
    """Apply each area cascading record's timeout or heartbeat."""
    items = data.get("area_cascading")
    if not isinstance(items, list) or len(items) != len(memory.cascading):
        return  # left out, or a different number: reported when compared
    for index, (record, item) in enumerate(zip(memory.cascading, items, strict=True)):
        key = "heartbeat_s" if record.role == "child" else "timeout_s"
        if record.time_s is not None:
            time = _optional_int(item, key, f"area_cascading[{index}]", record.time_s)
            memory.cascading[index] = replace(record, time_s=time)


def _write_cascade_programs(result: Image, memory: DeviceMemory, data: Data) -> Image:
    """Write area cascading programs that keep their length, in place.

    Such as a different preset or fade in a parent's action. A program of
    another length would need the section laid out again, which isn't
    supported yet.
    """
    items = data.get("area_cascading")
    if not isinstance(items, list) or len(items) != len(memory.cascading):
        return result
    patched = bytearray(result.data)
    for index, (record, item) in enumerate(zip(memory.cascading, items, strict=True)):
        lines = item.get("program") if isinstance(item, dict) else None
        if record.program is None or not isinstance(lines, list):
            continue
        where = f"area_cascading[{index}].program"
        pointer = int.from_bytes(record.raw[6:8])
        before = b"".join(instruction.raw for instruction in record.program)
        try:
            wanted = assemble([str(line) for line in lines], pointer)
        except ProgramSyntaxError as error:
            msg = f"{where}: {error}"
            raise ConfigError(msg) from None
        if wanted == before:
            continue
        if len(wanted) != len(before):
            msg = f"{where}: only a program of the same length can be written yet"
            raise ConfigError(msg)
        patched[pointer : pointer + len(wanted)] = wanted
    return Image(bytes(patched))


def _apply(memory: DeviceMemory, data: Data) -> None:
    """Apply the document's writable fields to the decoded memory."""
    original = list(memory.channels)
    _apply_channels(memory, data)
    _apply_cascading(memory, data)
    _apply_settings(memory, data)
    _apply_shown_twice(memory, data, original)
    if isinstance(memory, Sensor):
        _apply_sensor(memory, data)
        if memory.day_rhythm_areas:  # read from the records, which may have changed
            memory.day_rhythm_areas = [
                memory.channels[record].area for record in DAY_RHYTHM_RECORDS
            ]
    if isinstance(memory, RelayController):
        _apply_relay_controller(memory, data)
    if isinstance(memory, Panel):
        _apply_panel_features(memory, data)
        _apply_indicators(memory, data)
        _retarget_buttons(memory, data)
        _apply_button_joins(memory, data)
        _apply_panel_temperature(memory, data)


ENABLED_WHEN_DISABLED: Final = 0x02
"""Button flags bit 1: clear when "Enable when panel disabled" is true
(System Builder change on the pantry panel, 2026-12-01)."""


def _button_flags(button: object, where: str) -> int:
    """Return the button's flags, with `enable_when_panel_disabled` applied."""
    flags = _int(button, "flags", where)
    if isinstance(button, dict) and "enable_when_panel_disabled" in button:
        if _bool(button, "enable_when_panel_disabled", where):
            flags &= ~ENABLED_WHEN_DISABLED
        else:
            flags |= ENABLED_WHEN_DISABLED
    return flags


def _button_programs(memory: Panel, data: Data) -> list[ButtonPrograms]:
    panel = _get(data, "panel", "")
    buttons = _get(panel, "buttons", "panel")
    if not isinstance(buttons, list) or len(buttons) != len(memory.buttons):
        msg = f"panel.buttons: expected a list of {len(memory.buttons)} buttons"
        raise ConfigError(msg)
    result = []
    for index, button in enumerate(buttons):
        where = f"panel.buttons[{index}]"
        flags = _button_flags(button, where)
        if isinstance(button, dict) and "function" in button:
            events = _function_lines(button["function"], f"{where}.function")
        else:
            events = _event_lines(_get(button, "events", where), f"{where}.events")
        result.append(ButtonPrograms(flags=flags, events=events))
    return result


def _task_programs(tasks: object, path: str) -> dict[int, list[str]]:
    """Return the programs of the task list at `path` (such as panel.tasks)."""
    if not isinstance(tasks, list):
        msg = f"{path}: expected a list of tasks"
        raise ConfigError(msg)
    result: dict[int, list[str]] = {}
    for index, task in enumerate(tasks):
        where = f"{path}[{index}]"
        number = _int(task, "number", where)
        program = _get(task, "program", where)
        if not (
            isinstance(program, list) and all(isinstance(line, str) for line in program)
        ):
            msg = f"{where}.program: expected a list of program lines"
            raise ConfigError(msg)
        if number in result:
            msg = f"{where}: task {number} is listed twice"
            raise ConfigError(msg)
        result[number] = program
    return result


def _lines(value: object, where: str) -> list[str] | None:
    """Read a program as a list of lines, or None for no program."""
    if value is None:
        return None
    if not (isinstance(value, list) and all(isinstance(line, str) for line in value)):
        msg = f"{where}: expected a list of program lines, or null"
        raise ConfigError(msg)
    return value


def _preset_programs(
    memory: Sensor, data: Data
) -> list[tuple[list[str] | None, list[str] | None]]:
    presets = _get(_get(data, "sensor", ""), "presets", "sensor")
    if not isinstance(presets, list) or len(presets) != len(memory.presets):
        msg = f"sensor.presets: expected a list of {len(memory.presets)} presets"
        raise ConfigError(msg)
    result: list[tuple[list[str] | None, list[str] | None]] = []
    for index, (preset, item) in enumerate(zip(memory.presets, presets, strict=True)):
        where = f"sensor.presets[{index}]"
        if preset.blank and not preset.enabled:
            result.append((None, None))  # a blank preset shows no programs
            continue
        result.append(
            (
                _lines(_get(item, "on_motion", where), f"{where}.on_motion"),
                _lines(_get(item, "on_no_motion", where), f"{where}.on_no_motion"),
            )
        )
    return result


def _band_programs(light: LightDetector, data: Data) -> list[list[str] | None]:
    path = "sensor.light"
    bands = _get(_get(_get(data, "sensor", ""), "light", "sensor"), "bands", path)
    if not isinstance(bands, list) or len(bands) != len(light.bands):
        msg = f"{path}.bands: expected a list of {len(light.bands)} bands"
        raise ConfigError(msg)
    return [
        _lines(
            _get(item, "actions", f"{path}.bands[{i}]"), f"{path}.bands[{i}].actions"
        )
        for i, item in enumerate(bands)
    ]


def _assembled(program: Sequence[str] | None, where: str = "") -> str | None:
    """Return a program's bytes (assembled at 0) as hex, for comparing."""
    if program is None:
        return None
    try:
        return assemble(program, 0).hex(" ")
    except ProgramSyntaxError as error:
        msg = f"{where}: {error}" if where else str(error)
        raise ConfigError(msg) from error


def _link_sensor(result: Image, memory: Sensor, data: Data) -> Image:
    """Lay out the sensor's programs, if the document changes any.

    Unchanged programs are left exactly where they are, so a sensor whose
    layout the linker doesn't know can still have its settings edited.
    """
    channels = memory.channels
    if memory.motion_led is not None:
        wanted = _preset_programs(memory, data)
        changed = False
        for index, (pair, preset) in enumerate(
            zip(wanted, memory.presets, strict=True)
        ):
            where = f"sensor.presets[{index}]"
            for name, lines, found in (
                ("on_motion", pair[0], preset.on_motion),
                ("on_no_motion", pair[1], preset.on_no_motion),
            ):
                mine = _assembled(lines, f"{where}.{name}")
                changed |= mine != _assembled(_program(found, channels))
        if changed:
            result = link_sensor_presets(result, wanted)
    if memory.light is not None:
        bands = _band_programs(memory.light, data)
        if [
            _assembled(lines, f"sensor.light.bands[{index}].actions")
            for index, lines in enumerate(bands)
        ] != [_assembled(_program(b.actions, channels)) for b in memory.light.bands]:
            result = link_light_bands(result, bands)
    return result


def _string_or_none(data: object, key: str, where: str) -> str | None:
    value = data.get(key) if isinstance(data, dict) else None
    if value is not None and not isinstance(value, str):
        msg = f"{where}.{key}: expected text, got {value!r}"
        raise ConfigError(msg)
    return value


def _other_text(memory: DeviceMemory, data: Data) -> dict[str, str]:
    """Return the device's text with the document's ``text`` applied."""
    other = _get(data, "text", "")
    if not isinstance(other, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in other.items()
    ):
        msg = "text: expected a mapping of text keys to text values"
        raise ConfigError(msg)
    if shown := [k for k in other if _SHOWN_ELSEWHERE.fullmatch(k)]:
        msg = (
            f"text.{shown[0]}: set it through name, a button's label or a "
            "task's name instead"
        )
        raise ConfigError(msg)
    kept = {
        k: v
        for k, v in memory.text.items()
        if k in other or _SHOWN_ELSEWHERE.fullmatch(k)
    }
    return kept | other


def _panel_text(text: dict[str, str], data: Data) -> None:
    """Apply the document's button labels and task names to `text`."""
    panel = data.get("panel")
    buttons = panel.get("buttons") if isinstance(panel, dict) else None
    for index, button in enumerate(buttons if isinstance(buttons, list) else []):
        where = f"panel.buttons[{index}]"
        if (label := _string_or_none(button, "label", where)) is not None:
            text[f"SW{index + 1}"] = label
    for index, task in enumerate(_task_list(data)):
        where = f"panel.tasks[{index}]"
        if (task_name := _string_or_none(task, "name", where)) is not None:
            text[f"T{_int(task, 'number', where)}"] = task_name


def _wanted_text(memory: DeviceMemory, data: Data) -> dict[str, str]:
    """Work out the device's text from the document.

    ``text`` holds every key not shown elsewhere; ``name``, button labels
    and task names set ``D``, ``SW<n>`` and ``T<n>``. None leaves a value
    as it is; keys the document doesn't show (such as unused tasks' default
    names) are kept.
    """
    text = _other_text(memory, data)
    if (name := _string_or_none(data, "name", "")) is not None:
        text["D"] = name
    if isinstance(memory, Panel):
        _panel_text(text, data)
    return text


def _task_list(data: Data) -> list[object]:
    panel = data.get("panel")
    tasks = panel.get("tasks") if isinstance(panel, dict) else None
    return tasks if isinstance(tasks, list) else []


def _canonical_buttons(buttons: list[Data], *, targets: bool = False) -> list[Data]:
    """Buttons with their programs as assembled bytes, for comparing.

    A function and the programs it expands to, or programs that differ only
    in labels and comments, compare equal. Only called on buttons that are
    well formed. With `targets`, each button's (area, channel) is kept, as
    ``target``.
    """
    result = []
    for button in buttons:
        function = button.get("function")
        events = expand(function) if isinstance(function, dict) else button["events"]
        # Targets (area, channel) are checked when they're written: every one
        # the document gives is applied or refused, and encode verifies it.
        canonical = {
            k: v
            for k, v in button.items()
            if k not in {"function", "events", "area", "channel"}
        }
        # `enable_when_panel_disabled` is a bit of the flags (checked when
        # applied), so compare the flags it gives.
        if canonical.pop("enable_when_panel_disabled", None) is not None and (
            "flags" in canonical
        ):
            canonical["flags"] = _button_flags(button, "")
        if targets and (target := _target(button, "")) is not None:
            canonical["target"] = list(target[0])
        canonical["programs"] = {
            name: assemble(lines, 0).hex(" ")
            for name, lines in events.items()  # type: ignore[attr-defined]
        }
        result.append(canonical)
    return result


def _canonical_tasks(tasks: list[Data]) -> list[Data]:
    """Tasks with their programs as assembled bytes, for comparing."""
    return [
        {**task, "program": assemble(task["program"], 0).hex(" ")}  # type: ignore[arg-type]
        for task in tasks
    ]


def _canonical_preset_value(key: str, value: object) -> object:
    if key in {"on_motion", "on_no_motion"}:
        return _assembled(value)  # type: ignore[arg-type]
    if key == "flags" and isinstance(value, int):
        return value & ~PRESET_DISABLED  # bit 0 is shown as `enabled`
    return value


def _canonical_sensor(sensor: Data) -> Data:
    """Return the sensor with its programs as assembled bytes, for comparing."""
    # Only called on documents that have compiled, so they're well formed.
    sensor = dict(sensor)
    sensor["presets"] = [
        {k: _canonical_preset_value(k, v) for k, v in preset.items()}
        for preset in sensor["presets"]  # type: ignore[attr-defined]
    ]
    ir = sensor.get("ir")
    level = ir.get("ramp_down_level") if isinstance(ir, dict) else None
    if isinstance(ir, dict) and isinstance(level, str) and level.startswith("0x"):
        # A new level given as its byte (checked when applied).
        with suppress(ValueError):
            sensor["ir"] = {
                **ir,
                "ramp_down_level": f"{level_percent(int(level, 16))}%",
            }
    light = sensor.get("light")
    if isinstance(light, dict) and isinstance(bands := light.get("bands"), list):
        sensor["light"] = {
            **light,
            "bands": [
                {**band, "actions": _assembled(band["actions"])} for band in bands
            ],
        }
    return sensor


def _canonical_cascade(record: object) -> object:
    """Return an area cascading record with its program assembled."""
    if isinstance(record, dict) and isinstance(record.get("program"), list):
        with suppress(ProgramSyntaxError, TypeError):
            return {**record, "program": assemble(record["program"], 0).hex(" ")}
    return record


def _canonical_listeners(where: Data) -> None:
    """Replace the listeners in `where` with their entries, for comparing.

    So listeners that differ only in spacing or number style compare equal.
    Left as they are if they don't parse (they're then reported as changed).
    """
    if "listeners" not in where:
        return
    try:
        where["listeners"] = [
            e.hex(" ") for e in _listener_entries(where["listeners"], "listeners")
        ]
    except ConfigError:
        return


def _canonical_temperature(temperature: Data) -> Data:
    temperature = dict(temperature)
    if isinstance(flags := temperature.get("flags"), int):
        # Bits 0 and 1 are shown as `control` and `broadcast`.
        temperature["flags"] = flags & ~(
            TEMPERATURE_NO_BROADCAST | TEMPERATURE_NO_CONTROL
        )
    for key in ("delta_c", "offset_c"):
        if isinstance(value := temperature.get(key), float):
            # Checked to be whole tenths when applied, so 0.1 + 0.2 is fine.
            temperature[key] = round(value, 1)
    return temperature


def _canonical_read_only_tasks(result: Data) -> None:
    """Assemble the gateway's and sensors' tasks in `result`, for comparing.

    They're read-only, so not checked before: a task that doesn't assemble
    is left as text, and reported as changed.
    """
    for key in ("gateway", "sensor"):
        part = result.get(key)
        if isinstance(part, dict) and isinstance(part.get("tasks"), list):
            with suppress(ProgramSyntaxError, KeyError, TypeError):
                part["tasks"] = _canonical_tasks(part["tasks"])


def _comparable(data: Data, *, targets: bool = False) -> Data:
    result = {k: v for k, v in data.items() if k != STAMP_KEY}
    for key in ("panel", "gateway", "sensor"):
        if isinstance(part := result.get(key), dict):
            result[key] = part = dict(part)
            _canonical_listeners(part)
    _canonical_read_only_tasks(result)
    if isinstance(sensor := result.get("sensor"), dict):
        result["sensor"] = _canonical_sensor(sensor)
    if isinstance(records := result.get("area_cascading"), list):
        # Read-only, so not checked before: comments (area names) don't
        # count, and a program that doesn't assemble is reported as changed.
        result["area_cascading"] = [_canonical_cascade(r) for r in records]
    panel = result.get("panel")
    if isinstance(panel, dict):
        panel = dict(panel)
        if isinstance(panel.get("buttons"), list):
            panel["buttons"] = _canonical_buttons(panel["buttons"], targets=targets)
        if isinstance(panel.get("tasks"), list):
            panel["tasks"] = _canonical_tasks(panel["tasks"])
        if isinstance(temperature := panel.get("temperature"), dict):
            panel["temperature"] = _canonical_temperature(temperature)
        result["panel"] = panel
    return result


def _length(data: object, *path: str) -> int | None:
    """Return the length of the list at `path` in the document, if there is one."""
    found, value = _at(data, path)
    return len(value) if found and isinstance(value, list) else None


def _resized(image: Image, data: Data) -> Image:
    """Give a sensor the number of presets, bands and closed-loop presets asked for.

    Each list the document gives that's longer or shorter than the device's
    resizes it first (new entries blank, or System Builder's defaults), so
    the document's entries then apply to it as usual.
    """
    memory = decode(image)
    if not isinstance(memory, Sensor):
        return image
    steps: list[tuple[int | None, int, Callable[[Image, int], Image]]] = []
    if memory.light is not None:
        steps += [
            (
                _length(data, "sensor", "light", "closed_loop_presets"),
                len(memory.light.closed_loop_presets),
                resize_closed_loop_presets,
            ),
            (
                _length(data, "sensor", "light", "bands"),
                len(memory.light.bands),
                resize_light_bands,
            ),
        ]
    if memory.motion_led is not None:
        steps.append(
            (
                _length(data, "sensor", "presets"),
                len(memory.presets),
                resize_sensor_presets,
            )
        )
    for wanted, count, resize in steps:
        if wanted is not None and wanted != count:
            try:
                image = resize(image, wanted)
            except LinkError as error:
                raise ConfigError(str(error)) from error
    return image


METRIC_NAMES: Final = {name: number for number, name in METRIC_TYPES.items()}


def _metric_type(value: object, where: str) -> int:
    if isinstance(value, str) and value in METRIC_NAMES:
        return METRIC_NAMES[value]
    if isinstance(value, str) and value.startswith("type 0x"):
        with suppress(ValueError):
            return int(value[5:], 16)
    msg = f"{where}.type: expected one of {', '.join(METRIC_NAMES)}, got {value!r}"
    raise ConfigError(msg)


def _write_metrics(result: Image, memory: DeviceMemory, data: Data) -> Image:
    """Write the document's metrics list, if it differs from the device's.

    Laid out as System Builder does (2026-12-01): a count at +0x12, 16-byte
    records from +0x20, and the section ending after the last one.
    """
    found, items = _at(data, ("sensor", "metrics"))
    if not isinstance(memory, Sensor) or not found or not isinstance(items, list):
        return result
    section = memory.sections.get(SENSOR_METRICS_SLOT)
    if section is None:
        return result  # a metrics list is reported when compared
    records = b""
    for index, item in enumerate(items):
        where = f"sensor.metrics[{index}]"
        record = bytes((BLANK,)) + _metric_type(
            _get(item, "type", where), where
        ).to_bytes(2)
        for key in ("detection_s", "reporting_s", "update_s"):
            value = _int(item, key, where)
            if not 0 <= value <= NO_POINTER - 1:
                msg = f"{where}.{key}: {value} isn't from 0 to 65534"
                raise ConfigError(msg)
            record += value.to_bytes(2)
        records += record.ljust(METRIC_RECORD, bytes((BLANK,)))
    base = section.address
    current = result.data[
        base + 0x20 : base + 0x20 + METRIC_RECORD * len(memory.metrics)
    ]
    if len(items) == len(memory.metrics) and records == current:
        return result
    end = base + 0x20 + len(records)
    limit = min(
        (s.address for s in memory.sections.values() if s.address > base),
        default=len(result),
    )
    if end > limit:
        msg = f"sensor.metrics: {len(items)} metrics don't fit before 0x{limit:04x}"
        raise ConfigError(msg)
    patched = bytearray(result.data)
    patched[base + 1 : base + 3] = (end - base).to_bytes(2)
    patched[base + 0x12 : base + 0x14] = len(items).to_bytes(2)
    patched[base + 0x20 : end] = records
    return Image(bytes(patched))


def _agree(wanted: Data, memory: DeviceMemory) -> None:
    """Give areas shown twice the value that was applied, in both places.

    See `_shown_twice`: an edit to either place was applied (and checked to
    agree), so the other one follows.
    """
    for path, record in _shown_twice(memory):
        area = memory.channels[record].area
        found, _ = _at(wanted, path)
        if found:
            *parents, last = path
            _, parent = _at(wanted, tuple(parents))
            parent[last] = area  # type: ignore[index]
        entries = wanted.get("channels")
        if isinstance(entries, list):
            wanted["channels"] = [
                {**e, "area": area}
                if isinstance(e, dict) and e.get("index") == record
                else e
                for e in entries
            ]


def _link_sensor_tasks(image: Image, memory: Sensor, data: Data) -> Image:
    """Lay out the sensor's tasks and listeners, if the document gives them.

    Either key may be left out (documents from before sensors showed them):
    the device's own are kept for it. Tested on a DUS360CR on 2026-12-05: a
    Start Task (physical 0x10) and a listener both ran a written task.
    """
    sensor = data.get("sensor")
    if (
        not isinstance(sensor, dict)
        or not {"tasks", "listeners"} & sensor.keys()
        or SENSOR_TASK_SLOT not in memory.sections
    ):
        return image
    if "tasks" in sensor:
        tasks = _task_programs(sensor["tasks"], "sensor.tasks")
    else:
        tasks = {t.number: format_program(t.program) for t in memory.tasks}
    if "listeners" in sensor:
        listeners = _listener_entries(sensor["listeners"], "sensor.listeners")
    else:
        listeners = [listener.raw for listener in memory.listeners]
    return link_tasks(image, tasks, listeners)


def compile_config(data: Data, image: Image, *, stamp: datetime | None = None) -> Image:
    """Return `image` with the configuration in `data` applied.

    `image` is the dump `data` was exported from. If anything changes and
    `stamp` is given, the programming stamp is set to it. Raises
    `ConfigError` if `data` is for another device, a value is the wrong
    type or out of range, programs don't assemble or don't fit, or something
    that can't be written was changed.
    """
    dump = image
    image = _resized(image, data)
    memory = decode(image)
    device = _get(data, "device", "")
    code, box = _int(device, "code", "device"), _int(device, "box", "device")
    header = memory.header
    if (code, box) != (header.device_code, header.box):
        msg = (
            f"the document is for device 0x{code:02x} box {box}, but the dump "
            f"is 0x{header.device_code:02x} box {header.box}"
        )
        raise ConfigError(msg)
    _apply(memory, data)
    try:
        result = encode(memory, image)
        if isinstance(memory, Panel) and memory.buttons:
            result = link_buttons(result, _button_programs(memory, data))
        if isinstance(memory, Panel) and TASK_SLOT in memory.sections:
            panel = _get(data, "panel", "")
            listeners = _listener_entries(
                _get(panel, "listeners", "panel"), "panel.listeners"
            )
            tasks = _task_programs(_get(panel, "tasks", "panel"), "panel.tasks")
            result = link_tasks(result, tasks, listeners)
        if isinstance(memory, Sensor):
            result = _link_sensor(result, memory, data)
            result = _link_sensor_tasks(result, memory, data)
        result = _write_cascade_programs(result, memory, data)
        if (text := _wanted_text(memory, data)) != memory.text:
            result = link_text(result, text)
        result = _write_metrics(result, memory, data)
        if stamp is not None and result.data != dump.data:
            result = write_stamp(result, stamp)
    except (EncodeError, LinkError) as error:
        raise ConfigError(str(error)) from error
    wanted = _comparable(data)
    _agree(wanted, memory)
    panel = wanted.get("panel")
    if isinstance(memory, Panel) and isinstance(panel, dict) and "indicators" in panel:
        # Checked when they were applied (some follow the button functions),
        # and encode verified they were written.
        panel["indicators"] = _indicators(memory.indicators)
    differences = _differences(wanted, _comparable(to_config(decode(result))))
    # A setting the document leaves out (such as one a newer version shows,
    # in a document exported before it) stays as it is.
    if differences := [d for d in differences if d.note != MISSING]:
        msg = "can't write these (yet): " + ", ".join(map(str, differences))
        raise ConfigError(msg)
    return result


def compare(data: Data, memory: DeviceMemory) -> list[Difference]:
    """Return what differs between the document `data` and `memory`.

    For finding drift: whether a device still has the configuration a file
    says it has. Comments, labels in programs, and a function against the
    programs it expands to don't count; the programming stamp does (it
    changes on every write). Raises `ConfigError` if `data` is for another
    device or a program in it doesn't assemble.
    """
    device = _get(data, "device", "")
    code, box = _int(device, "code", "device"), _int(device, "box", "device")
    header = memory.header
    if (code, box) != (header.device_code, header.box):
        msg = (
            f"the document is for device 0x{code:02x} box {box}, but the memory "
            f"is 0x{header.device_code:02x} box {header.box}"
        )
        raise ConfigError(msg)
    got = to_config(memory)
    found = []
    if data.get(STAMP_KEY) != got[STAMP_KEY]:
        found.append(Difference(STAMP_KEY, data.get(STAMP_KEY), got[STAMP_KEY]))
    try:
        wanted = _comparable(data, targets=True)
    except (
        ConfigError,
        ProgramSyntaxError,
        KeyError,
        TypeError,
        AttributeError,
    ) as error:
        msg = f"the document isn't well formed: {error}"
        raise ConfigError(msg) from error
    device = _comparable(got, targets=True)
    if isinstance(memory, Panel):
        _shown_targets(wanted, device, memory)
    return found + _differences(wanted, device)


def _shown_targets(wanted: Data, device: Data, memory: Panel) -> None:
    """Give `device`'s buttons the targets `wanted` shows that it doesn't.

    A function that doesn't act on its channel record (a task) doesn't
    show the record's area, so a document that shows it as programs, with
    the button's area, would always differ. The record is the device's
    target.
    """
    records = button_records(memory) or {}
    ours, theirs = (
        part.get("buttons") if isinstance(part := d.get("panel"), dict) else None
        for d in (wanted, device)
    )
    if not isinstance(ours, list) or not isinstance(theirs, list):
        return
    for mine, button in zip(ours, theirs, strict=False):
        number = button.get("number")
        if "target" in mine and "target" not in button and number in records:
            record = memory.channels[records[number][0]]
            button["target"] = [record.area, record.channel]
