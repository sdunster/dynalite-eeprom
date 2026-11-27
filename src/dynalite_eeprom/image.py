"""A device's memory, as read by ``dynet dump``, with bounds-checked access."""

from __future__ import annotations

from pathlib import Path
from typing import Final, Self

BLANK: Final = 0xFF
"""Erased EEPROM reads as 0xFF."""

NO_POINTER: Final = 0xFFFF
"""A 16-bit pointer that points nowhere."""


class DecodeError(ValueError):
    """Memory that doesn't have the layout the decoder expects."""


class Image:
    """The bytes of one device's memory, starting at address 0."""

    __slots__ = ("data",)

    def __init__(self, data: bytes) -> None:
        """Wrap `data`, which starts at address 0."""
        self.data: Final = bytes(data)

    @classmethod
    def from_file(cls, path: str | Path) -> Self:
        """Read a raw dump, such as one written by ``dynet dump -o``."""
        return cls(Path(path).read_bytes())

    def __len__(self) -> int:
        """Return how many bytes were read."""
        return len(self.data)

    def read(self, address: int, length: int) -> bytes:
        """Return `length` bytes at `address`, or raise `DecodeError`."""
        if address < 0 or length < 0 or address + length > len(self.data):
            msg = f"{length} byte(s) at 0x{address:04x} are outside the memory"
            raise DecodeError(msg)
        return self.data[address : address + length]

    def u8(self, address: int) -> int:
        """Return the byte at `address`."""
        return self.read(address, 1)[0]

    def u16(self, address: int) -> int:
        """Return the big-endian 16-bit value at `address`."""
        return int.from_bytes(self.read(address, 2))

    def u24(self, address: int) -> int:
        """Return the big-endian 24-bit value at `address`."""
        return int.from_bytes(self.read(address, 3))

    def u32(self, address: int) -> int:
        """Return the big-endian 32-bit value at `address`."""
        return int.from_bytes(self.read(address, 4))

    def is_blank(self, address: int, length: int) -> bool:
        """Return whether `length` bytes at `address` are all 0xFF."""
        return all(byte == BLANK for byte in self.read(address, length))
