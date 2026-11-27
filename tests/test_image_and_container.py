from datetime import UTC, datetime
from pathlib import Path

import pytest

from dynalite_eeprom import DecodeError, Image
from dynalite_eeprom.container import (
    CONTAINER,
    container_pointers,
    read_directory,
    read_header,
    read_stamp,
    section_at,
)

from .builder import DATA, MemoryBuilder


def test_reads_are_big_endian_and_bounded() -> None:
    image = Image(bytes(range(8)))
    assert len(image) == 8
    assert image.u8(1) == 1
    assert image.u16(1) == 0x0102
    assert image.u24(1) == 0x010203
    assert image.u32(1) == 0x01020304
    with pytest.raises(DecodeError, match="outside the memory"):
        image.read(6, 4)
    with pytest.raises(DecodeError):
        image.read(-1, 1)


def test_blank() -> None:
    image = Image(b"\xff\xff\x00")
    assert image.is_blank(0, 2)
    assert not image.is_blank(1, 2)


def test_from_file(tmp_path: Path) -> None:
    path = tmp_path / "dump.bin"
    path.write_bytes(b"\x01\x02")
    assert Image.from_file(path).data == b"\x01\x02"


def test_header() -> None:
    image = MemoryBuilder(device_code=0xB3, box=93, model_id=888, pcb=(1, 2)).image()
    header = read_header(image)
    assert (header.device_code, header.box, header.model_id) == (0xB3, 93, 888)
    assert (header.firmware, header.pcb) == ("3.23", "1.2")


def test_stamp() -> None:
    builder = MemoryBuilder()
    assert read_stamp(builder.image()) is None  # blank
    builder.stamp(0x0392FFD5)
    assert read_stamp(builder.image()) == datetime(2026, 11, 26, 1, 3, 17, tzinfo=UTC)


def test_directory_skips_bad_pointers() -> None:
    builder = MemoryBuilder(size=0x1000)
    builder.section(0x100, DATA, b"abc", slot=1)
    builder.point(2, 0x0049)  # points at a blank byte, not a section
    builder.point(3, 0x0FFE)  # a section that would run past the end
    builder.put(0x0FFE, b"\x01\x00")
    builder.section(0x200, 0x07, b"", slot=4)  # unknown section type
    builder.section(0x300, DATA, b"", slot=5, size=2)  # too small
    sections = read_directory(builder.image())
    assert list(sections) == [1]
    assert (sections[1].address, sections[1].size, sections[1].end) == (0x100, 6, 0x106)


def test_container_pointers() -> None:
    builder = MemoryBuilder(size=0x1000)
    builder.container(0, 0x100, [0x120, 0x140], size=0x60)
    image = builder.image()
    section = section_at(image, 0x100, 0)
    assert section.kind == CONTAINER
    assert container_pointers(image, section) == [0x120, 0x140]
    builder.section(0x200, DATA, b"")
    with pytest.raises(DecodeError, match="isn't a container"):
        container_pointers(builder.image(), section_at(builder.image(), 0x200))
