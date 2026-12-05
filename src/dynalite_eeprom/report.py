"""Render decoded memory as text for people, or as JSON-ready data."""

from __future__ import annotations

import dataclasses
from datetime import datetime
from typing import TYPE_CHECKING, Final

from .devices import (
    PANIC_PRESET,
    PREVIOUS_PRESET,
    Channel,
    DeviceMemory,
    DeviceSettings,
    Gateway,
    LightDetector,
    Listener,
    Panel,
    PanelTemperature,
    RelayController,
    Sensor,
    Task,
    level_percent,
)
from .program import (
    Branch,
    Copy,
    Delay,
    End,
    Instruction,
    Jump,
    Op,
    Operand,
    PresetToArea,
    RampToLevel,
    RecallPreset,
    RunLocalTask,
    SendPacket,
    StopFade,
    TaskControl,
    Unknown,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

FULL_LEVEL: Final = 0xFE
_PACKET_PRESET_OPCODES: Final = {0x00: 1, 0x01: 2, 0x02: 3, 0x03: 4, 0x0A: 5, 0x0B: 6}
_PACKET_PRESET_OPCODES.update({0x0C: 7, 0x0D: 8})
_AREA_COMMANDS: Final = {
    # System Builder's task commands, from what they compiled to.
    0x04: "Off",
    0x05: "Down",
    0x06: "Up",
    0x0F: "ResetPreset",
    0x17: "Panic",
    0x18: "UnPanic",
    0x63: "request preset",
    0x64: "PresetOffset",
    0x66: "SaveCurrentPreset",
    0x67: "RestoreSavedPreset",
}
_FADED_COMMANDS: Final = frozenset({0x04, 0x05, 0x06, 0x0F, 0x17, 0x18})
_FADE_SCALES: Final = {0x71: 100, 0x72: 1000, 0x73: 60_000}
"""Fade channel to level: the fade unit, in ms, of each opcode."""
_SUSPEND_RESUME: Final = {0x11: "PE", 0x31: "Occupancy"}


def _seconds(ms: int) -> str:
    return f"{ms / 1000:g} s"


def _target(channels: Sequence[Channel], number: int) -> str:
    if 0 <= number < len(channels):
        channel = channels[number]
        what = "all channels" if channel.channel == 0 else f"channel {channel.channel}"
        return f"area {channel.area} {what}"
    return f"logical channel {number}"


def _operand(operand: Operand, channels: Sequence[Channel]) -> str:
    match operand.mode:
        case "immediate":
            return f"#{operand.value}"
        case "memory":
            return f"~{operand.value}"
        case "persistent":
            return f"${operand.value}"
        case "message":
            return f"@{operand.value}"
    channel = operand.channel if operand.channel is not None else -1
    return f"port 0x{operand.value:02x} of {_target(channels, channel)}"


def _packet(packet: bytes) -> str:
    """Describe the DyNet packets tasks send, where the form is plain."""
    text = packet.hex(" ")
    sync, area, data1, opcode, data2, bank, join = packet
    if sync == 0x1C and opcode in _FADE_SCALES:
        # data1 is the channel minus one (0xFF = all), data2 the level
        # (inverted), bank the fade in the opcode's unit.
        target = "all channels" if data1 == 0xFF else f"channel {data1 + 1}"
        percent = round((0xFF - data2) * 100 / 0xFE)
        fade = bank * _FADE_SCALES[opcode]
        return (
            f"{text}  (area {area} {target}: {percent}%, "
            f"fade {_seconds(fade)}, join 0x{join:02x})"
        )
    if sync == 0x1C and 0x80 <= opcode <= 0x83:
        # data1 is the level, inverted (0xFF = 0 %, 0x01 = 100 %); data2 is
        # the bank of four channels, offset by one (0xFF = channels 1-4).
        channel = ((data2 + 1) & 0xFF) * 4 + (opcode - 0x80) + 1
        percent = round((0xFF - data1) * 100 / 0xFE)
        return (
            f"{text}  (area {area} channel {channel}: {percent}%, "
            f"fade {_seconds(bank * 20)}, join 0x{join:02x})"
        )
    if sync == 0x1C and opcode in _SUSPEND_RESUME:
        action = "Resume" if bank else "Suspend"
        return f"{text}  (area {area}: {_SUSPEND_RESUME[opcode]}{action})"
    if sync == 0x1C and opcode in _AREA_COMMANDS:
        faded = opcode in _FADED_COMMANDS
        fade_text = f", fade {_seconds(data1 * 20)}" if faded else ""
        return f"{text}  (area {area}: {_AREA_COMMANDS[opcode]}{fade_text})"
    if sync == 0x1C and opcode in _PACKET_PRESET_OPCODES:
        preset = _PACKET_PRESET_OPCODES[opcode] + 8 * bank
        fade = (data1 + (data2 << 8)) * 20
        return (
            f"{text}  (area {area}: preset {preset}, fade {_seconds(fade)}, "
            f"join 0x{join:02x})"
        )
    return text


def _describe_channel_op(
    instruction: Instruction, channels: Sequence[Channel]
) -> str | None:
    """Describe the instructions that act on the device's logical channels."""
    match instruction:
        case RecallPreset(join=join, channel=channel, preset=preset, fade_ms=fade):
            return (
                f"recall preset {preset} on {_target(channels, channel)}, "
                f"fade {_seconds(fade)}, join 0x{join:02x}"
            )
        case RampToLevel(join=join, channel=channel, level=level, time_ms=time):
            percent = round(level * 100 / FULL_LEVEL)
            return (
                f"ramp {_target(channels, channel)} to {percent}% "
                f"over {_seconds(time)}, join 0x{join:02x}"
            )
        case PresetToArea(join=join, area=area, preset=preset, fade_ms=fade):
            return (
                f"recall preset {preset} on area {area} (preset to area), "
                f"fade {_seconds(fade)}, join 0x{join:02x}"
            )
        case StopFade(join=join, channel=channel):
            return f"stop fade on {_target(channels, channel)}, join 0x{join:02x}"
    return None


def _describe_control(instruction: Instruction) -> str | None:
    """Describe flow and task control."""
    match instruction:
        case Branch(mnemonic=mnemonic, target=target):
            return f"{mnemonic} 0x{target:04x}"
        case Jump(target=target):
            return f"Jump 0x{target:04x}"
        case RunLocalTask(task=task):
            return f"run local task {task + 1}"
        case TaskControl(mnemonic=mnemonic, tasks=tasks):
            return f"{mnemonic} {', '.join(str(t) for t in tasks) or 'none'}"
    return None


def describe(  # noqa: PLR0911 - one return per kind of instruction
    instruction: Instruction, channels: Sequence[Channel] = ()
) -> str:
    """Describe one instruction, resolving channel numbers through `channels`."""
    text = _describe_channel_op(instruction, channels) or _describe_control(instruction)
    if text is not None:
        return text
    match instruction:
        case End():
            return "end"
        case Delay(ms=ms):
            return f"delay {_seconds(ms)}"
        case Op(mnemonic=mnemonic, operand=None):
            return mnemonic
        case Op(mnemonic=mnemonic, operand=Operand() as operand):
            return f"{mnemonic} {_operand(operand, channels)}"
        case Copy(source=source, destination=destination, count=count):
            return (
                f"Copy {_operand(source, channels)}, "
                f"{_operand(destination, channels)}, {count}"
            )
        case SendPacket(packet=packet):
            return f"send {_packet(packet)}"
        case Unknown(raw=raw):
            return f"unknown: {raw.hex(' ')}"
    raise AssertionError(instruction)  # pragma: no cover


def _program(
    program: Sequence[Instruction], channels: Sequence[Channel], indent: str
) -> list[str]:
    return [f"{indent}0x{i.address:04x}  {describe(i, channels)}" for i in program]


def _listeners(listeners: Sequence[Listener]) -> list[str]:
    lines = []
    if listeners:
        lines.append("listeners:")
    for listener in listeners:
        if listener.kind == "start text":
            pattern = f"text pattern, raw {listener.raw.hex(' ')}"
        else:
            pattern = " ".join(
                "x" if byte is None else f"{byte:02x}" for byte in listener.matches
            )
            pattern += f"  ({_packet_pattern(listener)})"
        lines.append(f"  {listener.kind} task {listener.task} on {pattern}")
    return lines


def _packet_pattern(listener: Listener) -> str:
    """Describe a pattern as a packet, wildcards and all, where it's plain."""
    match = listener.matches
    if match[0] == 0x1C and match[1] is not None and match[3] in _PACKET_PRESET_OPCODES:
        bank = match[5] or 0
        preset = _PACKET_PRESET_OPCODES[match[3]] + 8 * bank
        join = "any join" if match[6] is None else f"join 0x{match[6]:02x}"
        return f"area {match[1]} preset {preset}, {join}"
    return "packet pattern"


def _tasks(tasks: Sequence[Task], channels: Sequence[Channel]) -> list[str]:
    lines = []
    if tasks:
        lines.append("tasks:")
    for task in tasks:
        name = f" ({task.name})" if task.name else ""
        lines.append(f"  task {task.number}{name}")
        lines.extend(_program(task.program, channels, "    "))
    return lines


def _temperature(temperature: PanelTemperature) -> str:
    state = "on" if temperature.broadcast else "off"
    if not temperature.control:
        state += ", control disabled"
    if temperature.respond is False:
        state += ", not answering requests"
    if temperature.offset_tenths:
        state += f", offset {temperature.offset_tenths / 10:+g} °C"
    return (
        f"temperature: broadcast {state}, every {temperature.min_trigger_s}-"
        f"{temperature.max_trigger_s} s on a change of "
        f"{temperature.delta_tenths / 10:g} °C (flags 0x{temperature.flags:02x})"
    )


def _panel(memory: Panel) -> list[str]:
    lines = []
    for button in memory.buttons:
        label = f" ({button.label})" if button.label else ""
        lines.append(f"button {button.number}{label}:")
        if not button.events:
            lines.append("  no programs")
        for event in button.events:
            lines.append(f"  on {event.name}:")
            lines.extend(_program(event.program, memory.channels, "    "))
    for indicator in memory.indicators:
        preset = f", preset {indicator.preset}" if indicator.preset else ""
        flags = "" if indicator.led else ", LED disabled"
        flags += "" if indicator.lights else ", never lights"
        lines.append(
            f"indicator {indicator.number}: mode 0x{indicator.mode:02x}{preset}{flags}"
        )
    if memory.lightwash is not None:
        lines.append(f"lightwash: {'on' if memory.lightwash else 'off'}")
    if memory.proximity_timeout_s is not None:
        lines.append(f"proximity timeout: {memory.proximity_timeout_s} s")
    if (temperature := memory.temperature) is not None:
        lines.append(_temperature(temperature))
    return lines + _tasks(memory.tasks, memory.channels) + _listeners(memory.listeners)


def _sensor(memory: Sensor) -> list[str]:
    led = {True: "on", False: "off", None: "unknown"}[memory.motion_led]
    lines = [
        f"motion area: {memory.motion_area}",
        f"no-motion timeout: {memory.no_motion_timeout_s} s",
        f"action delay: {memory.action_delay_s} s",
        f"resend inhibit: {memory.resend_inhibit_s} s",
        f"motion LED: {led}",
    ]
    lines.extend(
        f"metric: {m.name}, detection {m.detection_s} s, reporting every "
        f"{m.reporting_s} s"
        for m in memory.metrics
    )
    if memory.ir is not None:
        ir = memory.ir
        lines.append(
            f"IR: {'enabled' if ir.enabled else 'disabled'}, fades "
            f"{_seconds(ir.preset_fade_ms)} preset / {_seconds(ir.switch_fade_ms)} "
            f"switch / {_seconds(ir.ramp_fade_ms)} ramp, ramp wait "
            f"{_seconds(ir.ramp_wait_ms)}, off preset {ir.off_preset}, ramp down to "
            f"{level_percent(ir.ramp_down_level)} %"
        )
    if memory.day_rhythm_areas:
        areas = ", ".join(map(str, memory.day_rhythm_areas))
        lines.append(f"day rhythm areas: {areas}")
    if memory.light is not None:
        lines += _light(memory.light, memory.channels)
    for preset in memory.presets:
        if preset.blank:
            lines.append(f"preset {preset.preset}: disabled")
            continue
        timeout = "global" if preset.timeout_s is None else f"{preset.timeout_s} s"
        state = "" if preset.enabled else " (actions disabled)"
        lines.append(
            f"preset {preset.preset}: flags 0x{preset.flags:02x}, timeout {timeout}"
            f"{state}"
        )
        for name, program in (
            ("on motion", preset.on_motion),
            ("on no motion", preset.on_no_motion),
        ):
            if program is None:
                lines.append(f"  {name}: no action")
                continue
            lines.append(f"  {name}:")
            lines.extend(_program(program, memory.channels, "    "))
    return lines


def _light(light: LightDetector, channels: Sequence[Channel]) -> list[str]:
    reporting = (
        f"light reporting: every {light.reporting_min_s}-{light.reporting_max_s} s,"
        f" on a change of {light.reporting_delta_lux} lux"
    )
    closed = (
        f"closed loop: update every {_seconds(light.closed_loop_update_ms)}, "
        f"switch off after {light.switch_off_delay_min} min of daylight, "
        f"steps down {light.decrement_steps} / up {light.increment_steps}"
    )
    state = "enabled" if light.open_loop_enabled else "disabled"
    opened = (
        f"open loop: {state}, update every {_seconds(light.open_loop_update_ms)}, "
        f"{len(light.bands)} band(s)"
    )
    lines = [reporting, closed, opened]
    for band in light.bands:
        lines.append(f"  band {band.number}: {band.low_lux}-{band.high_lux} lux")
        lines.extend(_program(band.actions or [], channels, "    "))
    return lines


def _relay_controller(memory: RelayController) -> list[str]:
    lines = []
    for output in memory.outputs:
        area_name = f" ({output.area_name})" if output.area_name else ""
        target = _target(memory.channels, output.channel.index)
        lines.append(f"output {output.number}: {target}{area_name}")
    return lines


def _cascading(memory: DeviceMemory) -> list[str]:
    lines = []
    for record in memory.cascading:
        presets = record.presets_text
        where = _target(memory.channels, record.channel)
        if record.role == "child":
            parent = (
                "?"
                if record.parent_channel is None
                else _target(memory.channels, record.parent_channel)
            )
            lines.append(
                f"area cascading child: {where}, occupied at presets {presets}, "
                f"heartbeat every {record.time_s} s to parent {parent}"
            )
            continue
        after = "" if record.time_s is None else f" after {record.time_s} s"
        lines.append(
            f"area cascading {record.role}: {where} at presets {presets}{after}:"
        )
        lines.extend(_program(record.program or [], memory.channels, "  "))
    return lines


def startup_preset_text(value: int) -> str:
    """Return a start-up preset as System Builder names it."""
    return {PREVIOUS_PRESET: "previous", PANIC_PRESET: "panic"}.get(value, str(value))


def _settings(settings: DeviceSettings) -> list[str]:
    lines = []
    if settings.startup_preset is not None:
        lines.append(f"start-up preset: {startup_preset_text(settings.startup_preset)}")
    if settings.start_delay_ms is not None:
        lines.append(f"start delay: {_seconds(settings.start_delay_ms)}")
    comms = [
        f"area zero transmit {'on' if settings.area_zero_transmit else 'off'}",
        f"default to DyNet2 {'on' if settings.default_dynet2 else 'off'}",
    ]
    if settings.area_link is not None:
        comms.append(
            f"area link for optional opcodes {'on' if settings.area_link else 'off'}"
        )
    lines.append(f"comms: {', '.join(comms)}")
    return lines


def render(memory: DeviceMemory) -> str:
    """Describe decoded memory for people."""
    header = memory.header
    name = f" {memory.name!r}" if memory.name else ""
    stamp = (
        memory.stamp.strftime("%Y-%m-%d %H:%M:%S UTC") if memory.stamp else "no stamp"
    )
    lines = [
        (
            f"device 0x{header.device_code:02x} box {header.box}{name}: "
            f"model {header.model_id}, firmware {header.firmware}, "
            f"PCB {header.pcb}, {memory.size // 1024} KiB read"
        ),
        f"programmed: {stamp}",
    ]
    if memory.settings is not None:
        lines += _settings(memory.settings)
    match memory:
        case Panel():
            lines += _panel(memory)
        case Sensor():
            lines += _sensor(memory)
            lines += _tasks(memory.tasks, memory.channels) + _listeners(
                memory.listeners
            )
        case RelayController():
            lines += _relay_controller(memory)
        case Gateway():
            lines += _tasks(memory.tasks, memory.channels) + _listeners(
                memory.listeners
            )
    lines += _cascading(memory)
    for index, value in sorted(memory.persistent.items()):
        named = memory.persistent_names.get(index)
        lines.append(f"${index} = 0x{value:02x}" + (f" ({named})" if named else ""))
    for address, size in memory.other_text_sections:
        lines.append(f"text sub-section at 0x{address:04x}, {size} bytes: not shown")
    lines.extend(f"note: {note}" for note in memory.notes)
    return "\n".join(lines)


def to_data(value: object) -> object:
    """Turn decoded memory into JSON-ready data: bytes become hex strings."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        data: dict[str, object] = {"type": type(value).__name__}
        for item in dataclasses.fields(value):
            if item.name == "sections":
                continue
            data[item.name] = to_data(getattr(value, item.name))
        return data
    if isinstance(value, bytes):
        return value.hex(" ")
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): to_data(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_data(v) for v in value]
    return value
