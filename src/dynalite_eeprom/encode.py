"""Write decoded fields back into a device's memory.

`encode` doesn't build memory from scratch: most bytes aren't decoded, so it
patches the fields it knows into the image the memory was decoded from, and
keeps every other byte as read. It then decodes the result and checks that it
gives back exactly the memory it was asked to write, so an edit to a field it
can't write (text, programs, channel records, ...) is refused, not dropped.

`changes` lists the byte ranges that differ between two images, which is
what a write to a device needs to send.

Writable so far:

- every device: the programming stamp;
- every device: channel records' area, logical channel and join; on
  panels, also their off preset;
- panels and sensors: area cascading records' timeouts and heartbeats;
- relay controllers: each output's switching, minimum and maximum level and
  on and off delays; area zero transmit, default to DyNet2 and area link;
- panels: the proximity timeout, Lightwash on or off, the start-up preset,
  area zero transmit, default to DyNet2 and area link for optional
  opcodes; sensors: the start-up preset;
- panels: each button indicator's mode, option byte, preset, LED flags,
  brightness levels and fade time; the temperature sensor's control, broadcast and
  respond flags, offset, trigger times and delta;
- sensors: the motion LED, the global no-motion timeout, the action delay,
  the resend inhibit period, the IR settings, each preset's no-motion
  timeout and whether its actions are enabled, and the light detector's
  settings, closed-loop settings, offset rows and presets (not their
  number), and band limits (not the number of bands or their actions).
"""

from __future__ import annotations

from dataclasses import dataclass, fields, is_dataclass
from typing import TYPE_CHECKING, Final

from .container import STAMP_ADDRESS, STAMP_EPOCH, container_pointers
from .devices import (
    AREA_LINK,
    AREA_ZERO_TRANSMIT,
    CASCADE_RECORD,
    CASCADING_SLOTS,
    CHANNEL_FLAGS_OFFSET,
    CHANNEL_JOIN_OFFSET,
    CHANNEL_RECORD,
    CHANNEL_SLOT,
    CLOSED_LOOP_PRESET,
    CLOSED_LOOP_UNIT_MS,
    DEAD_ZONE_UNIT_LUX,
    DEVICE_SETTINGS_SLOT,
    DYNET1_DEFAULT,
    FADE_UNIT_MS,
    INDICATOR_LIGHTS,
    INDICATOR_RECORD,
    INDICATOR_SLOT,
    IR_DISABLED,
    LED_DISABLED,
    LIGHT_DETECTOR_SLOT,
    LIGHTWASH_DISABLED,
    MOTION_LED_BIT,
    NO_REQUESTS,
    OFFSET_POSITIVE,
    OUTPUT_RECORD,
    PANEL_LIGHTWASH_SLOT,
    PANEL_PROXIMITY_SLOT,
    PANEL_TEMPERATURE_SLOT,
    PRESET_DISABLED,
    RELAY_OUTPUT_SLOT,
    SENSOR_IR_SLOT,
    SENSOR_SETTINGS_SLOT,
    STARTUP_SLOT,
    SWITCH_OFF_DENIED,
    SWITCH_ON_DENIED,
    TEMPERATURE_NO_BROADCAST,
    TEMPERATURE_NO_CONTROL,
    TEMPERATURE_RECORD,
    DeviceMemory,
    LightDetector,
    Panel,
    RelayController,
    Sensor,
    SensorPreset,
    decode,
)
from .image import BLANK, NO_POINTER, Image

if TYPE_CHECKING:
    from datetime import datetime

STAMP_BLANK: Final = bytes((BLANK,)) * 5


class EncodeError(ValueError):
    """A memory that can't be written back into the image."""


@dataclass(frozen=True, slots=True)
class Change:
    """A run of bytes that differ between two images."""

    address: int
    data: bytes
    """The new bytes."""

    @property
    def end(self) -> int:
        """One past the last byte."""
        return self.address + len(self.data)


class _Patch:
    """The image's bytes, written to with range-checked big-endian values."""

    def __init__(self, image: Image) -> None:
        self.data = bytearray(image.data)

    def put(self, address: int, raw: bytes) -> None:
        # Addresses come from decoding this image, so they're inside it.
        self.data[address : address + len(raw)] = raw

    def uint(self, address: int, value: int, width: int, what: str) -> None:
        if not 0 <= value < 1 << (8 * width):
            msg = f"{what}: {value} doesn't fit in {width} byte(s)"
            raise EncodeError(msg)
        self.put(address, value.to_bytes(width))

    def bit(self, address: int, mask: int, value: bool) -> None:  # noqa: FBT001
        byte = self.data[address]
        self.data[address] = byte | mask if value else byte & ~mask


def _put_stamp(patch: _Patch, stamp: datetime | None) -> None:
    if stamp is None:
        patch.put(STAMP_ADDRESS, STAMP_BLANK)
        return
    if stamp.tzinfo is None:
        msg = "stamp: needs a time zone"
        raise EncodeError(msg)
    delta = stamp - STAMP_EPOCH
    if delta.microseconds:
        msg = "stamp: must be a whole second"
        raise EncodeError(msg)
    seconds = int(delta.total_seconds())
    patch.put(STAMP_ADDRESS, b"\x00")
    patch.uint(STAMP_ADDRESS + 1, seconds, 4, "stamp")


CHANNEL_RECORDS_OFFSET: Final = 0x1C
"""Where the channel records start in the channel section."""
CHANNEL_AREA_OFFSET: Final = 5
"""Area, then logical channel, both 16-bit, from this byte of a record."""
CHANNEL_OFF_PRESET_OFFSET: Final = 13
"""A panel record's off preset (0 for none)."""


def _put_channels(patch: _Patch, memory: DeviceMemory, original: DeviceMemory) -> None:
    """Write changed channel records' area, logical channel and join.

    Relay controllers' records are their outputs; panels' are what buttons
    and the panel's own features act on, sensors' what their detectors
    act on. Only those five bytes of a record, and a panel record's off
    preset, are written; the rest (such as a relay's "duplicate" flag, or a
    panel's state byte) stay as read.
    """
    section = original.sections.get(CHANNEL_SLOT)
    if section is None:
        return  # no records to write (a changed one fails verification)
    first = section.address + CHANNEL_RECORDS_OFFSET
    for channel, before in zip(memory.channels, original.channels, strict=False):
        record = first + CHANNEL_RECORD * before.index
        what = f"channel {before.index}"
        if (channel.area, channel.channel) != (before.area, before.channel):
            patch.uint(record + CHANNEL_AREA_OFFSET, channel.area, 2, f"{what} area")
            patch.uint(
                record + CHANNEL_AREA_OFFSET + 2, channel.channel, 2, f"{what} channel"
            )
        if channel.join != before.join:
            patch.uint(record + CHANNEL_JOIN_OFFSET, channel.join, 1, f"{what} join")
        if channel.off_preset != before.off_preset:
            if not isinstance(memory, Panel):
                msg = f"{what}: only a panel's records have an off preset"
                raise EncodeError(msg)
            value = 0 if channel.off_preset is None else channel.off_preset
            if not 1 <= value < BLANK and channel.off_preset is not None:
                msg = f"{what} off preset: {value} isn't from 1 to {BLANK - 1}"
                raise EncodeError(msg)
            patch.put(record + CHANNEL_OFF_PRESET_OFFSET, bytes((value,)))


INDICATOR_BYTES: Final = (
    (1, "mode"),
    (2, "inactive_level"),
    (4, "active_level"),
    (5, "option"),
)
"""The indicator fields that are each one byte of the record, by offset."""


def _put_indicators(
    patch: _Patch, image: Image, memory: Panel, original: Panel
) -> None:
    """Write changed indicators' fields.

    The preset is in bytes 6 and 7, which are equal on every button but one;
    a record where they differ can't have its preset changed.
    """
    section = original.sections.get(INDICATOR_SLOT)
    if section is None:
        return  # no records to write (a changed one fails verification)
    first = container_pointers(image, section)[0] + 8
    for indicator, before in zip(memory.indicators, original.indicators, strict=False):
        at = first + INDICATOR_RECORD * (before.number - 1)
        what = f"indicator {before.number}"
        if indicator.led != before.led:
            patch.bit(at, LED_DISABLED, not indicator.led)
        if indicator.lights != before.lights:
            patch.bit(at, INDICATOR_LIGHTS, indicator.lights)
        for offset, name in INDICATOR_BYTES:
            if (value := getattr(indicator, name)) != getattr(before, name):
                patch.uint(at + offset, value, 1, f"{what} {name.replace('_', ' ')}")
        if indicator.fade_ms != before.fade_ms:
            patch.uint(at + 3, _fade_units(indicator.fade_ms, what), 1, f"{what} fade")
        if indicator.preset != before.preset:
            if before.raw[6] != before.raw[7]:
                msg = f"{what}: can't change the preset: bytes 6 and 7 differ"
                raise EncodeError(msg)
            value = _indicator_preset(indicator.preset, what)
            patch.put(at + 6, bytes((value, value)))


SETTINGS_WRITABLE: Final[dict[type, frozenset[str]]] = {
    Panel: frozenset(
        {"area_zero_transmit", "default_dynet2", "area_link", "startup_preset"}
    ),
    Sensor: frozenset({"startup_preset"}),
    RelayController: frozenset({"area_zero_transmit", "default_dynet2", "area_link"}),
}
"""Device settings that have been checked against System Builder, by type."""


def _put_settings(patch: _Patch, memory: DeviceMemory, original: DeviceMemory) -> None:
    wanted, before = memory.settings, original.settings
    if wanted is None or before is None or wanted == before:
        return
    writable = SETTINGS_WRITABLE.get(type(memory), frozenset())
    changed = [
        name
        for name in (
            "area_zero_transmit",
            "default_dynet2",
            "area_link",
            "startup_preset",
        )
        if getattr(wanted, name) != getattr(before, name)
    ]
    if refused := [name for name in changed if name not in writable]:
        msg = f"settings: {', '.join(refused)} can't be written on this device yet"
        raise EncodeError(msg)
    base = original.sections[DEVICE_SETTINGS_SLOT].address
    patch.bit(base + 0x20, AREA_ZERO_TRANSMIT, wanted.area_zero_transmit)
    patch.bit(base + 0x11, DYNET1_DEFAULT, not wanted.default_dynet2)
    if "area_link" in changed and wanted.area_link is not None:
        channels = original.sections[CHANNEL_SLOT].address
        patch.bit(channels + 3, AREA_LINK, wanted.area_link)
    if "startup_preset" in changed and wanted.startup_preset is not None:
        startup = original.sections[STARTUP_SLOT].address
        patch.uint(startup + 4, wanted.startup_preset, 2, "start-up preset")


def _put_cascading(patch: _Patch, memory: DeviceMemory, original: DeviceMemory) -> None:
    """Write area cascading records' timeouts and heartbeats (+2, 16-bit)."""
    for index, (record, before) in enumerate(
        zip(memory.cascading, original.cascading, strict=False)
    ):
        if record.time_s == before.time_s:
            continue
        if record.time_s is None or before.time_s is None:
            msg = f"area cascading record {index}: its time can't be added or removed"
            raise EncodeError(msg)
        section = original.sections[CASCADING_SLOTS[type(original)]]
        at = section.address + 0x20 + CASCADE_RECORD * index
        patch.uint(at + 2, record.time_s, 2, f"area cascading record {index} time")


def _put_outputs(
    patch: _Patch, memory: RelayController, original: RelayController
) -> None:
    """Write changed relay outputs' settings records."""
    section = original.sections.get(RELAY_OUTPUT_SLOT)
    for output, before in zip(memory.outputs, original.outputs, strict=False):
        settings = ("switching", "min_level", "max_level", "on_delay_s", "off_delay_s")
        if all(getattr(output, k) == getattr(before, k) for k in settings):
            continue
        if section is None or before.raw is None:
            msg = f"output {before.number}: it has no settings record"
            raise EncodeError(msg)
        at = section.address + 0x20 + OUTPUT_RECORD * (before.number - 1)
        what = f"output {before.number}"
        patch.bit(at, 0x01, not output.switching)
        patch.uint(at + 2, output.min_level, 1, f"{what} minimum level")
        patch.uint(at + 3, output.max_level, 1, f"{what} maximum level")
        patch.uint(at + 4, output.on_delay_s, 2, f"{what} on delay")
        patch.uint(at + 6, output.off_delay_s, 2, f"{what} off delay")


def _put_panel_features(patch: _Patch, memory: Panel, original: Panel) -> None:
    """Write the proximity timeout and whether Lightwash is enabled."""
    if memory.proximity_timeout_s != original.proximity_timeout_s:
        section = original.sections.get(PANEL_PROXIMITY_SLOT)
        if section is None or memory.proximity_timeout_s is None:
            msg = "proximity timeout: the panel has no proximity section"
            raise EncodeError(msg)
        patch.uint(
            section.address + 0x16, memory.proximity_timeout_s, 2, "proximity timeout"
        )
    if memory.lightwash != original.lightwash:
        section = original.sections.get(PANEL_LIGHTWASH_SLOT)
        if section is None or memory.lightwash is None:
            msg = "lightwash: the panel has no Lightwash section"
            raise EncodeError(msg)
        patch.bit(section.address + 0x19, LIGHTWASH_DISABLED, not memory.lightwash)


def _put_panel_temperature(patch: _Patch, memory: Panel, original: Panel) -> None:
    section = original.sections.get(PANEL_TEMPERATURE_SLOT)
    wanted, before = memory.temperature, original.temperature
    if section is None or wanted is None or before is None or wanted == before:
        return
    base = section.address + 0x11
    patch.bit(base, TEMPERATURE_NO_CONTROL, not wanted.control)
    patch.bit(base, TEMPERATURE_NO_BROADCAST, not wanted.broadcast)
    if wanted.offset_tenths != before.offset_tenths:
        if not 0 <= wanted.offset_tenths < 0x80:
            msg = (
                f"temperature offset: {wanted.offset_tenths / 10:g} °C: only "
                "0 to 12.7 can be written (negative offsets aren't checked yet)"
            )
            raise EncodeError(msg)
        patch.uint(section.address + 3, wanted.offset_tenths, 1, "temperature offset")
    if wanted.respond != before.respond:
        channels = original.sections.get(CHANNEL_SLOT)
        if channels is None or wanted.respond is None:
            msg = "temperature: the panel has no temperature channel record"
            raise EncodeError(msg)
        record = (
            channels.address
            + CHANNEL_RECORDS_OFFSET
            + CHANNEL_RECORD * TEMPERATURE_RECORD
        )
        patch.bit(record + CHANNEL_FLAGS_OFFSET, NO_REQUESTS, not wanted.respond)
    patch.uint(base + 1, wanted.min_trigger_s, 2, "temperature minimum trigger")
    patch.uint(base + 3, wanted.max_trigger_s, 2, "temperature maximum trigger")
    patch.uint(base + 5, wanted.delta_tenths, 1, "temperature delta")


def _fade_units(fade_ms: int, what: str) -> int:
    """Return a fade time in the 10 ms units devices store."""
    units, remainder = divmod(fade_ms, FADE_UNIT_MS)
    if remainder:
        msg = f"{what} fade: must be a multiple of {FADE_UNIT_MS} ms"
        raise EncodeError(msg)
    return units


def _indicator_preset(preset: int | None, what: str) -> int:
    """Return the byte that stores an indicator's preset (BLANK for none)."""
    if preset is None:
        return BLANK
    if 1 <= preset <= BLANK:
        return preset - 1
    msg = f"{what} preset: {preset} isn't from 1 to {BLANK}"
    raise EncodeError(msg)


def _put_sensor(patch: _Patch, memory: Sensor, original: Sensor) -> None:
    settings = original.sections.get(SENSOR_SETTINGS_SLOT)
    if settings is not None and original.motion_led is not None:
        base = settings.address
        if memory.motion_led is not None:
            patch.bit(base + 3, MOTION_LED_BIT, memory.motion_led)
        if memory.no_motion_timeout_s is not None:
            patch.uint(base + 8, memory.no_motion_timeout_s, 2, "no-motion timeout")
        if memory.action_delay_s is not None:
            patch.uint(base + 0x18, memory.action_delay_s, 1, "action delay")
        if memory.resend_inhibit_s is not None:
            patch.uint(base + 0x19, memory.resend_inhibit_s, 1, "resend inhibit")
        _put_sensor_presets(patch, base, memory.presets, original.presets)
    _put_ir(patch, memory, original)
    light = original.sections.get(LIGHT_DETECTOR_SLOT)
    if light is not None and memory.light is not None and original.light is not None:
        _put_light_detector(patch, light.address, memory.light, original.light)


def _put_ir(patch: _Patch, memory: Sensor, original: Sensor) -> None:
    """Write the IR settings (each placed by a System Builder change)."""
    wanted, before = memory.ir, original.ir
    section = original.sections.get(SENSOR_IR_SLOT)
    if wanted is None or before is None or section is None or wanted == before:
        return
    base = section.address
    patch.bit(base + 3, IR_DISABLED, not wanted.enabled)
    for offset, name in ((0x13, "preset"), (0x16, "ramp"), (0x19, "switch")):
        fade = getattr(wanted, f"{name}_fade_ms")
        if fade != getattr(before, f"{name}_fade_ms"):
            patch.uint(
                base + offset, _fade_units(fade, f"IR {name}"), 3, f"IR {name} fade"
            )
    if wanted.ramp_wait_ms != before.ramp_wait_ms:
        units = _fade_units(wanted.ramp_wait_ms, "IR ramp wait")
        patch.uint(base + 0x1C, units, 1, "IR ramp wait")
    patch.uint(base + 0x1D, wanted.temperature_midpoint_c, 1, "IR temperature midpoint")
    patch.uint(base + 0x20, wanted.off_preset, 1, "IR off preset")
    patch.uint(base + 0x21, wanted.ramp_down_level, 1, "IR ramp-down level")
    patch.uint(base + 0x12, wanted.rc5_group, 1, "IR RC5 group")


def _put_sensor_presets(
    patch: _Patch,
    base: int,
    presets: list[SensorPreset],
    originals: list[SensorPreset],
) -> None:
    for index, (preset, original) in enumerate(zip(presets, originals, strict=False)):
        record = base + 0x20 + 7 * index
        if original.blank and preset.enabled:
            # Set it up: its flags and timeout; the linker adds its programs.
            timeout = NO_POINTER if preset.timeout_s is None else preset.timeout_s
            patch.uint(record, preset.flags, 1, f"preset {original.preset} flags")
            patch.uint(record + 1, timeout, 2, "preset timeout")
            continue
        if preset.enabled != original.enabled:
            patch.bit(record, PRESET_DISABLED, not preset.enabled)
        if preset.timeout_s == original.timeout_s:
            continue  # leave a disabled preset's blank bytes alone
        timeout = NO_POINTER if preset.timeout_s is None else preset.timeout_s
        if timeout == NO_POINTER and preset.timeout_s is not None:
            msg = f"preset {index + 1} timeout: 0xFFFF means the global timeout"
            raise EncodeError(msg)
        patch.uint(record + 1, timeout, 2, "preset timeout")


def _put_closed_loop(
    patch: _Patch, base: int, closed: int, light: LightDetector, original: LightDetector
) -> None:
    """Write the light settings System Builder's changes placed (2026-12-01)."""
    patch.bit(base + 3, 0x02, not light.reporting)
    patch.bit(base + 4, 0x01, not light.measurement)
    patch.bit(closed, 0x01, not light.control)
    patch.bit(closed, 0x02, light.presets_wraparound)
    patch.bit(closed, 0x10, light.proceed_if_level_unknown)
    patch.bit(closed, 0x80, light.load_shedding)
    if light.dead_zone_lux != original.dead_zone_lux:
        units, remainder = divmod(light.dead_zone_lux, DEAD_ZONE_UNIT_LUX)
        if remainder:
            msg = f"dead zone: must be a multiple of {DEAD_ZONE_UNIT_LUX} lux"
            raise EncodeError(msg)
        patch.uint(closed + 5, units, 1, "dead zone")
    if light.day_rhythm_curve != original.day_rhythm_curve:
        curve = BLANK if light.day_rhythm_curve is None else light.day_rhythm_curve - 1
        patch.uint(closed + 0x0D, curve, 1, "day rhythm curve")
    for n, (row, before) in enumerate(
        zip(light.offset_rows, original.offset_rows, strict=False)
    ):
        patch.bit(closed + 0x0C, 1 << n, row.enabled)
        patch.uint(closed + 8 + n, row.zero_level, 1, f"offset row {n + 2} zero level")
        if row.max_offset != before.max_offset:
            what = f"offset row {n + 2} max offset"
            patch.uint(closed + 0x0A + n, abs(row.max_offset), 1, what)
            if row.max_offset:
                patch.bit(closed, OFFSET_POSITIVE << n, row.max_offset > 0)
    for preset, old in zip(
        light.closed_loop_presets, original.closed_loop_presets, strict=False
    ):
        if preset == old:
            continue
        at = closed + 0x10 + CLOSED_LOOP_PRESET * (old.preset - 1)
        what = f"closed-loop preset {old.preset}"
        patch.bit(at, 0x01, not preset.enabled)
        patch.bit(at, 0x02, not preset.override_preset_level)
        patch.bit(at + 1, SWITCH_OFF_DENIED, not preset.switch_off_allowed)
        patch.bit(at + 1, SWITCH_ON_DENIED, not preset.switch_on_allowed)
        patch.uint(at + 2, preset.max_level, 1, f"{what} max level")
        patch.uint(at + 3, preset.min_level, 1, f"{what} min level")
        patch.uint(at + 8, preset.target_lux, 2, f"{what} target")
        patch.uint(at + 10, preset.switch_off_lux, 2, f"{what} switch-off threshold")
        patch.uint(at + 12, preset.switch_on_lux, 2, f"{what} switch-on threshold")


def _put_light_detector(
    patch: _Patch, base: int, light: LightDetector, original: LightDetector
) -> None:
    closed = int.from_bytes(patch.data[base + 0x12 : base + 0x14])
    open_loop = int.from_bytes(patch.data[base + 0x14 : base + 0x16])
    patch.uint(base + 0x0A, light.reporting_min_s, 1, "reporting minimum")
    patch.uint(base + 0x0B, light.reporting_max_s, 1, "reporting maximum")
    patch.uint(base + 0x0C, light.reporting_delta_lux, 2, "reporting delta")
    units, remainder = divmod(light.closed_loop_update_ms, CLOSED_LOOP_UNIT_MS)
    if remainder:
        msg = f"closed-loop update: must be a multiple of {CLOSED_LOOP_UNIT_MS} ms"
        raise EncodeError(msg)
    patch.uint(closed + 3, units, 1, "closed-loop update")
    patch.uint(closed + 4, light.switch_off_delay_min, 1, "switch-off delay")
    patch.uint(closed + 6, light.decrement_steps, 1, "decrement steps")
    patch.uint(closed + 7, light.increment_steps, 1, "increment steps")
    _put_closed_loop(patch, base, closed, light, original)
    patch.bit(open_loop, 0x01, not light.open_loop_enabled)
    patch.uint(open_loop + 3, light.open_loop_update_ms, 2, "open-loop update")
    for index, band in enumerate(light.bands[: len(original.bands)]):
        record = open_loop + 0x10 + 6 * index
        patch.uint(record, band.low_lux, 2, f"band {band.number} low")
        patch.uint(record + 4, band.high_lux, 2, f"band {band.number} high")


def _same(wanted: object, got: object, original: object) -> bool:
    """Return whether `got` (decoded from the result) matches `wanted`.

    ``raw`` fields hold the bytes as read, so they're compared with
    `original` instead: they're read-only, and editing one is refused.
    """
    if (
        is_dataclass(wanted)
        and not isinstance(wanted, type)
        and type(got) is type(wanted)
        and type(original) is type(wanted)
    ):
        for field in fields(wanted):
            mine, theirs, before = (
                getattr(item, field.name) for item in (wanted, got, original)
            )
            if field.name == "raw":
                if mine != before:
                    return False
            elif not _same(mine, theirs, before):
                return False
        return True
    if (
        isinstance(wanted, list)
        and isinstance(got, list)
        and isinstance(original, list)
        and len(wanted) == len(got) == len(original)
    ):
        return all(map(_same, wanted, got, original))
    return wanted == got


def _differences(
    wanted: DeviceMemory, got: DeviceMemory, original: DeviceMemory
) -> list[str]:
    return [
        field.name
        for field in fields(wanted)
        if not _same(
            getattr(wanted, field.name),
            getattr(got, field.name),
            getattr(original, field.name),
        )
    ]


def encode(memory: DeviceMemory, image: Image) -> Image:
    """Return `image` with `memory`'s writable fields written into it.

    `image` must be the memory `memory` was decoded from (edited with
    `dataclasses.replace` or by assignment). Bytes the decoder doesn't
    understand are kept as they are. Raises `EncodeError` if a value doesn't
    fit, or if the result wouldn't decode back to `memory`, such as when a
    field that can't be written yet was changed.
    """
    original = decode(image)
    if type(memory) is not type(original) or memory.header != original.header:
        msg = "the memory wasn't decoded from this image"
        raise EncodeError(msg)
    patch = _Patch(image)
    if memory.stamp != original.stamp:
        _put_stamp(patch, memory.stamp)
    _put_channels(patch, memory, original)
    _put_settings(patch, memory, original)
    _put_cascading(patch, memory, original)
    if isinstance(memory, RelayController) and isinstance(original, RelayController):
        _put_outputs(patch, memory, original)
    if isinstance(memory, Panel) and isinstance(original, Panel):
        _put_indicators(patch, image, memory, original)
        _put_panel_temperature(patch, memory, original)
        _put_panel_features(patch, memory, original)
    if isinstance(memory, Sensor) and isinstance(original, Sensor):
        _put_sensor(patch, memory, original)
    result = Image(bytes(patch.data))
    if differences := _differences(memory, decode(result), original):
        msg = f"can't write these fields: {', '.join(differences)}"
        raise EncodeError(msg)
    return result


def write_stamp(image: Image, stamp: datetime | None) -> Image:
    """Return `image` with its programming stamp set (None blanks it).

    Raises `EncodeError` if `stamp` has no time zone, isn't a whole second,
    or is outside what the stamp can hold.
    """
    patch = _Patch(image)
    _put_stamp(patch, stamp)
    return Image(bytes(patch.data))


def changes(old: Image, new: Image) -> list[Change]:
    """Return the runs of bytes in `new` that differ from `old`."""
    if len(old) != len(new):
        msg = f"the images differ in size ({len(old)} and {len(new)} bytes)"
        raise EncodeError(msg)
    runs: list[Change] = []
    start: int | None = None
    for address, (before, after) in enumerate(zip(old.data, new.data, strict=True)):
        if before != after and start is None:
            start = address
        elif before == after and start is not None:
            runs.append(Change(start, new.data[start:address]))
            start = None
    if start is not None:
        runs.append(Change(start, new.data[start:]))
    return runs
