"""Disassemble the bytecode that panel buttons and tasks run.

Instructions seen so far (see ``EEPROM-FINDINGS.md`` in the workspace):

- ``00``: end.
- ``1d JJ 70 CH16 70 PR16 70 FADE24``: recall preset PR on logical channel
  CH, join JJ, fade in 10 ms units.
- ``1f JJ 70 CH16 70 LV8 70 TIME24``: ramp channel CH to level LV.
- ``21 JJ 70 CH16``: stop fading channel CH.
- ``30 COND… 60 ADDR16``: jump to ADDR if COND holds. COND isn't decoded.
- ``16 NN``: run the device's local task NN (numbered from 0).
- ``1c`` or ``5c`` and six bytes: send that DyNet packet (no checksum).

Operands that start with ``70`` are literal values; their width depends on
their role. Anything else ends the disassembly with `Unknown`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from .image import DecodeError, Image

TIME_UNIT_MS: Final = 10
"""Fades and ramp times count in this many milliseconds."""
LITERAL: Final = 0x70
CODE_ADDRESS: Final = 0x60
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


@dataclass(frozen=True, slots=True, kw_only=True)
class JumpIf(Instruction):
    """Jump if a condition holds (``30``). The condition isn't decoded."""

    condition: bytes
    target: int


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


def _jump(reader: _Reader) -> tuple[bytes, int]:
    """Read ``COND… 60 ADDR16``, the condition being everything before 60."""
    condition = bytearray()
    while (byte := reader.byte()) != CODE_ADDRESS:
        condition.append(byte)
    return bytes(condition), int.from_bytes(reader.take(2))


def _decode_one(  # noqa: PLR0911 - one return per opcode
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
    if opcode == 0x30:
        condition, target = _jump(reader)
        return JumpIf(
            address=address, raw=reader.raw(), condition=condition, target=target
        )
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
    while a jump seen so far targets an address beyond it. On bytes it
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
        if isinstance(instruction, JumpIf):
            targets.add(instruction.target)
        if isinstance(instruction, End) and not any(t >= address for t in targets):
            break
    return program
