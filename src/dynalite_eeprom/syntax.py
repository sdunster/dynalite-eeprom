"""Programs as text: format disassembled programs, assemble text back to bytes.

The text follows System Builder's task language where it has a form for an
instruction, and the assembler gives back exactly the bytes the formatter
was given, so formatting is lossless:

- ``Null`` ends a program; ``Delay(1.5)`` waits, in seconds.
- ``Preset(A=19, P=3, F=1.5)`` is the preset packet System Builder compiles
  ``Preset()`` to (``J=`` only when the join isn't 0xFF). Other packets are
  ``DyNet(0x1c, 0x13, 0x80, 0x81, 0xff, 0x23, 0xff)``, its seven bytes.
- Accumulator instructions as in System Builder: ``LDA #7``, ``STA ~2``,
  ``CMP $10``, ``SUB @2``, ``INC``, ``Yield()``, ``Copy @0,~0,7``.
- Branches name a label: ``BNE off`` … ``off: Null``; ``Jump(off)``.
  A target outside the program is written as an address, ``BNE 0x21e5``.
- ``StartTask(1,3)``, ``PauseTask(2)``, ``CancelTask(4)``.

Button programs act on the device's logical channels, which System Builder
sets up through button functions rather than text, so these forms are this
package's own (``LC`` is the logical channel record, from 0):

- ``RecallPreset(LC=15, P=1, F=0)``: recall a preset, fade in seconds.
- ``RampToLevel(LC=14, L=100%, T=5)``: ramp to a level over T seconds.
  The level is a percentage where that's exact, otherwise raw (``L=0x19``).
- ``StopFade(LC=14)``.
- ``PresetToArea(A=93, P=1, F=0)``: System Builder's "Preset To Area" action,
  which names the area itself (fade in 10 ms steps).
- ``LDA ^26[LC15]`` reads port 26 of logical channel 15 (System Builder's
  port numbering; 26 is the target output level).
- ``RunLocalTask(1)`` runs the device's task 1.

``Raw(ab ff 00 …)`` holds bytes the disassembler doesn't understand. Text
after ``//`` is a comment.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

from .program import (
    BRANCHES,
    CODE_ADDRESS,
    COPY,
    DELAY_UNIT_MS,
    JUMP,
    LITERAL,
    LOGICAL_PACKET,
    MEMORY,
    MESSAGE,
    OPERAND_OPS,
    PACKET_LENGTH,
    PERSISTENT,
    PLAIN_OPS,
    PORT,
    TASK_OPS,
    TIME_UNIT_MS,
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
    from collections.abc import Callable, Sequence

    from .devices import Channel
    from .site import AreaNames

FULL_LEVEL: Final = 0xFE
JOIN_ALL: Final = 0xFF
PRESET_FADE_UNIT_MS: Final = 20
"""Fades in preset packets count in this many ms."""
PRESET_OPCODES: Final = (0x00, 0x01, 0x02, 0x03, 0x0A, 0x0B, 0x0C, 0x0D)
"""The preset packet opcodes for presets 1-8 of a bank."""
PRESETS_PER_BANK: Final = 8
LOCAL_TASK: Final = 0x16
RECALL: Final = 0x1D
RAMP: Final = 0x1F
STOP: Final = 0x21
PRESET_TO_AREA: Final = 0xAB
DELAY: Final = 0x04
END: Final = 0x00

_OP_CODES: Final = {name: code for code, name in OPERAND_OPS.items()}
_PLAIN_CODES: Final = {name: code for code, name in PLAIN_OPS.items()}
_BRANCH_CODES: Final = {name: code for code, name in BRANCHES.items()}
_TASK_CODES: Final = {name: code for code, name in TASK_OPS.items()}
_PLAIN_WITH_PARENS: Final = frozenset({"Yield"})
"""Plain instructions System Builder writes with ``()``."""


class ProgramSyntaxError(ValueError):
    """Program text that can't be assembled."""


# Formatting.


def _seconds(ms: int) -> str:
    return f"{ms / 1000:g}"


def _join(join: int) -> str:
    return "" if join == JOIN_ALL else f", J=0x{join:02x}"


def format_level(level: int) -> str:
    """Format a 0-0xFE level as a percentage where exact, otherwise raw hex."""
    percent = round(level * 100 / FULL_LEVEL)
    if round(percent * FULL_LEVEL / 100) == level:
        return f"{percent}%"
    return f"0x{level:02x}"


def _named(names: AreaNames | None, area: int, preset: int | None = None) -> str:
    """Return the area's name (and the preset's) from the site's names, if known."""
    found = None if names is None else names.get(area)
    if found is None:
        return ""
    preset_name = None if preset is None else found.presets.get(preset)
    return f" {found.name}" + (f": {preset_name}" if preset_name else "")


def _area_comment(
    channels: Sequence[Channel],
    index: int,
    names: AreaNames | None = None,
    preset: int | None = None,
) -> str:
    if not 0 <= index < len(channels):
        return ""
    channel = channels[index]
    what = "" if channel.channel == 0 else f" channel {channel.channel}"
    return f"  // area {channel.area}{what}{_named(names, channel.area, preset)}"


def _format_operand(operand: Operand) -> str:
    match operand.mode:
        case "immediate":
            return f"#{operand.value}"
        case "memory":
            return f"~{operand.value}"
        case "persistent":
            return f"${operand.value}"
        case "message":
            return f"@{operand.value}"
    return f"^{operand.value}[LC{operand.channel}]"


def _preset_packet(packet: bytes) -> tuple[str, int, int] | None:
    """Format a preset packet as ``Preset()`` (with its area and preset).

    None if it isn't one.
    """
    sync, area, fade_low, opcode, fade_high, bank, join = packet
    if sync != LOGICAL_PACKET or opcode not in PRESET_OPCODES:
        return None
    preset = bank * PRESETS_PER_BANK + PRESET_OPCODES.index(opcode) + 1
    fade = (fade_low | fade_high << 8) * PRESET_FADE_UNIT_MS
    text = f"Preset(A={area}, P={preset}, F={_seconds(fade)}{_join(join)})"
    return text, area, preset


def _format_channel_op(
    instruction: Instruction, channels: Sequence[Channel], names: AreaNames | None
) -> str | None:
    match instruction:
        case RecallPreset(join=join, channel=lc, preset=preset, fade_ms=fade):
            text = f"RecallPreset(LC={lc}, P={preset}, F={_seconds(fade)}{_join(join)})"
            return text + _area_comment(channels, lc, names, preset)
        case RampToLevel(join=join, channel=lc, level=level, time_ms=time):
            text = (
                f"RampToLevel(LC={lc}, L={format_level(level)}, T={_seconds(time)}"
                f"{_join(join)})"
            )
        case StopFade(join=join, channel=lc):
            text = f"StopFade(LC={lc}{_join(join)})"
        case PresetToArea(join=join, area=area, preset=preset, fade_ms=fade):
            text = (
                f"PresetToArea(A={area}, P={preset}, F={_seconds(fade)}{_join(join)})"
            )
            return text + _packet_comment(names, area, preset)
        case _:
            return None
    return text + _area_comment(channels, lc, names)


def _format_control(  # noqa: PLR0911 - one return per kind of instruction
    instruction: Instruction, label: Callable[[int], str]
) -> str | None:
    """Format flow and task control, or return None for another kind."""
    match instruction:
        case End():
            return "Null"
        case Delay(ms=ms):
            return f"Delay({_seconds(ms)})"
        case Branch(mnemonic=mnemonic, target=target):
            return f"{mnemonic} {label(target)}"
        case Jump(target=target):
            return f"Jump({label(target)})"
        case TaskControl(mnemonic=mnemonic, tasks=tasks):
            return f"{mnemonic}({','.join(str(t) for t in tasks)})"
        case RunLocalTask(task=task):
            return f"RunLocalTask({task + 1})"
    return None


def _packet_comment(names: AreaNames | None, area: int, preset: int) -> str:
    """Name a preset sent to an area, when the site's names know it."""
    named = _named(names, area, preset)
    return f"  // area {area}{named}" if named else ""


def _format_data(
    instruction: Instruction, channels: Sequence[Channel], names: AreaNames | None
) -> str:
    """Format packets, accumulator instructions, copies and unknown bytes."""
    match instruction:
        case SendPacket(packet=packet):
            if (preset := _preset_packet(packet)) is not None:
                text, area, number = preset
                return text + _packet_comment(names, area, number)
            return f"DyNet({', '.join(f'0x{b:02x}' for b in packet)})"
        case Op(mnemonic=mnemonic, operand=None):
            return f"{mnemonic}()" if mnemonic in _PLAIN_WITH_PARENS else mnemonic
        case Op(mnemonic=mnemonic, operand=Operand() as operand):
            comment = ""
            if operand.mode == "port" and operand.channel is not None:
                comment = _area_comment(channels, operand.channel, names)
            return f"{mnemonic} {_format_operand(operand)}{comment}"
        case Copy(source=source, destination=destination, count=count):
            return (
                f"Copy {_format_operand(source)},{_format_operand(destination)},{count}"
            )
        case Unknown(raw=raw):
            return f"Raw({raw.hex(' ')})"
    raise AssertionError(instruction)  # pragma: no cover


def _format_one(
    instruction: Instruction,
    channels: Sequence[Channel],
    label: Callable[[int], str],
    names: AreaNames | None,
) -> str:
    return (
        _format_channel_op(instruction, channels, names)
        or _format_control(instruction, label)
        or _format_data(instruction, channels, names)
    )


def format_program(
    program: Sequence[Instruction],
    channels: Sequence[Channel] = (),
    names: AreaNames | None = None,
) -> list[str]:
    """Format a disassembled program as text, one line per instruction.

    Branch targets inside the program get labels (``L1``, ``L2``, … in
    address order); others are written as addresses. A comment after a
    channel instruction names the area its logical channel acts on. With
    the site's area `names`, comments also give the area's name (and the
    preset's), and presets sent to an area get one too.
    """
    starts = {instruction.address for instruction in program}
    targets = sorted(
        {
            i.target
            for i in program
            if isinstance(i, (Branch, Jump)) and i.target in starts
        }
    )
    labels = {target: f"L{number}" for number, target in enumerate(targets, 1)}

    def label(target: int) -> str:
        return labels.get(target, f"0x{target:04x}")

    lines = []
    for instruction in program:
        text = _format_one(instruction, channels, label, names)
        prefix = (
            f"{labels[instruction.address]}: " if instruction.address in labels else ""
        )
        lines.append(prefix + text)
    return lines


# Assembling.

_LABEL: Final = re.compile(r"[A-Za-z_]\w*")
_CALL: Final = re.compile(r"^(?P<name>[A-Za-z]\w*)\((?P<args>.*)\)$")
_INSTRUCTION: Final = re.compile(r"^(?P<name>[A-Za-z]+)(?:\s+(?P<operand>.+))?$")
_PORT: Final = re.compile(r"^\^(?P<port>\d+)\[LC(?P<lc>\d+)\]$")


def _int(text: str, what: str) -> int:
    try:
        return int(text.strip(), 0)
    except ValueError:
        msg = f"{what}: expected a number, got {text.strip()!r}"
        raise ProgramSyntaxError(msg) from None


def _units(text: str, unit_ms: int, what: str) -> int:
    """Seconds as a count of `unit_ms` units, which must come out whole."""
    try:
        ms = float(text) * 1000
    except ValueError:
        msg = f"{what}: expected seconds, got {text.strip()!r}"
        raise ProgramSyntaxError(msg) from None
    units = round(ms / unit_ms)
    if abs(units * unit_ms - ms) > 1e-6:
        msg = f"{what}: {text.strip()} s isn't a whole number of {unit_ms} ms steps"
        raise ProgramSyntaxError(msg)
    return units


def _fits(value: int, width: int, what: str) -> bytes:
    if not 0 <= value < 1 << (8 * width):
        msg = f"{what}: {value} doesn't fit in {width} byte(s)"
        raise ProgramSyntaxError(msg)
    return value.to_bytes(width)


def _keywords(args: str, required: set[str], optional: set[str]) -> dict[str, str]:
    found: dict[str, str] = {}
    for part in (p.strip() for p in args.split(",")):
        key, equals, value = part.partition("=")
        key = key.strip()
        if not equals or key not in required | optional or key in found:
            msg = f"unexpected argument {part!r}"
            raise ProgramSyntaxError(msg)
        found[key] = value.strip()
    if missing := required - found.keys():
        msg = f"missing argument(s): {', '.join(sorted(missing))}"
        raise ProgramSyntaxError(msg)
    return found


def _join_byte(arguments: dict[str, str]) -> bytes:
    return _fits(_int(arguments.get("J", "0xff"), "J"), 1, "J")


def _channel(arguments: dict[str, str]) -> bytes:
    return bytes((LITERAL,)) + _fits(_int(arguments["LC"], "LC"), 2, "LC")


def parse_level(text: str, what: str = "L") -> int:
    """Parse a level written by `format_level`: a percentage, or a number."""
    if text.endswith("%"):
        percent = _int(text[:-1], what)
        level = round(percent * FULL_LEVEL / 100)
        if not 0 <= percent <= 100:
            msg = f"{what}: {text} is outside 0-100%"
            raise ProgramSyntaxError(msg)
        return level
    return _int(text, what)


def _recall_call(args: str) -> bytes:
    a = _keywords(args, {"LC", "P", "F"}, {"J"})
    fade = _units(a["F"], TIME_UNIT_MS, "F")
    return (
        bytes((RECALL,))
        + _join_byte(a)
        + _channel(a)
        + bytes((LITERAL,))
        + _fits(_int(a["P"], "P"), 2, "P")
        + bytes((LITERAL,))
        + _fits(fade, 3, "F")
    )


def _ramp_call(args: str) -> bytes:
    a = _keywords(args, {"LC", "L", "T"}, {"J"})
    time = _units(a["T"], TIME_UNIT_MS, "T")
    return (
        bytes((RAMP,))
        + _join_byte(a)
        + _channel(a)
        + bytes((LITERAL,))
        + _fits(parse_level(a["L"]), 1, "L")
        + bytes((LITERAL,))
        + _fits(time, 3, "T")
    )


def _stop_call(args: str) -> bytes:
    a = _keywords(args, {"LC"}, {"J"})
    return bytes((STOP,)) + _join_byte(a) + _channel(a)


def _preset_to_area_call(args: str) -> bytes:
    a = _keywords(args, {"A", "P", "F"}, {"J"})
    body = (
        b"\x01"
        + _fits(_int(a["A"], "A"), 2, "A")
        + b"\xff"
        + _fits(_int(a["P"], "P"), 2, "P")
        + _fits(_units(a["F"], TIME_UNIT_MS, "F"), 3, "F")
    )
    return bytes((PRESET_TO_AREA,)) + _join_byte(a) + len(body).to_bytes(2) + body


def _preset_call(args: str) -> bytes:
    return _preset(_keywords(args, {"A", "P", "F"}, {"J"}))


def _dynet_call(args: str) -> bytes:
    data = bytes(_fits(_int(b, "DyNet"), 1, "DyNet")[0] for b in args.split(","))
    if len(data) != PACKET_LENGTH or data[0] not in {0x1C, 0x5C}:
        msg = "DyNet: expected seven bytes starting with 0x1c or 0x5c"
        raise ProgramSyntaxError(msg)
    return data


def _delay_call(args: str) -> bytes:
    return bytes((DELAY,)) + _fits(_units(args, DELAY_UNIT_MS, "Delay"), 2, "Delay")


def _local_task_call(args: str) -> bytes:
    task = _int(args, "RunLocalTask")
    return bytes((LOCAL_TASK,)) + _fits(task - 1, 1, "RunLocalTask")


def _raw_call(args: str) -> bytes:
    try:
        return bytes.fromhex(args)
    except ValueError:
        msg = f"Raw: expected hex bytes, got {args!r}"
        raise ProgramSyntaxError(msg) from None


def _task_call(name: str, args: str) -> bytes:
    mask = 0
    for part in filter(None, (p.strip() for p in args.split(","))):
        task = _int(part, name)
        if not 1 <= task <= 16:
            msg = f"{name}: task {task} is outside 1-16"
            raise ProgramSyntaxError(msg)
        mask |= 1 << (task - 1)
    return bytes((_TASK_CODES[name],)) + mask.to_bytes(2, "little")


_CALLS: Final[dict[str, Callable[[str], bytes]]] = {
    "RecallPreset": _recall_call,
    "RampToLevel": _ramp_call,
    "StopFade": _stop_call,
    "PresetToArea": _preset_to_area_call,
    "Preset": _preset_call,
    "DyNet": _dynet_call,
    "Delay": _delay_call,
    "RunLocalTask": _local_task_call,
    "Raw": _raw_call,
}


def _assemble_call(name: str, args: str) -> bytes | None:
    """Assemble the ``Name(…)`` forms, or return None for another form."""
    if name in _CALLS:
        return _CALLS[name](args)
    if name in _TASK_CODES:
        return _task_call(name, args)
    if name in _PLAIN_WITH_PARENS and not args.strip():
        return bytes((_PLAIN_CODES[name],))
    return None


def _preset(a: dict[str, str]) -> bytes:
    preset = _int(a["P"], "P")
    if not 1 <= preset <= 256 * PRESETS_PER_BANK:
        msg = f"P: preset {preset} is outside 1-2048"
        raise ProgramSyntaxError(msg)
    bank, index = divmod(preset - 1, PRESETS_PER_BANK)
    fade = int.from_bytes(_fits(_units(a["F"], PRESET_FADE_UNIT_MS, "F"), 2, "F"))
    return bytes(
        (
            LOGICAL_PACKET,
            _fits(_int(a["A"], "A"), 1, "A")[0],
            fade & 0xFF,
            PRESET_OPCODES[index],
            fade >> 8,
            bank,
            _join_byte(a)[0],
        )
    )


def _assemble_operand(text: str) -> bytes:
    text = text.strip()
    if port := _PORT.match(text):
        return (
            bytes((PORT,))
            + _fits(int(port["port"]), 1, "port")
            + _fits(int(port["lc"]), 1, "LC")
        )
    prefix, rest = text[:1], text[1:]
    match prefix:
        case "#":
            return bytes((LITERAL,)) + _fits(_int(rest, "#"), 1, "#")
        case "$":
            return bytes((PERSISTENT,)) + _fits(_int(rest, "$"), 1, "$")
        case "~":
            number = _int(rest, "~")
            if number >= len(MEMORY):
                msg = f"~{number}: memory is ~0-~{len(MEMORY) - 1}"
                raise ProgramSyntaxError(msg)
            return bytes((MEMORY.start + number,))
        case "@":
            number = _int(rest, "@")
            if number >= len(MESSAGE):
                msg = f"@{number}: message bytes are @0-@{len(MESSAGE) - 1}"
                raise ProgramSyntaxError(msg)
            return bytes((MESSAGE.start + number,))
    msg = f"unknown operand {text!r} (expected #n, ~n, $n, @n or ^n[LCn])"
    raise ProgramSyntaxError(msg)


class _Assembler:
    def __init__(self, origin: int) -> None:
        self.origin = origin
        self.labels: dict[str, int] = {}
        self.absolute = False
        """Whether a branch or jump names an address rather than a label."""

    def target(self, text: str, *, resolve: bool) -> bytes:
        text = text.strip()
        if re.fullmatch(r"0x[0-9a-fA-F]+|\d+", text):
            self.absolute = True
            return _fits(int(text, 0), 2, "address")
        if not resolve:
            return b"\x00\x00"
        if text not in self.labels:
            msg = f"unknown label {text!r}"
            raise ProgramSyntaxError(msg)
        return self.labels[text].to_bytes(2)

    def call(self, body: str, *, resolve: bool) -> bytes | None:
        """Assemble ``Null`` and the ``Name(…)`` forms, or return None."""
        if body == "Null":
            return bytes((END,))
        call = _CALL.match(body)
        if call is None:
            return None
        if call["name"] == "Jump":
            return bytes((JUMP,)) + self.target(call["args"], resolve=resolve)
        return _assemble_call(call["name"], call["args"])

    def one(self, body: str, *, resolve: bool) -> bytes:
        encoded = self.call(body, resolve=resolve)
        if encoded is not None:
            return encoded
        if body.startswith("Copy "):
            return _copy(body[5:])
        match = _INSTRUCTION.match(body)
        name, operand = (match["name"], match["operand"]) if match else ("", None)
        if name in _BRANCH_CODES and operand:
            return bytes((_BRANCH_CODES[name], CODE_ADDRESS)) + self.target(
                operand, resolve=resolve
            )
        if name in _OP_CODES and operand:
            return bytes((_OP_CODES[name],)) + _assemble_operand(operand)
        if name in _PLAIN_CODES and not operand and name not in _PLAIN_WITH_PARENS:
            return bytes((_PLAIN_CODES[name],))
        msg = f"unknown instruction {body!r}"
        raise ProgramSyntaxError(msg)


def _copy(args: str) -> bytes:
    parts = args.split(",")
    if len(parts) != 3:
        msg = "Copy: expected source, destination, count"
        raise ProgramSyntaxError(msg)
    return (
        bytes((COPY,))
        + _assemble_operand(parts[0])
        + _assemble_operand(parts[1])
        + _fits(_int(parts[2], "Copy"), 1, "Copy")
    )


def _parse_lines(lines: Sequence[str]) -> list[tuple[str | None, str]]:
    parsed = []
    for number, line in enumerate(lines, 1):
        text = line.split("//", 1)[0].strip()
        if not text:
            continue
        label, colon, rest = text.partition(":")
        if colon and _LABEL.fullmatch(label.strip()):
            name: str | None = label.strip()
            body = rest.strip()
        else:
            name, body = None, text
        if not body:
            msg = f"line {number}: a label needs an instruction after it"
            raise ProgramSyntaxError(msg)
        parsed.append((name, body))
    return parsed


def position_dependent(lines: Sequence[str]) -> bool:
    """Whether a program only works at the address it's at.

    True when it branches or jumps to an address rather than a label, or
    holds undecoded bytes (``Raw(…)``), which may contain addresses. Such a
    program can't be moved. Raises `ProgramSyntaxError` like `assemble`.
    """
    assembler = _Assembler(0)
    _run(assembler, _parse_lines(lines))
    return assembler.absolute or any(
        body.startswith("Raw(") for _, body in _parse_lines(lines)
    )


def assemble(lines: Sequence[str], origin: int) -> bytes:
    """Assemble program text placed at address `origin` into bytes.

    Labels resolve to addresses from `origin`. Raises `ProgramSyntaxError` for
    text that isn't a known instruction, a value that doesn't fit, or an
    unknown or repeated label; the message names the line.
    """
    return _run(_Assembler(origin), _parse_lines(lines))


def _run(assembler: _Assembler, parsed: list[tuple[str | None, str]]) -> bytes:
    """Assemble in two passes: find the labels, then encode."""
    address = assembler.origin
    for index, (label, body) in enumerate(parsed, 1):
        if label is not None:
            if label in assembler.labels:
                msg = f"instruction {index}: label {label!r} is used twice"
                raise ProgramSyntaxError(msg)
            assembler.labels[label] = address
        try:
            address += len(assembler.one(body, resolve=False))
        except ProgramSyntaxError as error:
            msg = f"instruction {index}: {error}"
            raise ProgramSyntaxError(msg) from None
    code = bytearray()
    for index, (_, body) in enumerate(parsed, 1):
        try:
            code += assembler.one(body, resolve=True)
        except ProgramSyntaxError as error:
            msg = f"instruction {index}: {error}"
            raise ProgramSyntaxError(msg) from None
    return bytes(code)
