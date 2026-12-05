"""Lay out programs: assemble, pack, and rewrite pointers and sizes.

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

Sensors keep their programs the same way, without a container: the
settings section (slot 4) has one 7-byte record per preset from +0x20
(``FLAGS TIMEOUT16 ON_MOTION16 ON_NO_MOTION16``), and the light section
(slot 5) one 6-byte record per band (``LOW16 ACTIONS16 HIGH16``) 0x10 into
its open-loop part. The programs follow the records in record order, and
the section ends at the last program byte. All 12 sensors at the test site
follow this.

Past the container's end, up to the next section in the directory, is
space System Builder leaves alone: when programs shrink it doesn't clear
what was there, and when they grow it writes over it. The linker does the
same, so a write only changes the bytes that differ.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final

from .container import Section, container_pointers
from .devices import (
    BUTTON_RECORD,
    BUTTON_SLOT,
    EVENT_NAMES,
    LIGHT_DETECTOR_SLOT,
    SENSOR_SETTINGS_SLOT,
    SENSOR_TASK_SLOT,
    DeviceMemory,
    Gateway,
    Panel,
    Sensor,
    decode,
)
from .devices import (
    CLOSED_LOOP_PRESET as CLOSED_LOOP_RECORD,
)
from .image import BLANK, NO_POINTER, DecodeError, Image
from .syntax import ProgramSyntaxError, assemble, format_program, position_dependent

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from .program import Instruction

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


def _task_layout(image: Image, memory: Panel | Sensor) -> _TaskLayout:
    slot = TASK_SLOT if isinstance(memory, Panel) else SENSOR_TASK_SLOT
    section = memory.sections.get(slot)
    if section is None:
        kind = "panel" if isinstance(memory, Panel) else "sensor"
        msg = f"the {kind} has no task section"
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


def _listener_entries(
    image: Image, layout: _TaskLayout, listeners: Sequence[bytes] | None
) -> Sequence[bytes]:
    """Return the listener entries to write: the old ones, or `listeners`."""
    if layout.table != (
        layout.listeners + LIST_HEADER + LISTENER_ENTRY * layout.listener_count
    ):
        msg = "the task table isn't straight after the listeners"
        raise LinkError(msg)
    if listeners is None:
        first = layout.listeners + LIST_HEADER
        return [
            image.read(first + LISTENER_ENTRY * i, LISTENER_ENTRY)
            for i in range(layout.listener_count)
        ]
    for listener in listeners:
        if len(listener) != LISTENER_ENTRY or listener[0] != BLANK:
            msg = (
                f"listener entries are 16 bytes starting 0xFF, not {listener.hex(' ')}"
            )
            raise LinkError(msg)
    return listeners


def _pack_tasks(
    tasks: Mapping[int, Sequence[str]],
    old: Sequence[tuple[int, bytes]],
    startup: bytes,
    count: int,
    code_start: int,
) -> tuple[bytes, bytes]:
    """Assemble the tasks after the startup program; return the table and code."""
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
    return bytes(pointers), bytes(code)


def link_tasks(
    image: Image,
    tasks: Mapping[int, Sequence[str]],
    listeners: Sequence[bytes] | None = None,
) -> Image:
    """Return `image` with the panel's or sensor's tasks laid out anew.

    `tasks` maps task numbers (1-64) to program text; tasks not in it are
    left empty (``Null``). `listeners` gives the listener entries (16 bytes
    each, see `listeners.entry`), or None to keep them as they are; the task
    table and code follow them, as System Builder lays them out. The startup
    program is kept as it is. A panel without tasks gets System Builder's
    64-entry table. Raises `LinkError` for a task number out of range, a
    program that doesn't assemble, a malformed listener entry, or tasks that
    don't fit before the next section.

    Sensors keep their task section at slot 19 in the panels' format.
    Whether a sensor runs tasks is untested on hardware, so `compile_config`
    doesn't link them yet.
    """
    memory = decode(image)
    if not isinstance(memory, Panel | Sensor):
        msg = "only panels and sensors are supported"
        raise LinkError(msg)
    layout = _task_layout(image, memory)
    if bad := [n for n in tasks if not 1 <= n <= TASK_COUNT]:
        msg = f"task numbers must be 1-{TASK_COUNT}, not {', '.join(map(str, bad))}"
        raise LinkError(msg)
    entries = _listener_entries(image, layout, listeners)
    startup, old = _old_tasks(image, layout)
    if layout.code is None and not tasks and not entries:
        return image  # still no tasks or listeners: leave the empty form alone
    count = max(layout.count, TASK_COUNT)
    table = layout.listeners + LIST_HEADER + LISTENER_ENTRY * len(entries)
    code_start = table + LIST_HEADER + 2 * count
    pointers, code = _pack_tasks(tasks, old, startup, count, code_start)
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
    data[base + 0x14 : base + 0x16] = table.to_bytes(2)
    data[base + 0x16 : base + 0x18] = code_start.to_bytes(2)
    data[layout.listeners + 1 : layout.listeners + 3] = len(entries).to_bytes(2)
    data[layout.listeners + LIST_HEADER : table] = b"".join(entries)
    data[table : table + LIST_HEADER] = image.read(layout.table, LIST_HEADER)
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


# Sensor programs.

PRESET_RECORD: Final = 7
"""A sensor preset record: ``FLAGS TIMEOUT16 ON_MOTION16 ON_NO_MOTION16``."""
PRESET_POINTERS: Final = (3, 5)
BAND_RECORD: Final = 6
"""A light band record: ``LOW16 ACTIONS16 HIGH16``."""
BAND_POINTERS: Final = (2,)

type Programs = Sequence[Sequence[str] | None]
"""One program (or None for no program) per pointer in a record."""


@dataclass(frozen=True, slots=True)
class _Records:
    """A table of records whose programs follow it, ending its section."""

    section: Section
    records: int
    size: int
    pointers: tuple[int, ...]
    count: int
    limit: int
    name: str
    """What a record is called in errors: ``preset`` or ``band``."""
    first: int
    """The number of the first record (presets count from 1, bands from 0)."""

    @property
    def code(self) -> int:
        return self.records + self.size * self.count


def _old_sensor_programs(
    image: Image, table: _Records, programs: Sequence[Sequence[Instruction] | None]
) -> list[tuple[int, bytes] | None]:
    """Each pointer's old address and program bytes, in record order."""
    old: list[tuple[int, bytes] | None] = []
    found = iter(programs)
    for index in range(table.count):
        for offset in table.pointers:
            pointer = image.u16(table.records + table.size * index + offset)
            program = next(found)
            if pointer == NO_POINTER or program is None:
                old.append(None)
            else:
                old.append((pointer, b"".join(i.raw for i in program)))
    return old


def _link_records(
    image: Image,
    table: _Records,
    programs: Sequence[Programs],
    old: Sequence[tuple[int, bytes] | None],
) -> Image:
    """Pack the programs after the records, point at them, and size the section."""
    if len(programs) != table.count:
        msg = f"expected programs for {table.count} {table.name}s, not {len(programs)}"
        raise LinkError(msg)
    data = bytearray(image.data)
    code = bytearray()
    previous = iter(old)
    for index, slots in enumerate(programs):
        number = table.first + index
        if len(slots) != len(table.pointers):
            msg = f"{table.name} {number}: expected {len(table.pointers)} programs"
            raise LinkError(msg)
        record = table.records + table.size * index
        for offset, lines in zip(table.pointers, slots, strict=True):
            before = next(previous)
            pointer = NO_POINTER
            if lines is not None:
                pointer = table.code + len(code)
                try:
                    program = assemble(lines, pointer)
                    moved = _moves(lines, pointer, before)
                except ProgramSyntaxError as error:
                    msg = f"{table.name} {number}: {error}"
                    raise LinkError(msg) from error
                if moved:
                    msg = (
                        f"{table.name} {number}: a program branches to a fixed "
                        "address or has undecoded bytes, so it can't be moved"
                    )
                    raise LinkError(msg)
                code += program
            data[record + offset : record + offset + 2] = pointer.to_bytes(2)
    end = table.code + len(code)
    if end > table.limit:
        msg = (
            f"the {table.name} programs need {len(code)} bytes, but only "
            f"{table.limit - table.code} fit before the next section at "
            f"0x{table.limit:04x}"
        )
        raise LinkError(msg)
    # As on panels, bytes past the new end are left as they were.
    data[table.code : end] = code
    base = table.section.address
    data[base + 1 : base + 3] = (end - base).to_bytes(2)
    return Image(bytes(data))


def _limit(memory: DeviceMemory, section: Section, image: Image) -> int:
    later = [s.address for s in memory.sections.values() if s.address > section.address]
    return min(later, default=len(image))


def _sensor(image: Image) -> Sensor:
    memory = decode(image)
    if not isinstance(memory, Sensor):
        msg = "only sensors have motion presets and light bands"
        raise LinkError(msg)
    return memory


def link_sensor_presets(image: Image, presets: Sequence[Programs]) -> Image:
    """Return `image` with the sensor's preset programs laid out anew.

    `presets` gives each preset's (on motion, on no motion) programs, None
    for no action. System Builder packs them straight after the preset
    records, in preset order and on motion first, and the settings section
    ends at the last program byte: every sensor at the test site follows
    this. A preset that was never set up (its record blank) can't have
    programs; one whose actions are disabled keeps them.
    """
    memory = _sensor(image)
    section = memory.sections.get(SENSOR_SETTINGS_SLOT)
    if section is None or memory.motion_led is None:
        msg = "the sensor has no settings section"
        raise LinkError(msg)
    for preset, slots in zip(memory.presets, presets, strict=False):
        if preset.blank and any(lines is not None for lines in slots):
            msg = f"preset {preset.preset} was never set up, so it can't have programs"
            raise LinkError(msg)
    table = _Records(
        section=section,
        records=section.address + 0x20,
        size=PRESET_RECORD,
        pointers=PRESET_POINTERS,
        count=len(memory.presets),
        limit=_limit(memory, section, image),
        name="preset",
        first=1,
    )
    found = [
        p for preset in memory.presets for p in (preset.on_motion, preset.on_no_motion)
    ]
    return _link_records(
        image, table, presets, _old_sensor_programs(image, table, found)
    )


def link_light_bands(image: Image, bands: Sequence[Sequence[str] | None]) -> Image:
    """Return `image` with the light bands' action programs laid out anew.

    `bands` gives each band's actions (None for none). They go straight
    after the band records, at the end of the light section (the open-loop
    sub-section is its last part); the number of bands stays as it is.
    """
    memory = _sensor(image)
    section = memory.sections.get(LIGHT_DETECTOR_SLOT)
    if section is None or memory.light is None:
        msg = "the sensor has no light detector section"
        raise LinkError(msg)
    closed = image.u16(section.address + 0x12)
    open_loop = image.u16(section.address + 0x14)
    if open_loop < closed:
        msg = "the open-loop settings aren't the last part of the light section"
        raise LinkError(msg)
    table = _Records(
        section=section,
        records=open_loop + 0x10,
        size=BAND_RECORD,
        pointers=BAND_POINTERS,
        count=len(memory.light.bands),
        limit=_limit(memory, section, image),
        name="band",
        first=0,
    )
    found = [band.actions for band in memory.light.bands]
    return _link_records(
        image,
        table,
        [(lines,) for lines in bands],
        _old_sensor_programs(image, table, found),
    )


CLOSED_LOOP_DEFAULT: Final = bytes.fromhex(
    "fe 00 ff 00 ff 00 ff 00 01 90 02 58 01 b8 ff ff"
)
"""The closed-loop preset System Builder adds: enabled, no override, levels
0-100 %, target 400 lux, switch off at 600 and on at 440 (2026-12-01)."""
NEW_BAND: Final = bytes.fromhex("00 00 ff ff ff ff")
"""A band System Builder adds: 0 to 65535 lux, no action (2026-12-01)."""
NEW_PRESET: Final = b"\xff" * PRESET_RECORD
OPEN_LOOP_HEADER: Final = 0x0D
"""The open-loop settings' bytes System Builder moves (+0x0D-+0x0F stay)."""
"""A motion preset that isn't set up."""


def _relink(
    image: bytes,
    table: _Records,
    kept: Sequence[tuple[tuple[int, bytes] | None, Sequence[Instruction] | None]],
) -> Image:
    """Lay out the kept programs (and none for new records) after the records.

    `kept` gives each kept pointer's old (address, bytes) and program, in
    record order; records past them get no programs.
    """
    per_record = len(table.pointers)
    programs: list[tuple[list[str] | None, ...]] = []
    old: list[tuple[int, bytes] | None] = []
    for index in range(table.count):
        slots = kept[index * per_record : (index + 1) * per_record]
        if not slots:
            slots = [(None, None)] * per_record
        programs.append(
            tuple(None if p is None else format_program(p) for _, p in slots)
        )
        old.extend(before for before, _ in slots)
    return _link_records(Image(image), table, programs, old)


def _kept_programs(
    image: Image, table: _Records, programs: Sequence[Sequence[Instruction] | None]
) -> list[tuple[tuple[int, bytes] | None, Sequence[Instruction] | None]]:
    return list(
        zip(_old_sensor_programs(image, table, programs), programs, strict=True)
    )


def resize_sensor_presets(image: Image, count: int) -> Image:
    """Return `image` with `count` motion presets, as System Builder lays them out.

    New presets are added blank (not set up), removed ones are dropped from
    the end, and the programs of the rest are packed after the records
    again. System Builder does the same when the area's number of presets
    changes (2026-12-01).
    """
    memory = _sensor(image)
    section = memory.sections.get(SENSOR_SETTINGS_SLOT)
    if section is None or memory.motion_led is None:
        msg = "the sensor has no settings section"
        raise LinkError(msg)
    records = section.address + 0x20
    old_table = _Records(
        section,
        records,
        PRESET_RECORD,
        PRESET_POINTERS,
        len(memory.presets),
        _limit(memory, section, image),
        "preset",
        1,
    )
    found = [
        p for preset in memory.presets for p in (preset.on_motion, preset.on_no_motion)
    ]
    kept = _kept_programs(image, old_table, found)[: 2 * count]
    data = bytearray(image.data)
    data[section.address + 0x12 : section.address + 0x14] = count.to_bytes(2)
    for index in range(len(memory.presets), count):
        at = records + PRESET_RECORD * index
        data[at : at + PRESET_RECORD] = NEW_PRESET
    table = replace(old_table, count=count)
    return _relink(bytes(data), table, kept)


def resize_light_bands(image: Image, count: int) -> Image:
    """Return `image` with `count` open-loop light bands.

    A new band covers 0-65535 lux with no action, as System Builder adds
    one; bands are dropped from the end; the band programs are packed
    after the records again.
    """
    memory = _sensor(image)
    section = memory.sections.get(LIGHT_DETECTOR_SLOT)
    if section is None or memory.light is None:
        msg = "the sensor has no light detector section"
        raise LinkError(msg)
    open_loop = image.u16(section.address + 0x14)
    old_table = _Records(
        section,
        open_loop + 0x10,
        BAND_RECORD,
        BAND_POINTERS,
        len(memory.light.bands),
        _limit(memory, section, image),
        "band",
        0,
    )
    kept = _kept_programs(image, old_table, [b.actions for b in memory.light.bands])
    data = bytearray(image.data)
    data[open_loop + 1 : open_loop + 3] = count.to_bytes(2)
    for index in range(len(memory.light.bands), count):
        at = open_loop + 0x10 + BAND_RECORD * index
        data[at : at + BAND_RECORD] = NEW_BAND
    return _relink(bytes(data), replace(old_table, count=count), kept[:count])


def resize_closed_loop_presets(image: Image, count: int) -> Image:
    """Return `image` with `count` closed-loop presets.

    The closed-loop records come just before the open-loop part, so that
    part moves along by 16 bytes a record, with its band programs laid out
    after it again, as System Builder does (2026-12-01). New presets get
    System Builder's defaults; presets are dropped from the end.
    """
    memory = _sensor(image)
    section = memory.sections.get(LIGHT_DETECTOR_SLOT)
    if section is None or memory.light is None:
        msg = "the sensor has no light detector section"
        raise LinkError(msg)
    closed = image.u16(section.address + 0x12)
    open_loop = image.u16(section.address + 0x14)
    before = len(memory.light.closed_loop_presets)
    if open_loop != closed + 0x10 + CLOSED_LOOP_RECORD * before:
        msg = "the open-loop settings don't follow the closed-loop presets"
        raise LinkError(msg)
    bands = memory.light.bands
    old_table = _Records(
        section,
        open_loop + 0x10,
        BAND_RECORD,
        BAND_POINTERS,
        len(bands),
        _limit(memory, section, image),
        "band",
        0,
    )
    kept = _kept_programs(image, old_table, [b.actions for b in bands])
    # System Builder moves the open-loop settings' first 13 bytes and the
    # band records; it leaves the three bytes between them as they were.
    header = image.data[open_loop : open_loop + OPEN_LOOP_HEADER]
    band_records = image.data[
        open_loop + 0x10 : open_loop + 0x10 + BAND_RECORD * len(bands)
    ]
    moved = closed + 0x10 + CLOSED_LOOP_RECORD * count
    data = bytearray(image.data)
    data[closed + 1 : closed + 3] = count.to_bytes(2)
    for index in range(before, count):
        at = closed + 0x10 + CLOSED_LOOP_RECORD * index
        data[at : at + CLOSED_LOOP_RECORD] = CLOSED_LOOP_DEFAULT
    data[moved : moved + OPEN_LOOP_HEADER] = header
    data[moved + 0x10 : moved + 0x10 + len(band_records)] = band_records
    data[section.address + 0x14 : section.address + 0x16] = moved.to_bytes(2)
    table = replace(old_table, records=moved + 0x10)
    return _relink(bytes(data), table, kept)
