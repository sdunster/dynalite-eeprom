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
- ``30`` LDA, ``31`` STA, ``38`` CMP, ``36`` INC: confirmed.
  ``40`` AND: inferred from a button program.
- ``50 60 ADDR16`` BRZ: confirmed. ``55`` BNE: inferred.

Operands of LDA, STA, CMP and AND have an addressing mode: ``70 NN`` is
immediate (``#NN``), ``80+N`` is tilde memory ``~N``, and ``40 PP CH`` reads
port PP of logical channel CH (inferred). In the channel instructions,
``70`` starts a literal whose width depends on its role. Anything else ends
the disassembly with `Unknown`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from .image import DecodeError, Image

TIME_UNIT_MS: Final = 10
"""Fades and ramp times in channel instructions count in this many ms."""
DELAY_UNIT_MS: Final = 20
"""``Delay`` counts in this many milliseconds."""
LITERAL: Final = 0x70
CODE_ADDRESS: Final = 0x60
PORT: Final = 0x40
MEMORY: Final = range(0x80, 0xC0)
"""Tilde memory ``~0``-``~63``."""
ACCUMULATOR_OPS: Final = {0x30: "LDA", 0x31: "STA", 0x38: "CMP", 0x40: "AND"}
BRANCHES: Final = {0x50: "BRZ", 0x55: "BNE"}
PLAIN_OPS: Final = {0x36: "INC"}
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
class StopFade(Instruction):
    """Stop fading a logical channel (``21``)."""

    join: int
    channel: int


@dataclass(frozen=True, slots=True)
class Operand:
    """An operand of LDA, STA, CMP or AND."""

    mode: str
    """``immediate``, ``memory`` (tilde memory) or ``port``."""
    value: int
    """The immediate value, the tilde memory number, or the port number."""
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


def _decode_one(  # noqa: PLR0911, C901 - one return per opcode
    image: Image, address: int, limit: int
) -> Instruction:
    reader = _Reader(image, address, limit)
    opcode = reader.byte()
    if opcode == 0x00:
        return End(address=address, raw=reader.raw())
    if opcode == 0x1D:
        join = reader.byte()
        channel = reader.literal(2)
        preset = reader.literal(2)
        fade = reader.literal(3) * TIME_UNIT_MS
        return RecallPreset(
            address=address,
            raw=reader.raw(),
            join=join,
            channel=channel,
            preset=preset,
            fade_ms=fade,
        )
    if opcode == 0x1F:
        join = reader.byte()
        channel = reader.literal(2)
        level = reader.literal(1)
        time = reader.literal(3) * TIME_UNIT_MS
        return RampToLevel(
            address=address,
            raw=reader.raw(),
            join=join,
            channel=channel,
            level=level,
            time_ms=time,
        )
    if opcode == 0x21:
        join = reader.byte()
        channel = reader.literal(2)
        return StopFade(address=address, raw=reader.raw(), join=join, channel=channel)
    if opcode in ACCUMULATOR_OPS:
        operand = _operand(reader)
        return Op(
            address=address,
            raw=reader.raw(),
            mnemonic=ACCUMULATOR_OPS[opcode],
            operand=operand,
        )
    if opcode in PLAIN_OPS:
        return Op(
            address=address, raw=reader.raw(), mnemonic=PLAIN_OPS[opcode], operand=None
        )
    if opcode in BRANCHES:
        target = _target(reader)
        return Branch(
            address=address, raw=reader.raw(), mnemonic=BRANCHES[opcode], target=target
        )
    if opcode == 0x04:
        ms = int.from_bytes(reader.take(2)) * DELAY_UNIT_MS
        return Delay(address=address, raw=reader.raw(), ms=ms)
    if opcode == 0x16:
        task = reader.byte()
        return RunLocalTask(address=address, raw=reader.raw(), task=task)
    if opcode in {LOGICAL_PACKET, PHYSICAL_PACKET}:
        reader.take(PACKET_LENGTH - 1)
        return SendPacket(address=address, raw=reader.raw(), packet=reader.raw())
    msg = f"unknown opcode 0x{opcode:02x} at 0x{address:04x}"
    raise DecodeError(msg)


def disassemble(image: Image, start: int, limit: int) -> list[Instruction]:
    """Disassemble the program at `start`, reading no further than `limit`.

    It follows the code straight through, and carries on past an `End` only
    while a branch seen so far targets an address beyond it. On bytes it
    doesn't understand it stops with an `Unknown` holding the next
    `UNKNOWN_SHOWN` bytes (fewer at `limit`).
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
        if isinstance(instruction, Branch):
            targets.add(instruction.target)
        if isinstance(instruction, End) and not any(t >= address for t in targets):
            break
    return program
