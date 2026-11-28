"""Disassemble the bytecode that panel buttons and tasks run.

It's System Builder's task language, compiled. Instructions seen so far (see
``EEPROM-FINDINGS.md`` in the workspace). "Confirmed" means a task written
in System Builder compiled to exactly these bytes:

- ``00``: end (``Null``). Confirmed.
- ``04 TIME16``: ``Delay``, in 20 ms units. Confirmed.
- ``1c`` or ``5c`` and six bytes: send that DyNet packet (no checksum).
  ``Preset()`` and ``ChannelLevel()`` compile to these. Confirmed.
- ``16 NN``: run the device's local task NN (numbered from 0).
- ``1d JJ 70 CH16 70 PR16 70 FADE24``: recall preset PR on logical channel
  CH, join JJ, fade in 10 ms units (button programs).
- ``1f JJ 70 CH16 70 LV8 70 TIME24``: ramp channel CH to level LV.
- ``21 JJ 70 CH16``: stop fading channel CH.
- ``ab JJ 00 09 01 AREA16 ff PRESET16 FADE24``: System Builder's "Preset To
  Area" button action: recall a preset on an area directly, fade in 10 ms
  units. Confirmed by System Builder's Action Chain Editor and the packet
  the panel sent (other forms of ``ab`` stay `Unknown`).
- Accumulator instructions with an operand: ``30`` LDA, ``31`` STA,
  ``32`` ADD, ``33`` SUB, ``38`` CMP, ``40`` AND, ``41`` OR, ``43`` XOR;
  X register: ``70`` LDX, ``71`` STX, ``78`` CMPX. Confirmed.
- Without an operand: ``36`` INC, ``37`` DEC, ``44`` SHL, ``45`` SHR,
  ``46`` ROL, ``47`` ROR, ``74`` SWAP, ``76`` INCX, ``77`` DECX, ``79`` TAX,
  ``7a`` TXA, ``63`` Yield. Confirmed.
- ``5N 60 ADDR16`` branches: ``50`` BRZ, ``51`` BPL, ``52`` BMI, ``53``
  BRC, ``54`` BRA, ``55`` BNE, ``56`` BCC. ``06 ADDR16`` Jump. Confirmed.
- ``0c``/``0a``/``05`` and a 16-bit mask of tasks, low byte first (bit 0 =
  task 1): StartTask, PauseTask, CancelTask (StopTask compiles to the
  same). Confirmed.
- ``65 SRC DST COUNT``: Copy. Confirmed for ``Copy @0,~0,7``.

Operands have an addressing mode: ``70 NN`` is immediate (``#NN``),
``80+N`` is tilde memory ``~N``, ``50+N`` is byte N of the message that
started the task (``@N``), ``01 NN`` is persistent memory ``$NN`` (all
confirmed), and ``40 PP CH`` reads port PP of logical channel CH (inferred).
In the channel instructions, ``70`` starts a literal whose width depends on
its role. Anything else ends the disassembly with `Unknown`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from .image import DecodeError, Image

if TYPE_CHECKING:
    from collections.abc import Callable

TIME_UNIT_MS: Final = 10
"""Fades and ramp times in channel instructions count in this many ms."""
DELAY_UNIT_MS: Final = 20
"""``Delay`` counts in this many milliseconds."""
LITERAL: Final = 0x70
CODE_ADDRESS: Final = 0x60
PORT: Final = 0x40
PERSISTENT: Final = 0x01
MEMORY: Final = range(0x80, 0xC0)
"""Tilde memory ``~0``-``~63``."""
MESSAGE: Final = range(0x50, 0x60)
"""Bytes of the message that started the task, ``@0``-``@15``."""
OPERAND_OPS: Final = {
    0x30: "LDA",
    0x31: "STA",
    0x32: "ADD",
    0x33: "SUB",
    0x38: "CMP",
    0x40: "AND",
    0x41: "OR",
    0x43: "XOR",
    0x70: "LDX",
    0x71: "STX",
    0x78: "CMPX",
}
PLAIN_OPS: Final = {
    0x36: "INC",
    0x37: "DEC",
    0x44: "SHL",
    0x45: "SHR",
    0x46: "ROL",
    0x47: "ROR",
    0x63: "Yield",
    0x74: "SWAP",
    0x76: "INCX",
    0x77: "DECX",
    0x79: "TAX",
    0x7A: "TXA",
}
BRANCHES: Final = {
    0x50: "BRZ",
    0x51: "BPL",
    0x52: "BMI",
    0x53: "BRC",
    0x54: "BRA",
    0x55: "BNE",
    0x56: "BCC",
}
TASK_OPS: Final = {0x0C: "StartTask", 0x0A: "PauseTask", 0x05: "CancelTask"}
JUMP: Final = 0x06
COPY: Final = 0x65
LOGICAL_PACKET: Final = 0x1C
PHYSICAL_PACKET: Final = 0x5C
PACKET_LENGTH: Final = 7
"""A DyNet packet without its checksum."""
UNKNOWN_SHOWN: Final = 16
"""How many bytes an `Unknown` keeps: where its instruction ends isn't known."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Instruction:
    """One decoded instruction."""

    address: int
    raw: bytes


@dataclass(frozen=True, slots=True, kw_only=True)
class End(Instruction):
    """Stop (``00``)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RecallPreset(Instruction):
    """Recall a preset on one of the device's logical channels (``1d``)."""

    join: int
    channel: int
    preset: int
    """Numbered from 1."""
    fade_ms: int


@dataclass(frozen=True, slots=True, kw_only=True)
class RampToLevel(Instruction):
    """Ramp a logical channel to a level (``1f``)."""

    join: int
    channel: int
    level: int
    """0-0xFE; 0xFE is 100 %."""
    time_ms: int


@dataclass(frozen=True, slots=True, kw_only=True)
class PresetToArea(Instruction):
    """Recall a preset on an area, not a logical channel (``ab``).

    System Builder's "Preset To Area" button action (its export calls it
    ``Dynet2RecallPreset``). The panel sends it as a DyNet preset packet.
    """

    join: int
    area: int
    preset: int
    """Numbered from 1."""
    fade_ms: int


@dataclass(frozen=True, slots=True, kw_only=True)
class StopFade(Instruction):
    """Stop fading a logical channel (``21``)."""

    join: int
    channel: int


@dataclass(frozen=True, slots=True)
class Operand:
    """An operand of LDA, STA, CMP or AND."""

    mode: str
    """``immediate``, ``memory`` (tilde ``~N``), ``persistent`` (``$N``),
    ``message`` (``@N``) or ``port``."""
    value: int
    """The immediate value, the memory or byte number, or the port number."""
    channel: int | None = None
    """For a port: the logical channel it's read for."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Op(Instruction):
    """An accumulator instruction such as ``LDA #7`` or ``INC``."""

    mnemonic: str
    operand: Operand | None


@dataclass(frozen=True, slots=True, kw_only=True)
class Branch(Instruction):
    """A branch such as ``BRZ`` to a code address."""

    mnemonic: str
    target: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Jump(Instruction):
    """Jump to a code address (``06``)."""

    target: int


@dataclass(frozen=True, slots=True, kw_only=True)
class TaskControl(Instruction):
    """Start, pause or cancel some of this device's tasks."""

    mnemonic: str
    tasks: list[int]
    """Task numbers, from 1."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Copy(Instruction):
    """Copy `count` bytes from `source` to `destination` (``65``)."""

    source: Operand
    destination: Operand
    count: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Delay(Instruction):
    """Wait (``04``)."""

    ms: int


@dataclass(frozen=True, slots=True, kw_only=True)
class RunLocalTask(Instruction):
    """Run one of this device's tasks (``16``)."""

    task: int
    """Numbered from 0."""


@dataclass(frozen=True, slots=True, kw_only=True)
class SendPacket(Instruction):
    """Send a DyNet packet (``1c`` logical, ``5c`` physical), without checksum."""

    packet: bytes
    """Seven bytes, starting with the sync byte."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Unknown(Instruction):
    """Bytes the disassembler doesn't understand (up to `UNKNOWN_SHOWN`)."""


class _Reader:
    def __init__(self, image: Image, address: int, limit: int) -> None:
        self.image = image
        self.start = address
        self.address = address
        self.limit = limit

    def take(self, length: int) -> bytes:
        if self.address + length > self.limit:
            msg = f"instruction at 0x{self.start:04x} runs past 0x{self.limit:04x}"
            raise DecodeError(msg)
        data = self.image.read(self.address, length)
        self.address += length
        return data

    def byte(self) -> int:
        return self.take(1)[0]

    def literal(self, width: int) -> int:
        if self.byte() != LITERAL:
            msg = f"expected a literal operand at 0x{self.address - 1:04x}"
            raise DecodeError(msg)
        return int.from_bytes(self.take(width))

    def raw(self) -> bytes:
        return self.image.read(self.start, self.address - self.start)


def _operand(reader: _Reader) -> Operand:
    mode = reader.byte()
    if mode == LITERAL:
        return Operand("immediate", reader.byte())
    if mode in MEMORY:
        return Operand("memory", mode - MEMORY.start)
    if mode in MESSAGE:
        return Operand("message", mode - MESSAGE.start)
    if mode == PERSISTENT:
        return Operand("persistent", reader.byte())
    if mode == PORT:
        port, channel = reader.take(2)
        return Operand("port", port, channel)
    msg = f"unknown addressing mode 0x{mode:02x} at 0x{reader.address - 1:04x}"
    raise DecodeError(msg)


def _target(reader: _Reader) -> int:
    if reader.byte() != CODE_ADDRESS:
        msg = f"expected a code address at 0x{reader.address - 1:04x}"
        raise DecodeError(msg)
    return int.from_bytes(reader.take(2))


def _end(reader: _Reader, _opcode: int) -> Instruction:
    return End(address=reader.start, raw=reader.raw())


def _recall(reader: _Reader, _opcode: int) -> Instruction:
    join = reader.byte()
    channel = reader.literal(2)
    preset = reader.literal(2)
    fade = reader.literal(3) * TIME_UNIT_MS
    return RecallPreset(
        address=reader.start,
        raw=reader.raw(),
        join=join,
        channel=channel,
        preset=preset,
        fade_ms=fade,
    )


def _ramp(reader: _Reader, _opcode: int) -> Instruction:
    join = reader.byte()
    channel = reader.literal(2)
    level = reader.literal(1)
    time = reader.literal(3) * TIME_UNIT_MS
    return RampToLevel(
        address=reader.start,
        raw=reader.raw(),
        join=join,
        channel=channel,
        level=level,
        time_ms=time,
    )


PRESET_TO_AREA: Final = 0xAB
_PRESET_TO_AREA_LENGTH: Final = 9
_PRESET_TO_AREA_KIND: Final = 0x01
_ALL_CHANNELS: Final = 0xFF


def _preset_to_area(reader: _Reader, _opcode: int) -> Instruction:
    join = reader.byte()
    length = int.from_bytes(reader.take(2))
    body = reader.take(length) if length == _PRESET_TO_AREA_LENGTH else b""
    if not body or body[0] != _PRESET_TO_AREA_KIND or body[3] != _ALL_CHANNELS:
        msg = f"unknown form of 0xab at 0x{reader.start:04x}"
        raise DecodeError(msg)
    return PresetToArea(
        address=reader.start,
        raw=reader.raw(),
        join=join,
        area=int.from_bytes(body[1:3]),
        preset=int.from_bytes(body[4:6]),
        fade_ms=int.from_bytes(body[6:9]) * TIME_UNIT_MS,
    )


def _stop(reader: _Reader, _opcode: int) -> Instruction:
    join = reader.byte()
    channel = reader.literal(2)
    return StopFade(address=reader.start, raw=reader.raw(), join=join, channel=channel)


def _operand_op(reader: _Reader, opcode: int) -> Instruction:
    operand = _operand(reader)
    return Op(
        address=reader.start,
        raw=reader.raw(),
        mnemonic=OPERAND_OPS[opcode],
        operand=operand,
    )


def _plain_op(reader: _Reader, opcode: int) -> Instruction:
    return Op(
        address=reader.start, raw=reader.raw(), mnemonic=PLAIN_OPS[opcode], operand=None
    )


def _branch(reader: _Reader, opcode: int) -> Instruction:
    target = _target(reader)
    return Branch(
        address=reader.start, raw=reader.raw(), mnemonic=BRANCHES[opcode], target=target
    )


def _jump(reader: _Reader, _opcode: int) -> Instruction:
    target = int.from_bytes(reader.take(2))
    return Jump(address=reader.start, raw=reader.raw(), target=target)


def _task_control(reader: _Reader, opcode: int) -> Instruction:
    mask = int.from_bytes(reader.take(2), "little")
    tasks = [bit + 1 for bit in range(16) if mask >> bit & 1]
    return TaskControl(
        address=reader.start, raw=reader.raw(), mnemonic=TASK_OPS[opcode], tasks=tasks
    )


def _copy(reader: _Reader, _opcode: int) -> Instruction:
    source = _operand(reader)
    destination = _operand(reader)
    count = reader.byte()
    return Copy(
        address=reader.start,
        raw=reader.raw(),
        source=source,
        destination=destination,
        count=count,
    )


def _delay(reader: _Reader, _opcode: int) -> Instruction:
    ms = int.from_bytes(reader.take(2)) * DELAY_UNIT_MS
    return Delay(address=reader.start, raw=reader.raw(), ms=ms)


def _local_task(reader: _Reader, _opcode: int) -> Instruction:
    task = reader.byte()
    return RunLocalTask(address=reader.start, raw=reader.raw(), task=task)


def _packet(reader: _Reader, _opcode: int) -> Instruction:
    reader.take(PACKET_LENGTH - 1)
    return SendPacket(address=reader.start, raw=reader.raw(), packet=reader.raw())


_DECODERS: Final[dict[int, Callable[[_Reader, int], Instruction]]] = {
    0x00: _end,
    0x04: _delay,
    JUMP: _jump,
    0x16: _local_task,
    0x1D: _recall,
    0x1F: _ramp,
    0x21: _stop,
    PRESET_TO_AREA: _preset_to_area,
    COPY: _copy,
    LOGICAL_PACKET: _packet,
    PHYSICAL_PACKET: _packet,
    **dict.fromkeys(OPERAND_OPS, _operand_op),
    **dict.fromkeys(PLAIN_OPS, _plain_op),
    **dict.fromkeys(BRANCHES, _branch),
    **dict.fromkeys(TASK_OPS, _task_control),
}


def _decode_one(image: Image, address: int, limit: int) -> Instruction:
    reader = _Reader(image, address, limit)
    opcode = reader.byte()
    decoder = _DECODERS.get(opcode)
    if decoder is None:
        msg = f"unknown opcode 0x{opcode:02x} at 0x{address:04x}"
        raise DecodeError(msg)
    return decoder(reader, opcode)


def disassemble(
    image: Image, start: int, limit: int, *, whole: bool = False
) -> list[Instruction]:
    """Disassemble the program at `start`, reading no further than `limit`.

    It follows the code straight through, and carries on past an `End` only
    while a branch seen so far targets an address beyond it, or, with
    `whole`, until `limit` (for a program known to fill the space up to
    there). On bytes it doesn't understand it stops with an `Unknown`
    holding the next `UNKNOWN_SHOWN` bytes (fewer at `limit`).
    """
    program: list[Instruction] = []
    targets: set[int] = set()
    address = start
    while address < limit:
        try:
            instruction = _decode_one(image, address, limit)
        except DecodeError:
            length = min(UNKNOWN_SHOWN, limit - address)
            program.append(Unknown(address=address, raw=image.read(address, length)))
            break
        program.append(instruction)
        address += len(instruction.raw)
        if isinstance(instruction, (Branch, Jump)):
            targets.add(instruction.target)
        if (
            isinstance(instruction, End)
            and not whole
            and not any(t >= address for t in targets)
        ):
            break
    return program
