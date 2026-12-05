"""Decode a device's memory into what it's configured to do.

`decode` picks the layout from the device code in the header. Only the
parts that have been matched against System Builder's configuration are
decoded; everything else stays out of the result rather than being guessed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from .container import (
    DATA,
    Header,
    Section,
    container_pointers,
    read_directory,
    read_header,
    read_stamp,
    section_at,
)
from .image import BLANK, NO_POINTER, DecodeError, Image
from .program import Instruction, disassemble

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

PANEL: Final = 0xFD
SENSOR: Final = 0xB3
RELAY_CONTROLLER: Final = 0x4C
GATEWAY: Final = 0xDC

TEXT_SLOT: Final = 0
CHANNEL_SLOT: Final = 2
BUTTON_SLOT: Final = 3
INDICATOR_SLOT: Final = 4
SENSOR_SETTINGS_SLOT: Final = 4
LIGHT_DETECTOR_SLOT: Final = 5
PANEL_TASK_SLOT: Final = 11
PANEL_CASCADING_SLOT: Final = 10
PANEL_TEMPERATURE_SLOT: Final = 9
PANEL_PROXIMITY_SLOT: Final = 6
PANEL_LIGHTWASH_SLOT: Final = 5
LIGHTWASH_DISABLED: Final = 0x01
"""Slot 5 +0x19 bit 0: set when Lightwash is disabled."""
LIGHTWASH_RECORD: Final = 2
"""The logical channel record holding a panel's Lightwash area."""
TEMPERATURE_NO_BROADCAST: Final = 0x02
"""Temperature flags bit 1: set when "Broadcast temperature" is disabled."""
TEMPERATURE_NO_CONTROL: Final = 0x01
"""Temperature flags bit 0: set when the sensor's "Control" is disabled."""
TEMPERATURE_RECORD: Final = 5
"""The panel channel record holding the temperature sensor's address."""
CHANNEL_FLAGS_OFFSET: Final = 4
NO_REQUESTS: Final = 0x02
"""Channel record +4 bit 1, on a panel's temperature record: set when
"Respond to temperature requests" is disabled."""
PRESET_DISABLED: Final = 0x01
"""Sensor preset flags bit 0: set when the preset's actions are disabled."""
SENSOR_CASCADING_SLOT: Final = 17
SENSOR_IR_SLOT: Final = 6
SENSOR_METRICS_SLOT: Final = 8
SENSOR_TASK_SLOT: Final = 19
"""A sensor's task section, in the panels' format. Empty on every sensor
dumped; whether sensors run tasks is untested."""
"""A sensor's Metrics list: a count at +0x12, 16-byte records from +0x20."""
METRIC_RECORD: Final = 16
METRIC_TYPES: Final = {0x13: "motion event count"}
"""Metric types seen: System Builder's "Motion Event Count" (2026-12-01)."""
DEVICE_SETTINGS_SLOT: Final = 1
"""Panels', sensors' and relay controllers' device settings (0x33 bytes)."""
DEVICE_SETTINGS_SIZE: Final = 0x33
STARTUP_SLOT: Final = 23
"""Panels' and sensors' slot 23: the start-up preset at +4 (16-bit)."""
PREVIOUS_PRESET: Final = 0xFFFF
"""Start-up preset "Previous Preset"."""
PANIC_PRESET: Final = 0xFFFE
"""Start-up preset "Panic Preset"."""
DYNET1_DEFAULT: Final = 0x01
"""Device settings +0x11 bit 0: set when "Default to DyNet2" is false."""
AREA_ZERO_TRANSMIT: Final = 0x02
"""Device settings +0x20 bit 1: set when "Area zero transmit" is enabled."""
AREA_LINK: Final = 0x02
"""Channel section +3 bit 1: set when "Enable area link for optional
opcodes" is true."""
DAY_RHYTHM_RECORDS: Final = range(21, 26)
"""A sensor's channel records for "Rhythm Receive" day rhythms 1-5."""
IR_DISABLED: Final = 0x01
"""IR section header byte 3, bit 0: set when IR "Control" is disabled
(System Builder change, 2026-12-01)."""
FADE_UNIT_MS: Final = 10
GATEWAY_TASK_SLOT: Final = 19

CHANNEL_RECORD: Final = 14
CHANNEL_JOIN_OFFSET: Final = 9
"""A channel record's join byte (System Builder changes, 2026-12-01)."""
PANEL_CHANNEL_ROLES: Final = {0: "native", 2: "lightwash", 5: "temperature"}
"""What a panel's own channel records are for: the native logical address,
the Lightwash area and the temperature sensor's address. Each placed by a
System Builder change on one panel (2026-11-29 and 2026-12-01)."""
SENSOR_CHANNEL_ROLES: Final = {
    0: "motion",
    1: "light",
    2: "light offset row 2",
    3: "light offset row 3",
    10: "IR temperature",
    **{21 + n: f"day rhythm {n + 1}" for n in range(5)},
}
"""What a sensor's channel records are for, each placed by a System
Builder change on one sensor (2026-11-30 and 2026-12-01). The light
detector's logical address sets the area and join of records 1-3 and the
channel of record 1; the offset rows' channels are records 2 and 3."""
BUTTON_RECORD: Final = 9
INDICATOR_RECORD: Final = 8
LED_DISABLED: Final = 0x80
"""Indicator byte 0: System Builder's "LED" set to Disabled."""
INDICATOR_LIGHTS: Final = 0x01
"""Indicator byte 0: must be set for the indicator to light."""
EVENT_NAMES: Final = ("press", "short press", "hold", "release")
"""What each of a button's four program slots seems to run on. Inferred
from the button types that use them, not confirmed."""
OUTPUTS_BY_MODEL: Final = {949: 12}
RELAY_OUTPUT_SLOT: Final = 4
"""A relay controller's output settings records."""
OUTPUT_RECORD: Final = 16
"""Output channels of relay controllers, by model ID (949 = DDRC1220FR)."""
MOTION_LED_BIT: Final = 0x04
PERSISTENT_SECTION_SIZE: Final = 0x120
"""The persistent memory section: a header, then 256 bytes at +0x20."""
PERSISTENT_ENTRIES: Final = 256


@dataclass(frozen=True, slots=True)
class Channel:
    """One logical channel record: the area and channel something acts on."""

    index: int
    area: int
    channel: int
    """The logical channel in the area; 0 means all channels."""
    raw: bytes
    """All 14 bytes, some of them not decoded yet."""
    join: int = BLANK
    """Byte 9: the join (0xFF joins every channel)."""
    off_preset: int | None = None
    """Byte 13 on a panel: the preset (from 1) that turns a toggle or ramp
    button's area off, so the panel knows its level is then zero. None
    (0x00) for other buttons; relay controllers and sensors have 0xFF."""


@dataclass(frozen=True, slots=True)
class Event:
    """A program a button runs on one event."""

    name: str
    address: int
    program: list[Instruction]


@dataclass(frozen=True, slots=True)
class Button:
    """One panel button."""

    number: int
    """Numbered from 1."""
    label: str | None
    """The button's name, or None if it has none (an empty one is "")."""
    flags: int
    events: list[Event]


@dataclass(frozen=True, slots=True)
class Indicator:
    """How a button's indicator behaves (not fully decoded).

    An 8-byte record: ``7f MODE 11 00 fe OPTION P P``. System Builder sets
    MODE, OPTION and P from the button's function (see `INDICATOR_DEFAULTS`
    in `config`). Byte 0 holds flags (see `led` and `lights`), bytes 2 and 4
    the brightness levels, byte 3 the LED fade time.
    """

    number: int
    led: bool
    """System Builder's "LED" setting: byte 0 bit 7 clear means Enabled.
    Seen captured from System Builder, not tested on its own."""
    lights: bool
    """Byte 0 bit 0. Clear and the indicator never lights, whatever else is
    set (tested on hardware). System Builder doesn't show it."""
    inactive_level: int
    """Byte 2: the indicator's brightness while inactive, 0-0xFE (0xFE =
    100 %). 0x11 (System Builder: 7 %) on every button seen."""
    active_level: int
    """Byte 4: the brightness while active (0xFE = 100 % everywhere seen)."""
    mode: int
    """Byte 1. Seen: 0x30 recall preset, 0x70 toggle, 0x4F one-touch ramp,
    0x3F custom, 0xFF task or none. On a panel, 0x30 lights the indicator
    while the area is at `preset` and 0x70 while it isn't; 0x4F (with option
    0x00) stayed lit throughout a test, so it may follow the channel level."""
    option: int
    """Byte 5. 0xFF, or 0x00 on every one-touch ramp button and two toggles;
    meaning unknown."""
    preset: int | None
    """The preset (from 1) the indicator follows (byte 6), or None. For a
    toggle or ramp it's the off preset. Byte 7 is the same on every button
    but one custom one."""
    raw: bytes
    fade_ms: int = 0
    """Byte 3: the LED fade time in 10 ms units (System Builder's 1.5 s
    wrote 0x96, 2026-12-01). 0 on every button at the test site."""


@dataclass(frozen=True, slots=True)
class Task:
    """A task: a program of packets the device can run."""

    number: int
    """Numbered from 1."""
    name: str | None
    program: list[Instruction]


@dataclass(frozen=True, slots=True)
class Listener:
    """A ``Start(…)`` or ``Stop(…)``: run or stop a task when a message matches.

    Each is a 16-byte entry: ``ff KIND TASK MASK`` and a 7-byte pattern.
    Bit N of the mask means pattern byte N+1 must match; the sync byte
    always does, and the others are wildcards (stored as 0xFF).
    """

    kind: str
    """``start``, ``stop``, or ``start text`` (a text pattern, not decoded)."""
    task: int
    """The task it starts or stops, numbered from 1."""
    mask: int
    pattern: bytes
    """Seven bytes; for a text pattern, the raw entry bytes."""
    raw: bytes

    @property
    def matches(self) -> list[int | None]:
        """The pattern, with None for each wildcard byte."""
        return [self.pattern[0]] + [
            byte if self.mask >> index & 1 else None
            for index, byte in enumerate(self.pattern[1:])
        ]


@dataclass(frozen=True, slots=True)
class Output:
    """A relay controller output channel.

    Its settings are a 16-byte record in slot 4 (count at +0x12, records
    from +0x20), each placed by a System Builder change on Relays 2's spare
    output (2026-12-01): ``FLAGS 00 MIN MAX ON16 OFF16 NAME16`` and six
    unknown bytes.
    """

    number: int
    """Numbered from 1."""
    channel: Channel
    area_name: str | None
    name: str | None = None
    """The output's name (System Builder's channel name), from the text the
    record points to; None if it has none."""
    switching: bool = False
    """"Switching" (flags bit 0 clear)."""
    min_level: int = 0
    """Minimum level, a level byte (floor(% x 2.54); 10 % is 0x19)."""
    max_level: int = 0xFE
    """Maximum level (90 % is 0xE4)."""
    on_delay_s: int = 0
    off_delay_s: int = 0
    raw: bytes | None = None
    """The settings record as read, or None if there isn't one."""


CASCADE_ROLES: Final = {0x00: "unoccupied", 0x01: "child", 0x02: "occupied"}
"""Area cascading record types. System Builder's "Corridor Linking": a
parent area gets an unoccupied and an occupied record, each child area a
child record."""
CASCADE_RECORD: Final = 16
CASCADING_SLOTS: Final[dict[type, int]] = {}
"""The area cascading section's slot, by device type (filled in below)."""
CASCADE_FLAGS: Final = 0xFE
"""The flags byte of every cascading record seen."""


@dataclass(frozen=True, slots=True)
class CascadeRecord:
    """One record of area cascading (System Builder's "Corridor Linking").

    16 bytes: ``TYPE FLAGS TIME16 LC PARENT_LC PROGRAM16`` then up to four
    preset ranges as ``FIRST LAST`` pairs (numbered from 0, 0xFF ends the
    list). Matched against System Builder's Area Cascading tab for the
    three corridors at the test site, and the heartbeats on the bus (a
    child sends Area Cascading Synchronise for the parent's area every
    heartbeat while it's at an occupied preset).
    """

    role: str
    """"unoccupied" (parent: after `time_s` without a heartbeat, run
    `program`), "occupied" (parent: on a heartbeat, run `program`), or
    "child" (send heartbeats every `time_s`), or "type 0x.." if unknown."""
    flags: int
    """0xFE in every record seen."""
    time_s: int | None
    """Occupation timeout (unoccupied) or heartbeat timer (child), or None
    (0xFFFF, the occupied record)."""
    channel: int
    """The logical channel record of this device's area: the parent's for
    the parent's records, the child's for a child record."""
    parent_channel: int | None
    """A child record's logical channel record for the parent area."""
    presets: list[tuple[int, int]]
    """Preset ranges, numbered from 1 and inclusive: when the parent's
    records apply (the area is at one of these presets), or which of the
    child's presets count as occupied."""
    program: list[Instruction] | None
    """What the parent does: recall the unoccupied or occupied preset."""
    raw: bytes

    @property
    def presets_text(self) -> str:
        """The preset ranges as System Builder writes them, such as ``1-3, 5-7``."""
        return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in self.presets)


@dataclass(frozen=True, slots=True)
class DeviceSettings:
    """System Builder's Device Properties: start-up and comms settings.

    In slot 1 (``01 00 33``) on panels, sensors and relay controllers. Each
    setting was placed by a System Builder change on one panel (2026-12-01;
    the start-up preset also on one sensor, 2026-11-30).
    """

    start_delay_ms: int | None
    """"Start delay" (+0x0A, 24-bit, 10 ms units), None if blank. Matched
    against System Builder (1 s on panels), not changed."""
    area_zero_transmit: bool
    """"Area zero transmit" (+0x20 bit 1 set)."""
    default_dynet2: bool
    """"Default to DyNet2" (+0x11 bit 0 clear)."""
    area_link: bool | None
    """"Enable area link for optional opcodes" (the channel section's +3,
    bit 1 set), None without a channel section."""
    startup_preset: int | None
    """"Start-up Preset" (slot 23 +4, 16-bit): a preset from 1,
    `PREVIOUS_PRESET` or `PANIC_PRESET`; None without slot 23."""


@dataclass(slots=True, kw_only=True)
class DeviceMemory:
    """What all decoded devices have in common."""

    header: Header
    stamp: datetime | None
    """When System Builder last wrote the device, if recorded."""
    size: int
    text: dict[str, str] = field(default_factory=dict)
    """The device's ``key=value`` strings (names and labels)."""
    other_text_sections: list[tuple[int, int]] = field(default_factory=list)
    """(address, size) of text sub-sections that aren't decoded. These can
    hold credentials, so their contents are never included."""
    sections: dict[int, Section] = field(default_factory=dict)
    channels: list[Channel] = field(default_factory=list)
    persistent: dict[int, int] = field(default_factory=dict)
    """Persistent memory (``$0``-``$255``) that's set: not 0xFF, or named.
    Tasks read and write it; the device saves changes at most every 15
    minutes."""
    persistent_names: dict[int, str] = field(default_factory=dict)
    """Names System Builder gave persistent memory entries."""
    cascading: list[CascadeRecord] = field(default_factory=list)
    """Area cascading (panels and sensors)."""
    settings: DeviceSettings | None = None
    """Start-up and comms settings (panels, sensors, relay controllers)."""
    notes: list[str] = field(default_factory=list)
    """Parts that couldn't be decoded, and why."""

    @property
    def name(self) -> str | None:
        """The device name System Builder stored, if any."""
        return self.text.get("D") or None


@dataclass(frozen=True, slots=True)
class PanelTemperature:
    """An Antumbra panel's temperature sensor settings (slot 9, at +0x11).

    ``FLAGS MIN16 MAX16 DELTA``, and the offset at +3. Matched against
    System Builder's Temperature Sensor properties (controlled changes on
    one panel, 2026-12-01), and the reports one panel broadcasts (never
    more than 900 s apart, on changes of about 0.2 °C). Its logical area,
    channel and join are channel record 5.
    """

    control: bool
    """"Control": flags bit 0 clear."""
    broadcast: bool
    """"Broadcast temperature": flags bit 1 clear."""
    respond: bool | None
    """"Respond to temperature requests": bit 1 of channel record 5's byte 4
    clear. None if the panel has no record 5."""
    offset_tenths: int
    """"Measured temperature offset" in tenths of a °C (+3; 1.5 °C = 0x0F).
    Read as signed; only a positive offset has been seen."""
    flags: int
    """0xFE (broadcast disabled) or 0xFC (enabled) at the test site."""
    min_trigger_s: int
    max_trigger_s: int
    delta_tenths: int
    """"Delta value" in tenths of a degree Celsius (2 = 0.2 °C)."""
    raw: bytes


@dataclass(slots=True, kw_only=True)
class Panel(DeviceMemory):
    """An Antumbra panel."""

    buttons: list[Button] = field(default_factory=list)
    indicators: list[Indicator] = field(default_factory=list)
    tasks: list[Task] = field(default_factory=list)
    listeners: list[Listener] = field(default_factory=list)
    temperature: PanelTemperature | None = None
    lightwash: bool | None = None
    """Lightwash enabled: slot 5 +0x19 bit 0 clear. Confirmed by a System
    Builder off/on toggle on one panel (0xFF then 0xFE)."""
    proximity_timeout_s: int | None = None
    """The proximity sensor's timeout (slot 6, +0x16). Confirmed by a System
    Builder change and its undo on one panel. The Lightwash area System
    Builder shows with it is channel record 2's area."""


@dataclass(frozen=True, slots=True)
class SensorPreset:
    """What a sensor does while its area is at one preset.

    A 7-byte record: ``FLAGS TIMEOUT16 ON_MOTION16 ON_NO_MOTION16``, the
    last two pointing at programs. Matched field by field against System
    Builder's motion control table for one sensor.
    """

    preset: int
    """Numbered from 1."""
    enabled: bool
    """Bit 0 of the flags clear. System Builder's "disable actions" sets
    only that bit, keeping the timeout and programs (0xEE to 0xEF on one
    sensor, 2026-12-01)."""
    flags: int
    """Seen: 0xFF never set up (the whole record blank), 0xFE enabled, 0xEE
    enabled with the on-motion delay "Resend inhibit period" (so bit 4
    clear may select it), 0xEF that one with its actions disabled."""
    timeout_s: int | None
    """This preset's no-motion timeout, or None to use the sensor's global
    timeout (stored as 0xFFFF)."""
    on_motion: list[Instruction] | None
    on_no_motion: list[Instruction] | None
    raw: bytes

    @property
    def blank(self) -> bool:
        """Whether the preset was never set up (its record is all 0xFF)."""
        return self.raw == bytes([BLANK]) * len(self.raw)


@dataclass(frozen=True, slots=True)
class LightBand:
    """An open-loop light band: what to do while the light level is in it."""

    number: int
    """Numbered from 0, as System Builder does."""
    low_lux: int
    high_lux: int
    actions: list[Instruction] | None


@dataclass(frozen=True, slots=True)
class OffsetRow:
    """A closed-loop offset row: a second or third channel kept at an offset.

    System Builder's "Second/Third Offset Row" (pantry sensor, 2026-12-01).
    """

    enabled: bool
    zero_level: int
    """"Channel zero offset level", a 0-254 level byte."""
    max_offset: int
    """"Channel max row offset", a signed 0-254 level (the sign is a flag)."""


@dataclass(frozen=True, slots=True)
class ClosedLoopPreset:
    """One preset of the closed-loop light control table (16 bytes).

    Placed by System Builder changes on the pantry sensor (2026-12-01).
    Bytes 4-7 (``ff 00 ff 00``) and 14-15 aren't known.
    """

    preset: int
    """Numbered from 1."""
    enabled: bool
    override_preset_level: bool
    switch_off_allowed: bool
    switch_on_allowed: bool
    max_level: int
    """A 0-254 level byte, 0xFF for no limit (100 %)."""
    min_level: int
    target_lux: int
    switch_off_lux: int
    switch_on_lux: int
    raw: bytes


@dataclass(frozen=True, slots=True)
class LightDetector:
    """A sensor's light detector settings (the light section, slot 5).

    Matched against System Builder's Light Control tabs for one sensor.
    """

    reporting_min_s: int
    reporting_max_s: int
    reporting_delta_lux: int
    closed_loop_update_ms: int
    """In 200 ms units in memory (85 = 17 s)."""
    switch_off_delay_min: int
    """"Daylight switch off delay"."""
    decrement_steps: int
    increment_steps: int
    open_loop_enabled: bool
    open_loop_update_ms: int
    bands: list[LightBand]
    reporting: bool = False
    """"Reporting" (light section +3 bit 1 clear)."""
    measurement: bool = True
    """"Light measurement" (+4 bit 0 clear)."""
    control: bool = True
    """Closed loop "Light Control" (closed-loop flags bit 0 clear)."""
    presets_wraparound: bool = False
    """Closed-loop flags bit 1."""
    proceed_if_level_unknown: bool = True
    """Closed-loop flags bit 4."""
    load_shedding: bool = True
    """Closed-loop flags bit 7."""
    dead_zone_lux: int = 0
    """In 10 lux units in memory (closed loop +5)."""
    day_rhythm_curve: int | None = None
    """"Day Rhythm default curve", numbered from 1 (closed loop +0x0D,
    from 0), or None when disabled (0xFF)."""
    offset_rows: list[OffsetRow] = field(default_factory=list)
    closed_loop_presets: list[ClosedLoopPreset] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class Metric:
    """One entry of a sensor's Metrics list (System Builder's Metrics tab).

    ``ff TYPE16 DETECTION16 REPORTING16 UPDATE16``, times in seconds.
    Placed by adding one in System Builder on the pantry sensor (2026-12-01).
    """

    type: int
    detection_s: int
    """"Detection period"."""
    reporting_s: int
    """"Reporting period"."""
    update_s: int
    """The "update interval" System Builder's description shows (it was the
    detection period in the one example)."""
    raw: bytes

    @property
    def name(self) -> str:
        """The metric type's name, or its number."""
        return METRIC_TYPES.get(self.type, f"type 0x{self.type:02x}")


@dataclass(frozen=True, slots=True)
class IRReceiver:
    """A sensor's IR receiver settings (slot 6, System Builder's IR Settings).

    The fades are 24-bit, in 10 ms units: the preset fade at +0x13, the
    ramping fade at +0x16 and the switching fade at +0x19 (each placed by a
    System Builder change; until 0.5.1 the last two were swapped).
    """

    enabled: bool
    preset_fade_ms: int
    switch_fade_ms: int
    """"Fade time for switching channel level" (+0x19)."""
    ramp_fade_ms: int
    """"Fade time for ramping channel level" (+0x16)."""
    ramp_wait_ms: int
    """"Ramping wait time" (+0x1C, 10 ms units)."""
    off_preset: int
    """"Off preset" (+0x20)."""
    ramp_down_level: int
    """"Target level for ramping down", as a level byte (System Builder
    wrote 0x4b for 30 % and 0x65 for 40 %)."""
    rc5_group: int
    """"RC5 group" (+0x12): 0 = A, 1 = B (System Builder change,
    2026-12-01)."""
    raw: bytes
    """The section's 0x30 bytes."""
    temperature_midpoint_c: int = 0
    """"Temperature Midpoint" in whole °C (+0x1D; 21 was 0x15)."""


@dataclass(slots=True, kw_only=True)
class Sensor(DeviceMemory):
    """A DUS360CR or DUS90CS sensor."""

    motion_area: int | None = None
    no_motion_timeout_s: int | None = None
    """The global no-motion timeout."""
    motion_led: bool | None = None
    action_delay_s: int | None = None
    resend_inhibit_s: int | None = None
    presets: list[SensorPreset] = field(default_factory=list)
    light: LightDetector | None = None
    ir: IRReceiver | None = None
    day_rhythm_areas: list[int] = field(default_factory=list)
    """The areas of "Rhythm Receive" day rhythms 1-5 (channel records
    21-25; 1 = unassigned)."""
    metrics: list[Metric] = field(default_factory=list)
    """Statistics the sensor reports on the bus (DyNet 2 metric data)."""
    tasks: list[Task] = field(default_factory=list)
    """Tasks in the task section (slot 19), laid out as a panel's are."""
    listeners: list[Listener] = field(default_factory=list)


@dataclass(slots=True, kw_only=True)
class RelayController(DeviceMemory):
    """A relay load controller."""

    outputs: list[Output] = field(default_factory=list)


@dataclass(slots=True, kw_only=True)
class Gateway(DeviceMemory):
    """A PDEG Ethernet gateway."""

    tasks: list[Task] = field(default_factory=list)
    listeners: list[Listener] = field(default_factory=list)


@dataclass(slots=True, kw_only=True)
class Unsupported(DeviceMemory):
    """A device whose layout the decoder doesn't know; only the header."""


def _read_text(image: Image, memory: DeviceMemory) -> None:
    section = memory.sections.get(TEXT_SLOT)
    if section is None:
        return
    pointers = container_pointers(image, section)
    for index, pointer in enumerate(pointers):
        if index > 0:
            # Other sub-sections hold XML, keys and more; only note their size.
            memory.other_text_sections.append((pointer, image.u16(pointer + 1)))
            continue
        sub = section_at(image, pointer)
        body = image.read(sub.address + 3, sub.size - 3)
        for item in body.split(b"\x00"):
            text = item.rstrip(b"\xff")
            if b"=" not in text or not text.isascii():
                continue
            key, _, value = text.decode("ascii").partition("=")
            memory.text[key] = value


def _read_persistent(image: Image, memory: DeviceMemory) -> None:
    """Read persistent memory and the names System Builder gave its entries.

    It's the data section of 0x120 bytes (its directory slot differs by
    device type). System Builder wrote ``$0`` to its +0x20 and ``$255`` to
    its +0x11F, and stores names as ``PMN<n>=`` text.
    """
    for key, name in memory.text.items():
        if key.startswith("PMN") and key[3:].isdigit():
            memory.persistent_names[int(key[3:])] = name
    for section in memory.sections.values():
        if section.kind == DATA and section.size == PERSISTENT_SECTION_SIZE:
            values = image.read(section.address + 0x20, PERSISTENT_ENTRIES)
            for index, value in enumerate(values):
                if value != BLANK or index in memory.persistent_names:
                    memory.persistent[index] = value
            return


def channel_role(memory: DeviceMemory, index: int) -> str | None:
    """Return what channel record `index` is known to be for, if anything."""
    if isinstance(memory, Panel):
        return PANEL_CHANNEL_ROLES.get(index)
    if isinstance(memory, Sensor):
        return SENSOR_CHANNEL_ROLES.get(index)
    return None


def _read_channels(image: Image, section: Section) -> list[Channel]:
    """Read the logical channel records (a list header at +0x10, records at +0x1C)."""
    if image.u8(section.address + 0x10) != 0x02:
        msg = f"no channel list in the section at 0x{section.address:04x}"
        raise DecodeError(msg)
    count = image.u16(section.address + 0x12)
    first = section.address + 0x1C
    if first + count * CHANNEL_RECORD > section.end:
        msg = f"{count} channel records don't fit in 0x{section.address:04x}"
        raise DecodeError(msg)
    channels = []
    for index in range(count):
        raw = image.read(first + index * CHANNEL_RECORD, CHANNEL_RECORD)
        channels.append(
            Channel(
                index=index,
                area=int.from_bytes(raw[5:7]),
                channel=int.from_bytes(raw[7:9]),
                raw=raw,
                join=raw[CHANNEL_JOIN_OFFSET],
                off_preset=None if raw[13] in {0, BLANK} else raw[13],
            )
        )
    return channels


LISTENER_KINDS: Final = {0x10: "start", 0x20: "stop", 0x13: "start text"}
LISTENER_ENTRY: Final = 16


def _read_listeners(image: Image, section: Section) -> list[Listener]:
    """Read the listener list the task section's first pointer leads to."""
    header = image.u16(section.address + 0x12)
    count = image.u16(header + 1)
    listeners = []
    for index in range(count):
        raw = image.read(header + 0x10 + index * LISTENER_ENTRY, LISTENER_ENTRY)
        kind = LISTENER_KINDS.get(raw[1], f"kind 0x{raw[1]:02x}")
        listeners.append(
            Listener(kind=kind, task=raw[2], mask=raw[3], pattern=raw[4:11], raw=raw)
        )
    return listeners


def _read_tasks(image: Image, section: Section, names: dict[str, str]) -> list[Task]:
    """Read a task list: its header points to a table of 16-bit task pointers.

    Tasks are packed back to back after the startup program (at +0x16), so
    each task's program fills the space up to the next one: System Builder
    sometimes ends one with an extra end byte.
    """
    table_header = image.u16(section.address + 0x14)
    count = image.u16(table_header + 1)
    table = table_header + 0x10
    pointers = [image.u16(table + 2 * index) for index in range(count)]
    starts = sorted({image.u16(section.address + 0x16), *pointers} - {NO_POINTER})
    tasks = []
    for index, pointer in enumerate(pointers):
        if pointer == NO_POINTER:
            continue
        later = [start for start in starts if start > pointer]
        limit = min(later[0] if later else section.end, section.end)
        program = disassemble(image, pointer, max(limit, pointer + 1), whole=True)
        number = index + 1
        name = names.get(f"T{number}")
        empty = all(not instruction.raw.strip(b"\x00") for instruction in program)
        if empty and (name is None or name == f"Task {number}"):
            continue  # an unused task: just end bytes, and the default name
        tasks.append(Task(number=number, name=name, program=program))
    return tasks


def _read_buttons(
    image: Image, section: Section, labels: dict[str, str]
) -> list[Button]:
    sub = container_pointers(image, section)[0]
    count = image.u16(sub + 0x12)
    records = [
        image.read(sub + 0x20 + index * BUTTON_RECORD, BUTTON_RECORD)
        for index in range(count)
    ]
    # Programs are packed back to back, so each ends where the next starts
    # (the last at the sub-section's end): that bounds undecoded bytes.
    pointers = sorted(
        {
            int.from_bytes(record[1 + 2 * slot : 3 + 2 * slot])
            for record in records
            for slot in range(len(EVENT_NAMES))
        }
        - {NO_POINTER}
    )
    code_end = min(sub + image.u16(sub + 1), section.end)
    buttons = []
    for index, record in enumerate(records):
        events = []
        for slot, name in enumerate(EVENT_NAMES):
            pointer = int.from_bytes(record[1 + 2 * slot : 3 + 2 * slot])
            if pointer == NO_POINTER:
                continue
            later = [p for p in pointers if p > pointer]
            limit = later[0] if later else max(code_end, pointer + 1)
            events.append(
                Event(
                    name=name,
                    address=pointer,
                    program=disassemble(image, pointer, min(limit, section.end)),
                )
            )
        number = index + 1
        buttons.append(
            Button(
                number=number,
                label=labels.get(f"SW{number}"),
                flags=record[0],
                events=events,
            )
        )
    return buttons


def _read_indicators(image: Image, section: Section) -> list[Indicator]:
    sub = container_pointers(image, section)[0]
    count = image.u16(sub + 3)
    indicators = []
    for index in range(count):
        raw = image.read(sub + 8 + index * INDICATOR_RECORD, INDICATOR_RECORD)
        indicators.append(
            Indicator(
                number=index + 1,
                led=not raw[0] & LED_DISABLED,
                lights=bool(raw[0] & INDICATOR_LIGHTS),
                inactive_level=raw[2],
                active_level=raw[4],
                mode=raw[1],
                option=raw[5],
                preset=None if raw[6] == 0xFF else raw[6] + 1,
                raw=raw,
                fade_ms=raw[3] * FADE_UNIT_MS,
            )
        )
    return indicators


def _read_cascading(image: Image, section: Section) -> list[CascadeRecord]:
    """Read area cascading: a count at +0x12, records at +0x20, then programs."""
    count = image.u16(section.address + 0x12)
    first = section.address + 0x20
    if first + count * CASCADE_RECORD > section.end:
        msg = f"{count} cascading records don't fit in 0x{section.address:04x}"
        raise DecodeError(msg)
    records = []
    for index in range(count):
        raw = image.read(first + index * CASCADE_RECORD, CASCADE_RECORD)
        time = int.from_bytes(raw[2:4])
        presets = []
        for low, high in zip(raw[8::2], raw[9::2], strict=True):
            if low == BLANK:
                break
            presets.append((low + 1, high + 1))
        records.append(
            CascadeRecord(
                role=CASCADE_ROLES.get(raw[0], f"type 0x{raw[0]:02x}"),
                flags=raw[1],
                time_s=None if time == NO_POINTER else time,
                channel=raw[4],
                parent_channel=None if raw[5] == BLANK else raw[5],
                presets=presets,
                program=_program_at(image, int.from_bytes(raw[6:8]), section.end),
                raw=raw,
            )
        )
    return records


def _attempt(memory: DeviceMemory, what: str, read: Callable[[], object]) -> None:
    """Run `read`, noting a `DecodeError` instead of failing the whole device."""
    try:
        read()
    except DecodeError as err:
        memory.notes.append(f"{what}: {err}")


BUTTON_RECORD_BASE: Final = 13
"""Button n acts on channel record 13 + n (System Builder's proxy channel)."""
BUTTON_MIRROR_BASE: Final = 109
"""…and the same area and channel are kept in record 109 + n."""


def button_records(memory: Panel) -> dict[int, tuple[int, int]] | None:
    """Return each button's two channel records, or None if they don't pair.

    On every panel at the test site, button n's area and logical channel
    are in records 13 + n and 109 + n, and System Builder keeps both the
    same. Returns {button number: (record, mirror)} when that holds for
    every button, otherwise None (the layout isn't the one this knows).
    """
    records = {}
    channels = memory.channels
    for button in memory.buttons:
        record = BUTTON_RECORD_BASE + button.number
        mirror = BUTTON_MIRROR_BASE + button.number
        if mirror >= len(channels):
            return None
        first, second = channels[record], channels[mirror]
        if (first.area, first.channel) != (second.area, second.channel):
            return None
        records[button.number] = (record, mirror)
    return records


def _read_panel_temperature(
    image: Image, section: Section, channels: list[Channel]
) -> PanelTemperature:
    raw = image.read(section.address + 0x11, 6)
    record = (
        channels[TEMPERATURE_RECORD] if len(channels) > TEMPERATURE_RECORD else None
    )
    offset = image.u8(section.address + 3)
    return PanelTemperature(
        control=not raw[0] & TEMPERATURE_NO_CONTROL,
        broadcast=not raw[0] & TEMPERATURE_NO_BROADCAST,
        respond=None
        if record is None
        else not record.raw[CHANNEL_FLAGS_OFFSET] & NO_REQUESTS,
        offset_tenths=offset - 0x100 if offset & 0x80 else offset,
        flags=raw[0],
        min_trigger_s=int.from_bytes(raw[1:3]),
        max_trigger_s=int.from_bytes(raw[3:5]),
        delta_tenths=raw[5],
        raw=raw,
    )


def _decode_panel(image: Image, memory: Panel) -> None:
    sections = memory.sections
    if (proximity := sections.get(PANEL_PROXIMITY_SLOT)) is not None:

        def read_proximity() -> None:
            memory.proximity_timeout_s = image.u16(proximity.address + 0x16)

        _attempt(memory, "proximity", read_proximity)
    if (lightwash := sections.get(PANEL_LIGHTWASH_SLOT)) is not None:

        def read_lightwash() -> None:
            flags = image.u8(lightwash.address + 0x19)
            memory.lightwash = not flags & LIGHTWASH_DISABLED

        _attempt(memory, "lightwash", read_lightwash)
    if (temperature := sections.get(PANEL_TEMPERATURE_SLOT)) is not None:

        def read_temperature() -> None:
            memory.temperature = _read_panel_temperature(
                image, temperature, memory.channels
            )

        _attempt(memory, "temperature", read_temperature)
    if (section := sections.get(BUTTON_SLOT)) is not None:
        _attempt(
            memory,
            "buttons",
            lambda: memory.buttons.extend(_read_buttons(image, section, memory.text)),
        )
    if (indicators := sections.get(INDICATOR_SLOT)) is not None:
        _attempt(
            memory,
            "indicators",
            lambda: memory.indicators.extend(_read_indicators(image, indicators)),
        )
    _decode_tasks(image, memory, PANEL_TASK_SLOT)


def _decode_sensor(image: Image, memory: Sensor) -> None:
    if memory.channels:
        memory.motion_area = memory.channels[0].area
    if (settings := memory.sections.get(SENSOR_SETTINGS_SLOT)) is not None:
        memory.motion_led = bool(image.u8(settings.address + 3) & MOTION_LED_BIT)
        memory.no_motion_timeout_s = image.u16(settings.address + 8)
        memory.action_delay_s = image.u8(settings.address + 0x18)
        memory.resend_inhibit_s = image.u8(settings.address + 0x19)
        memory.presets = _read_sensor_presets(image, settings)
    if (light := memory.sections.get(LIGHT_DETECTOR_SLOT)) is not None:
        memory.light = _read_light_detector(image, light)
    if (ir := memory.sections.get(SENSOR_IR_SLOT)) is not None:
        memory.ir = _read_ir(image, ir)
    if (metrics := memory.sections.get(SENSOR_METRICS_SLOT)) is not None:
        memory.metrics = _read_metrics(image, metrics)
    if len(memory.channels) > DAY_RHYTHM_RECORDS[-1]:
        memory.day_rhythm_areas = [memory.channels[i].area for i in DAY_RHYTHM_RECORDS]
    _decode_tasks(image, memory, SENSOR_TASK_SLOT)


def _read_metrics(image: Image, section: Section) -> list[Metric]:
    metrics = []
    for index in range(image.u16(section.address + 0x12)):
        raw = image.read(section.address + 0x20 + METRIC_RECORD * index, METRIC_RECORD)
        metrics.append(
            Metric(
                type=int.from_bytes(raw[1:3]),
                detection_s=int.from_bytes(raw[3:5]),
                reporting_s=int.from_bytes(raw[5:7]),
                update_s=int.from_bytes(raw[7:9]),
                raw=raw,
            )
        )
    return metrics


def level_percent(level: int) -> int:
    """Return a level byte (0-254) as the rounded percent System Builder shows.

    0x4b shows as 30 % and 0x65 as 40 %.
    """
    return round(level * 100 / 0xFE)


def _read_ir(image: Image, section: Section) -> IRReceiver:
    """Read the IR section: flags at +3, settings from +0x13."""
    base = section.address

    def fade(offset: int) -> int:
        return int.from_bytes(image.read(base + offset, 3)) * FADE_UNIT_MS

    return IRReceiver(
        enabled=not image.u8(base + 3) & IR_DISABLED,
        preset_fade_ms=fade(0x13),
        switch_fade_ms=fade(0x19),
        ramp_fade_ms=fade(0x16),
        ramp_wait_ms=image.u8(base + 0x1C) * FADE_UNIT_MS,
        off_preset=image.u8(base + 0x20),
        ramp_down_level=image.u8(base + 0x21),
        rc5_group=image.u8(base + 0x12),
        raw=image.read(base, 0x22),
        temperature_midpoint_c=image.u8(base + 0x1D),
    )


def _program_at(image: Image, pointer: int, limit: int) -> list[Instruction] | None:
    return None if pointer == NO_POINTER else disassemble(image, pointer, limit)


def _read_sensor_presets(image: Image, settings: Section) -> list[SensorPreset]:
    """Read the per-preset motion table: a count at +0x12, records at +0x20."""
    count = image.u16(settings.address + 0x12)
    presets = []
    for index in range(count):
        raw = image.read(settings.address + 0x20 + 7 * index, 7)
        timeout = int.from_bytes(raw[1:3])
        presets.append(
            SensorPreset(
                preset=index + 1,
                enabled=not raw[0] & PRESET_DISABLED,
                flags=raw[0],
                timeout_s=None if timeout == NO_POINTER else timeout,
                on_motion=_program_at(image, int.from_bytes(raw[3:5]), settings.end),
                on_no_motion=_program_at(image, int.from_bytes(raw[5:7]), settings.end),
                raw=raw,
            )
        )
    return presets


CLOSED_LOOP_UNIT_MS: Final = 200
BAND_RECORD: Final = 6
CLOSED_LOOP_PRESET: Final = 16
DEAD_ZONE_UNIT_LUX: Final = 10
OFFSET_POSITIVE: Final = 0x20
"""Closed-loop flags bit 5 (second row) and 6 (third): the max row offset is
positive. Bit 5 seen in a System Builder change; bit 6 inferred."""
SWITCH_OFF_DENIED: Final = 0x02
SWITCH_ON_DENIED: Final = 0x04


def _read_light_detector(image: Image, section: Section) -> LightDetector:
    """Read the light section: reporting at +0x0A, and two sub-sections.

    The pointers at +0x12 and +0x14 lead to the closed-loop settings and the
    open-loop settings, whose band records (``LOW16 ACTIONS16 HIGH16``)
    start 0x10 after it.
    """
    base = section.address
    closed = image.u16(base + 0x12)
    open_loop = image.u16(base + 0x14)
    count = image.u16(open_loop + 1)
    bands = []
    for index in range(count):
        record = open_loop + 0x10 + BAND_RECORD * index
        pointer = image.u16(record + 2)
        bands.append(
            LightBand(
                number=index,
                low_lux=image.u16(record),
                high_lux=image.u16(record + 4),
                actions=_program_at(image, pointer, section.end),
            )
        )
    flags = image.u8(closed)
    curve = image.u8(closed + 0x0D)
    rows = image.u8(closed + 0x0C)
    offset_rows = [
        OffsetRow(
            enabled=bool(rows & 1 << n),
            zero_level=image.u8(closed + 8 + n),
            max_offset=image.u8(closed + 0x0A + n)
            * (1 if flags & (OFFSET_POSITIVE << n) else -1),
        )
        for n in range(2)
    ]
    presets = []
    for index in range(image.u16(closed + 1)):
        raw = image.read(closed + 0x10 + CLOSED_LOOP_PRESET * index, CLOSED_LOOP_PRESET)
        presets.append(
            ClosedLoopPreset(
                preset=index + 1,
                enabled=not raw[0] & 0x01,
                override_preset_level=not raw[0] & 0x02,
                switch_off_allowed=not raw[1] & SWITCH_OFF_DENIED,
                switch_on_allowed=not raw[1] & SWITCH_ON_DENIED,
                max_level=raw[2],
                min_level=raw[3],
                target_lux=int.from_bytes(raw[8:10]),
                switch_off_lux=int.from_bytes(raw[10:12]),
                switch_on_lux=int.from_bytes(raw[12:14]),
                raw=raw,
            )
        )
    return LightDetector(
        reporting=not image.u8(base + 3) & 0x02,
        measurement=not image.u8(base + 4) & 0x01,
        control=not flags & 0x01,
        presets_wraparound=bool(flags & 0x02),
        proceed_if_level_unknown=bool(flags & 0x10),
        load_shedding=bool(flags & 0x80),
        dead_zone_lux=image.u8(closed + 5) * DEAD_ZONE_UNIT_LUX,
        day_rhythm_curve=None if curve == BLANK else curve + 1,
        offset_rows=offset_rows,
        closed_loop_presets=presets,
        reporting_min_s=image.u8(base + 0x0A),
        reporting_max_s=image.u8(base + 0x0B),
        reporting_delta_lux=image.u16(base + 0x0C),
        closed_loop_update_ms=image.u8(closed + 3) * CLOSED_LOOP_UNIT_MS,
        switch_off_delay_min=image.u8(closed + 4),
        decrement_steps=image.u8(closed + 6),
        increment_steps=image.u8(closed + 7),
        open_loop_enabled=not image.u8(open_loop) & 1,
        open_loop_update_ms=image.u16(open_loop + 3),
        bands=bands,
    )


def _read_settings(image: Image, memory: DeviceMemory) -> DeviceSettings | None:
    section = memory.sections.get(DEVICE_SETTINGS_SLOT)
    if section is None or section.size != DEVICE_SETTINGS_SIZE:
        return None
    base = section.address
    delay = int.from_bytes(image.read(base + 0x0A, 3))
    channels = memory.sections.get(CHANNEL_SLOT)
    startup = memory.sections.get(STARTUP_SLOT)
    has_startup = startup is not None and isinstance(memory, (Panel, Sensor))
    return DeviceSettings(
        start_delay_ms=None if delay == 0xFFFFFF else delay * FADE_UNIT_MS,
        area_zero_transmit=bool(image.u8(base + 0x20) & AREA_ZERO_TRANSMIT),
        default_dynet2=not image.u8(base + 0x11) & DYNET1_DEFAULT,
        area_link=None
        if channels is None
        else bool(image.u8(channels.address + 3) & AREA_LINK),
        startup_preset=image.u16(startup.address + 4)
        if has_startup and startup is not None
        else None,
    )


def _decode_sensor_safely(image: Image, memory: Sensor) -> None:
    _attempt(memory, "sensor settings", lambda: _decode_sensor(image, memory))


def _output_settings(
    image: Image, section: Section | None, index: int
) -> dict[str, object]:
    """Read output `index`'s settings record, if the section has one."""
    if section is None or index >= image.u16(section.address + 0x12):
        return {}
    raw = image.read(section.address + 0x20 + OUTPUT_RECORD * index, OUTPUT_RECORD)
    pointer = int.from_bytes(raw[8:10])
    name = None
    if pointer != NO_POINTER and pointer < len(image):
        text = image.data[pointer : image.data.find(b"\x00", pointer)]
        name = text.decode("latin-1")
    return {
        "name": name,
        "switching": not raw[0] & 0x01,
        "min_level": raw[2],
        "max_level": raw[3],
        "on_delay_s": int.from_bytes(raw[4:6]),
        "off_delay_s": int.from_bytes(raw[6:8]),
        "raw": raw,
    }


def _decode_relay_controller(image: Image, memory: RelayController) -> None:
    count = OUTPUTS_BY_MODEL.get(memory.header.model_id)
    if count is None:
        memory.notes.append(
            f"outputs: unknown output count for model {memory.header.model_id}"
        )
        return
    section = memory.sections.get(RELAY_OUTPUT_SLOT)
    for channel in memory.channels[:count]:
        memory.outputs.append(
            Output(
                number=channel.index + 1,
                channel=channel,
                area_name=memory.text.get(f"A{channel.area}"),
                **_output_settings(image, section, channel.index),  # type: ignore[arg-type]
            )
        )


def _decode_gateway(image: Image, memory: Gateway) -> None:
    _decode_tasks(image, memory, GATEWAY_TASK_SLOT)


def _decode_tasks(image: Image, memory: Panel | Sensor | Gateway, slot: int) -> None:
    """Read the tasks and listeners in the task section at `slot`, if any."""
    if (tasks := memory.sections.get(slot)) is None:
        return
    _attempt(
        memory,
        "tasks",
        lambda: memory.tasks.extend(_read_tasks(image, tasks, memory.text)),
    )
    _attempt(
        memory,
        "listeners",
        lambda: memory.listeners.extend(_read_listeners(image, tasks)),
    )


CASCADING_SLOTS.update({Panel: PANEL_CASCADING_SLOT, Sensor: SENSOR_CASCADING_SLOT})

_KINDS: Final[dict[int, type[DeviceMemory]]] = {
    PANEL: Panel,
    SENSOR: Sensor,
    RELAY_CONTROLLER: RelayController,
    GATEWAY: Gateway,
}


def decode(image: Image) -> DeviceMemory:
    """Decode a device's memory. Raises `DecodeError` only for a bad header."""
    header = read_header(image)
    kind = _KINDS.get(header.device_code, Unsupported)
    memory = kind(header=header, stamp=read_stamp(image), size=len(image))
    if isinstance(memory, Unsupported):
        memory.notes.append(
            f"layout of device code 0x{header.device_code:02x} isn't known"
        )
        return memory
    memory.sections = read_directory(image)
    _attempt(memory, "text", lambda: _read_text(image, memory))
    _read_persistent(image, memory)
    if (channels := memory.sections.get(CHANNEL_SLOT)) is not None and not isinstance(
        memory, Gateway
    ):
        _attempt(
            memory,
            "channels",
            lambda: memory.channels.extend(_read_channels(image, channels)),
        )
    slot = CASCADING_SLOTS.get(kind)
    if slot is not None and (cascading := memory.sections.get(slot)) is not None:
        _attempt(
            memory,
            "area cascading",
            lambda: memory.cascading.extend(_read_cascading(image, cascading)),
        )
    if not isinstance(memory, Gateway):

        def read_settings() -> None:
            memory.settings = _read_settings(image, memory)

        _attempt(memory, "settings", read_settings)
    match memory:
        case Panel():
            _decode_panel(image, memory)
        case Sensor():
            _decode_sensor_safely(image, memory)
        case RelayController():
            _decode_relay_controller(image, memory)
        case Gateway():
            _decode_gateway(image, memory)
        case _:
            raise AssertionError(memory)  # Unsupported returned earlier
    return memory
