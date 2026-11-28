"""Lay out panel button programs: assemble, pack, and rewrite pointers and sizes.

The button section (directory slot 3) is a container with one sub-section:

- container: ``80 SIZE16 00 01 SUB16``, then 0xFF up to the sub-section;
- sub-section: ``02 SIZE16 fe``, then 0xFF; at +0x10 ``01 ff COUNT16``,
  then 0xFF; at +0x20 one 9-byte record per button (a flag byte and four
  16-bit program pointers, 0xFFFF for none);
- the programs, straight after the records.

System Builder packs the programs back to back in button order, and for
each button in event order (press, short press, hold, release). The
sub-section ends at the last program byte, and the container at the next
multiple of 16 bytes after its start, padded with 0xFF. At the test site
every panel's button section follows this exactly, so relinking unchanged
programs gives back the same bytes.

Past the container's end, up to the next section in the directory, is
space System Builder leaves alone: when programs shrink it doesn't clear
what was there, and when they grow it writes over it. The linker does the
same, so a write only changes the bytes that differ.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from .container import Section, container_pointers
from .devices import (
    BUTTON_RECORD,
    BUTTON_SLOT,
    EVENT_NAMES,
    DeviceMemory,
    Gateway,
    Panel,
    decode,
)
from .image import BLANK, NO_POINTER, DecodeError, Image
from .syntax import ProgramSyntaxError, assemble, position_dependent

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

SECTION_ALIGNMENT: Final = 16
RECORDS_OFFSET: Final = 0x20
"""Where the button records start in the sub-section."""
COUNT_OFFSET: Final = 0x12


class LinkError(ValueError):
    """Programs that can't be laid out in the button section."""


@dataclass(frozen=True, slots=True)
class ButtonPrograms:
    """What one button should do: its flag byte and a program per event."""

    flags: int
    events: Mapping[str, Sequence[str]]
    """Program text for each event that has one, by name (see
    `EVENT_NAMES`)."""


@dataclass(frozen=True, slots=True)
class _Layout:
    container: int
    sub: int
    count: int
    limit: int
    """The next section's start: the button section must end by here."""

    @property
    def records(self) -> int:
        return self.sub + RECORDS_OFFSET

    @property
    def code(self) -> int:
        return self.records + BUTTON_RECORD * self.count


def _layout(image: Image, memory: Panel) -> _Layout:
    section = memory.sections.get(BUTTON_SLOT)
    if section is None:
        msg = "the panel has no button section"
        raise LinkError(msg)
    try:
        pointers = container_pointers(image, section)
    except DecodeError as error:
        raise LinkError(str(error)) from error
    if len(pointers) != 1:
        msg = f"the button container has {len(pointers)} sub-sections, not 1"
        raise LinkError(msg)
    later = [s.address for s in memory.sections.values() if s.address > section.address]
    return _Layout(
        container=section.address,
        sub=pointers[0],
        count=image.u16(pointers[0] + COUNT_OFFSET),
        limit=min(later, default=len(image)),
    )


def _old_programs(memory: Panel) -> dict[tuple[int, str], tuple[int, bytes]]:
    return {
        (button.number, event.name): (
            event.address,
            b"".join(i.raw for i in event.program),
        )
        for button in memory.buttons
        for event in button.events
    }


def _moves(lines: Sequence[str], address: int, old: tuple[int, bytes] | None) -> bool:
    """Whether `lines` is the old position-dependent program at a new address.

    A program that branches to a fixed address or holds undecoded bytes only
    works where it is. Moving the existing one would change what it does, so
    that's refused; a new or changed program is the writer's own.
    """
    if old is None or old[0] == address or not position_dependent(lines):
        return False
    return assemble(lines, old[0]) == old[1]


def _place_button(
    number: int,
    button: ButtonPrograms,
    address: int,
    code: bytearray,
    old: Mapping[tuple[int, str], tuple[int, bytes]],
) -> bytes:
    """Assemble one button's programs onto `code`; return its record."""
    if unknown := set(button.events) - set(EVENT_NAMES):
        msg = f"button {number}: unknown event(s) {', '.join(sorted(unknown))}"
        raise LinkError(msg)
    if not 0 <= button.flags <= 0xFF:
        msg = f"button {number}: flags {button.flags} don't fit in a byte"
        raise LinkError(msg)
    record = bytearray((button.flags,))
    for name in EVENT_NAMES:
        lines = button.events.get(name)
        if lines is None:
            record += NO_POINTER.to_bytes(2)
            continue
        try:
            program = assemble(lines, address)
            moved = _moves(lines, address, old.get((number, name)))
        except ProgramSyntaxError as error:
            msg = f"button {number} {name}: {error}"
            raise LinkError(msg) from error
        if moved:
            msg = (
                f"button {number} {name}: its program branches to a fixed address "
                "or has undecoded bytes, so it can't be moved; use labels, or "
                "change only buttons after it"
            )
            raise LinkError(msg)
        record += address.to_bytes(2)
        code += program
        address += len(program)
    return bytes(record)


def link_buttons(image: Image, buttons: Sequence[ButtonPrograms]) -> Image:
    """Return `image` with the panel's button programs laid out anew.

    `buttons` gives every button, in order. Raises `LinkError` if the
    count is wrong, an event name is unknown, a program doesn't assemble,
    the programs don't fit before the next section, or a program that only
    works where it is (see `position_dependent`) would move.
    """
    memory = decode(image)
    if not isinstance(memory, Panel):
        msg = "only panels have button sections"
        raise LinkError(msg)
    layout = _layout(image, memory)
    if len(buttons) != layout.count:
        msg = f"the panel has {layout.count} buttons, not {len(buttons)}"
        raise LinkError(msg)
    old = _old_programs(memory)
    records = bytearray()
    code = bytearray()
    for number, button in enumerate(buttons, 1):
        records += _place_button(number, button, layout.code + len(code), code, old)
    sub_end = layout.code + len(code)
    used = sub_end - layout.container
    end = layout.container + -(-used // SECTION_ALIGNMENT) * SECTION_ALIGNMENT
    if end > layout.limit:
        room = layout.limit - layout.code
        msg = (
            f"the button programs need {len(code)} bytes, but only {room} fit "
            f"before the next section at 0x{layout.limit:04x}"
        )
        raise LinkError(msg)
    data = bytearray(image.data)
    data[layout.records : layout.code] = records
    data[layout.code : sub_end] = code
    data[sub_end:end] = bytes((BLANK,)) * (end - sub_end)
    data[layout.sub + 1 : layout.sub + 3] = (sub_end - layout.sub).to_bytes(2)
    data[layout.container + 1 : layout.container + 3] = (
        end - layout.container
    ).to_bytes(2)
    return Image(bytes(data))


# Tasks.

TASK_SLOT: Final = 11
"""The panel's task section."""
TASK_COUNT: Final = 64
"""Entries System Builder gives the task table once a panel has tasks."""
LIST_HEADER: Final = 0x10
"""A list header (``ff COUNT16``, then 0xFF) takes this many bytes."""
LISTENER_ENTRY: Final = 16
EMPTY_PROGRAM: Final = ("Null",)


@dataclass(frozen=True, slots=True)
class _TaskLayout:
    section: int
    listeners: int
    listener_count: int
    table: int
    count: int
    code: int | None
    limit: int


def _task_layout(image: Image, memory: Panel) -> _TaskLayout:
    section = memory.sections.get(TASK_SLOT)
    if section is None:
        msg = "the panel has no task section"
        raise LinkError(msg)
    base = section.address
    listeners = image.u16(base + 0x12)
    table = image.u16(base + 0x14)
    code = image.u16(base + 0x16)
    later = [s.address for s in memory.sections.values() if s.address > base]
    return _TaskLayout(
        section=base,
        listeners=listeners,
        listener_count=image.u16(listeners + 1),
        table=table,
        count=image.u16(table + 1),
        code=None if code == NO_POINTER else code,
        limit=min(later, default=len(image)),
    )


def _old_tasks(
    image: Image, layout: _TaskLayout
) -> tuple[bytes, list[tuple[int, bytes]]]:
    """Return the startup program's bytes and each task's address and bytes."""
    if layout.code is None:
        return b"\x00", []
    pointers = [
        image.u16(layout.table + LIST_HEADER + 2 * i) for i in range(layout.count)
    ]
    starts = sorted({layout.code, *pointers} - {NO_POINTER})
    end = layout.section + image.u16(layout.section + 1)

    def read(start: int) -> bytes:
        if start == NO_POINTER:
            return b""  # no task at all
        later = [s for s in starts if s > start]
        return image.read(start, (later[0] if later else end) - start)

    return read(layout.code), [(p, read(p)) for p in pointers]


def link_tasks(image: Image, tasks: Mapping[int, Sequence[str]]) -> Image:
    """Return `image` with the panel's tasks laid out anew.

    `tasks` maps task numbers (1-64) to program text; tasks not in it are
    left empty (``Null``). Listeners and the startup program are kept as
    they are. A panel without tasks gets System Builder's 64-entry table.
    Raises `LinkError` for a task number out of range, a program that
    doesn't assemble, or tasks that don't fit before the next section.
    """
    memory = decode(image)
    if not isinstance(memory, Panel):
        msg = "only panels are supported"
        raise LinkError(msg)
    layout = _task_layout(image, memory)
    if bad := [n for n in tasks if not 1 <= n <= TASK_COUNT]:
        msg = f"task numbers must be 1-{TASK_COUNT}, not {', '.join(map(str, bad))}"
        raise LinkError(msg)
    startup, old = _old_tasks(image, layout)
    if layout.code is None and not tasks:
        return image  # still no tasks: leave the empty form alone
    count = max(layout.count, TASK_COUNT)
    table = layout.listeners + LIST_HEADER + LISTENER_ENTRY * layout.listener_count
    if table != layout.table:
        msg = "the task table isn't straight after the listeners"
        raise LinkError(msg)
    code_start = table + LIST_HEADER + 2 * count
    code = bytearray(startup)
    pointers = bytearray()
    for number in range(1, count + 1):
        previous = old[number - 1] if number <= len(old) else None
        if number not in tasks and previous and previous[0] == NO_POINTER:
            pointers += NO_POINTER.to_bytes(2)  # keep a table entry with no task
            continue
        lines = tasks.get(number, EMPTY_PROGRAM)
        address = code_start + len(code)
        try:
            program = assemble(lines, address)
            moved = _moves(lines, address, previous)
        except ProgramSyntaxError as error:
            msg = f"task {number}: {error}"
            raise LinkError(msg) from error
        if moved:
            msg = (
                f"task {number}: its program branches to a fixed address or has "
                "undecoded bytes, so it can't be moved"
            )
            raise LinkError(msg)
        pointers += address.to_bytes(2)
        code += program
    end = code_start + len(code)
    if end > layout.limit:
        msg = (
            f"the tasks need {len(code)} bytes, but only "
            f"{layout.limit - code_start} fit before the next section at "
            f"0x{layout.limit:04x}"
        )
        raise LinkError(msg)
    data = bytearray(image.data)
    base = layout.section
    data[base + 1 : base + 3] = (end - base).to_bytes(2)
    data[base + 0x16 : base + 0x18] = code_start.to_bytes(2)
    data[table + 1 : table + 3] = count.to_bytes(2)
    data[table + LIST_HEADER : code_start] = pointers
    data[code_start:end] = code
    return Image(bytes(data))


# Text.

TEXT_SLOT: Final = 0
TEXT_STRINGS: Final = 0x01
"""The type of the sub-section that holds the ``key=value`` strings."""
TEXT_OFFSET: Final = 0x20
"""Where the strings sub-section starts in the text container."""
SUB_SECTION_ALIGNMENT: Final = 16


def _text_layout(image: Image, memory: DeviceMemory) -> tuple[Section, list[int]]:
    section = memory.sections.get(TEXT_SLOT)
    if section is None:
        msg = "the device has no text section"
        raise LinkError(msg)
    if isinstance(memory, Gateway):
        # A gateway's text container runs past its last sub-section, over
        # bytes that look like credentials: never rewrite it.
        msg = "a gateway's text isn't writable"
        raise LinkError(msg)
    try:
        pointers = container_pointers(image, section)
    except DecodeError as error:
        raise LinkError(str(error)) from error
    last = pointers[-1] + image.u16(pointers[-1] + 1) if pointers else None
    if (
        not pointers
        or pointers[0] != section.address + TEXT_OFFSET
        or image.u8(pointers[0]) != TEXT_STRINGS
        or last != section.end
    ):
        msg = "the text section isn't laid out as expected"
        raise LinkError(msg)
    return section, pointers


def _check_text(text: Mapping[str, str]) -> None:
    for key, value in text.items():
        for what, item in (("key", key), ("value", value)):
            if not item.isascii() or "\x00" in item or not item.isprintable():
                msg = f"text {what} {item!r}: only printable ASCII is stored"
                raise LinkError(msg)
        if not key or "=" in key:
            msg = f"text key {key!r} must be non-empty and have no '='"
            raise LinkError(msg)


def link_text(image: Image, text: Mapping[str, str]) -> Image:
    """Return `image` with its ``key=value`` text replaced by `text`.

    The strings are stored sorted by ``key=`` bytes, as System Builder does,
    and the container's other sub-sections (such as a panel's widget XML)
    move along byte for byte, each at the next 16-byte boundary. Bytes past
    the new end are left as they are. Raises `LinkError` for a gateway (its
    text section holds more than this rewrites), text that isn't printable
    ASCII, or text that doesn't fit before the next section.
    """
    memory = decode(image)
    section, pointers = _text_layout(image, memory)
    _check_text(text)
    strings = b"".join(
        f"{key}={value}".encode("ascii") + b"\x00"
        for key, value in sorted(text.items(), key=lambda kv: (kv[0] + "=").encode())
    )
    others = [image.read(p, image.u16(p + 1)) for p in pointers[1:]]
    data = bytearray(image.data)
    sub = section.address + TEXT_OFFSET
    blocks = [
        bytes((TEXT_STRINGS,)) + (3 + len(strings)).to_bytes(2) + strings,
        *others,
    ]
    address = sub
    new_pointers = []
    for block in blocks:
        new_pointers.append(address)
        end = address + len(block)
        data[address:end] = block
        address = end
        if block is not blocks[-1]:
            aligned = -(-address // SUB_SECTION_ALIGNMENT) * SUB_SECTION_ALIGNMENT
            data[address:aligned] = bytes((BLANK,)) * (aligned - address)
            address = aligned
    later = [s.address for s in memory.sections.values() if s.address > section.address]
    limit = min(later, default=len(image))
    if address > limit:
        msg = (
            f"the text needs {address - section.address} bytes, but only "
            f"{limit - section.address} fit before the next section at "
            f"0x{limit:04x}"
        )
        raise LinkError(msg)
    base = section.address
    data[base + 1 : base + 3] = (address - base).to_bytes(2)
    for index, pointer in enumerate(new_pointers):
        data[base + 5 + 2 * index : base + 7 + 2 * index] = pointer.to_bytes(2)
    return Image(bytes(data))
