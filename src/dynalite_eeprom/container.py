"""The container format shared by panels, sensors, relay controllers and PDEGs.

Layout, all big-endian:

- 0x00-0x09: header (device code, box, firmware, model ID, PCB version).
- 0x1A-0x1E: programming stamp, the time of System Builder's last write.
- 0x20-0x4F: section directory, 24 16-bit pointers (0xFFFF = none).

Each section starts with a type byte and a 16-bit size that includes the
header. Type 0x80 is a container: ``80 SIZE16 COUNT16`` then COUNT 16-bit
pointers to sub-sections, which have the same type-and-size header.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final

from .image import NO_POINTER, DecodeError, Image

STAMP_ADDRESS: Final = 0x1A
STAMP_EPOCH: Final = datetime(2025, 1, 1, tzinfo=UTC)
"""The programming stamp counts seconds from here."""
DIRECTORY_ADDRESS: Final = 0x20
DIRECTORY_SLOTS: Final = 24

DATA: Final = 0x01
LIST: Final = 0x02
CONTAINER: Final = 0x80
SECTION_TYPES: Final = frozenset({DATA, LIST, CONTAINER})


@dataclass(frozen=True, slots=True)
class Header:
    """The first ten bytes of memory."""

    device_code: int
    box: int
    firmware: str
    """As major.minor, for example "3.23". It can differ from the firmware
    the device reports: it may be the version that last wrote the memory."""
    model_id: int
    """System Builder's model ID, for example 864 for a PA6BPA panel."""
    pcb: str
    """PCB version as major.minor."""


@dataclass(frozen=True, slots=True)
class Section:
    """One section that the directory points to."""

    slot: int
    address: int
    kind: int
    """The type byte: `DATA`, `LIST` or `CONTAINER`."""
    size: int
    """Bytes, including the three-byte header."""

    @property
    def end(self) -> int:
        """One past the last byte."""
        return self.address + self.size


def read_header(image: Image) -> Header:
    """Read the header at address 0."""
    raw = image.read(0, 10)
    return Header(
        device_code=raw[0],
        box=int.from_bytes(raw[1:3]),
        firmware=f"{raw[3]:x}.{raw[4]:02x}",
        model_id=int.from_bytes(raw[5:7]),
        pcb=f"{raw[8]}.{raw[9]}",
    )


def read_stamp(image: Image) -> datetime | None:
    """Read the programming stamp, or None if it's blank or not a stamp.

    It's ``00`` and then seconds since 2025-01-01 UTC as a 32-bit value.
    System Builder writes it after each write, and blanks it during some.
    """
    raw = image.read(STAMP_ADDRESS, 5)
    if raw[0] != 0:
        return None
    return STAMP_EPOCH + timedelta(seconds=int.from_bytes(raw[1:]))


def section_at(image: Image, address: int, slot: int = -1) -> Section:
    """Read a section header at `address`, or raise `DecodeError`."""
    kind = image.u8(address)
    size = image.u16(address + 1)
    if kind not in SECTION_TYPES or size < 3 or address + size > len(image):
        msg = f"no section at 0x{address:04x} (type 0x{kind:02x}, size 0x{size:x})"
        raise DecodeError(msg)
    return Section(slot=slot, address=address, kind=kind, size=size)


def read_directory(image: Image) -> dict[int, Section]:
    """Read the sections the directory points to, keyed by slot.

    Slots whose pointer is 0xFFFF, or that don't point at a section header,
    are left out.
    """
    sections: dict[int, Section] = {}
    for slot in range(DIRECTORY_SLOTS):
        pointer = image.u16(DIRECTORY_ADDRESS + 2 * slot)
        if pointer == NO_POINTER:
            continue
        try:
            sections[slot] = section_at(image, pointer, slot)
        except DecodeError:
            continue
    return sections


def container_pointers(image: Image, section: Section) -> list[int]:
    """Return the sub-section pointers of a container section."""
    if section.kind != CONTAINER:
        msg = f"section at 0x{section.address:04x} isn't a container"
        raise DecodeError(msg)
    count = image.u16(section.address + 3)
    return [image.u16(section.address + 5 + 2 * i) for i in range(count)]
