"""Lay out panel and sensor programs."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from dynalite_eeprom import Image, Panel, Sensor, changes, decode
from dynalite_eeprom.link import (
    ButtonPrograms,
    LinkError,
    Programs,
    link_buttons,
    link_light_bands,
    link_sensor_presets,
    link_tasks,
    link_text,
)
from dynalite_eeprom.listeners import format_listener, parse_listener
from dynalite_eeprom.syntax import format_program

from .builder import CONTAINER, DATA, END, MemoryBuilder, recall
from .test_devices import PACKET, panel, sensor

if TYPE_CHECKING:
    from collections.abc import Callable

    from dynalite_eeprom.program import Instruction

PANEL_SECTION = 0x2150
NEXT_SECTION = 0x3200


def _image(builder: MemoryBuilder | None = None) -> Image:
    builder = builder or panel()
    # The indicators section marks where the button section must end.
    builder.indicators(NEXT_SECTION, [b"\xff" * 8])
    return builder.image()


def _programs(image: Image) -> list[ButtonPrograms]:
    memory = decode(image)
    assert isinstance(memory, Panel)
    return [
        ButtonPrograms(
            b.flags,
            {e.name: format_program(e.program, memory.channels) for e in b.events},
        )
        for b in memory.buttons
    ]


def test_unchanged_programs_link_to_the_same_bytes() -> None:
    image = _image()
    assert link_buttons(image, _programs(image)).data == image.data


def test_a_longer_program_moves_the_ones_after_it() -> None:
    image = _image()
    programs = _programs(image)
    programs[0] = ButtonPrograms(
        0xFE, {"press": ["RecallPreset(LC=14, P=1, F=2)", "Delay(1)", "Null"]}
    )
    linked = link_buttons(image, programs)
    memory = decode(linked)
    assert isinstance(memory, Panel)
    first, second, _ = memory.buttons
    assert format_program(first.events[0].program) == [
        "RecallPreset(LC=14, P=1, F=2)",
        "Delay(1)",
        "Null",
    ]
    assert second.events[0].address == first.events[0].address + 12 + 3 + 1
    # Every later program kept its meaning at its new address.
    old = decode(image)
    assert isinstance(old, Panel)
    for before, after in zip(old.buttons[1:], memory.buttons[1:], strict=True):
        assert [format_program(e.program) for e in before.events] == [
            format_program(e.program) for e in after.events
        ]
    container_size = linked.u16(PANEL_SECTION + 1)
    assert container_size % 16 == 0


def test_a_shorter_program_leaves_old_bytes_past_the_end() -> None:
    image = _image()
    programs = _programs(image)
    programs[2] = ButtonPrograms(0xFE, {"press": ["Null"]})
    linked = link_buttons(image, programs)
    old_end = PANEL_SECTION + image.u16(PANEL_SECTION + 1)
    new_end = PANEL_SECTION + linked.u16(PANEL_SECTION + 1)
    assert new_end < old_end
    sub_end = 0x2160 + linked.u16(0x2161)
    assert linked.is_blank(sub_end, new_end - sub_end)  # padded to 16
    # Past the new end, the old bytes stay: System Builder doesn't clear them.
    assert linked.data[new_end:old_end] == image.data[new_end:old_end]


def test_events_can_be_added_and_removed() -> None:
    image = _image()
    programs = _programs(image)
    programs[0] = ButtonPrograms(0xF6, {"release": ["StopFade(LC=14)", "Null"]})
    memory = decode(link_buttons(image, programs))
    assert isinstance(memory, Panel)
    first = memory.buttons[0]
    assert first.flags == 0xF6
    assert [e.name for e in first.events] == ["release"]


def test_programs_that_dont_fit() -> None:
    image = _image()
    programs = _programs(image)
    programs[0] = ButtonPrograms(0xFE, {"press": ["INC"] * 0x1100 + ["Null"]})
    with pytest.raises(
        LinkError, match=r"only .* fit before the next section at 0x3200"
    ):
        link_buttons(image, programs)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda p: p.pop(), "the panel has 3 buttons, not 2"),
        (
            lambda p: p.__setitem__(0, ButtonPrograms(0xFE, {"tap": ["Null"]})),
            "button 1: unknown event",
        ),
        (
            lambda p: p.__setitem__(0, ButtonPrograms(0x100, {"press": ["Null"]})),
            "flags 256 don't fit",
        ),
        (
            lambda p: p.__setitem__(1, ButtonPrograms(0xFE, {"hold": ["Bogus"]})),
            "button 2 hold: instruction 1: unknown instruction",
        ),
    ],
)
def test_bad_programs(change: object, message: str) -> None:
    image = _image()
    programs = _programs(image)
    change(programs)  # type: ignore[operator]
    with pytest.raises(LinkError, match=message):
        link_buttons(image, programs)


def test_undecoded_bytes_cant_move() -> None:
    builder = MemoryBuilder()
    builder.channels([(5, 0)] * 2)
    builder.buttons(PANEL_SECTION, [[recall(0, 1, 0) + END], [b"\xab\xcd" + END]])
    image = _image(builder)
    programs = _programs(image)
    assert programs[1].events["press"][0].startswith("Raw(ab cd")
    # Changing only the button after it (or nothing before it) is fine.
    assert link_buttons(image, programs).data == image.data
    programs[0] = ButtonPrograms(0xFE, {"press": ["Delay(1)", "Null"]})
    with pytest.raises(LinkError, match=r"button 2 press: .* can't be moved"):
        link_buttons(image, programs)


def test_fixed_addresses_cant_move() -> None:
    image = _image()
    programs = _programs(image)
    programs[2] = ButtonPrograms(0xFE, {"press": ["INC", "BNE 0x3000", "Null"]})
    written = link_buttons(image, programs)  # a new program: its writer's call
    programs = _programs(written)
    assert programs[2].events["press"][1] == "BNE 0x3000"
    programs[0] = ButtonPrograms(0xFE, {"press": ["Null"]})
    with pytest.raises(LinkError, match=r"button 3 press: .* fixed address"):
        link_buttons(written, programs)


def test_new_position_dependent_programs_are_allowed() -> None:
    image = _image()
    programs = _programs(image)
    programs[0] = ButtonPrograms(0xFE, {"press": ["Raw(ab 01 00)"]})
    linked = link_buttons(image, programs)
    memory = decode(linked)
    assert isinstance(memory, Panel)
    assert format_program(memory.buttons[0].events[0].program) == ["Raw(ab 01 00)"]


def test_not_a_panel_or_no_button_section() -> None:
    sensor = MemoryBuilder(device_code=0xB3, size=0x8000).image()
    with pytest.raises(LinkError, match="only panels"):
        link_buttons(sensor, [])
    with pytest.raises(LinkError, match="no button section"):
        link_buttons(MemoryBuilder().image(), [])


def test_odd_button_sections() -> None:
    plain = MemoryBuilder()
    plain.section(PANEL_SECTION, DATA, b"", slot=3, size=0x20)
    with pytest.raises(LinkError, match="isn't a container"):
        link_buttons(plain.image(), [])
    double = MemoryBuilder()
    double.section(0x2160, DATA, b"", size=0x20)
    double.section(0x2180, DATA, b"", size=0x20)
    double.section(
        PANEL_SECTION, CONTAINER, b"\x00\x02\x21\x60\x21\x80", slot=3, size=0x60
    )
    with pytest.raises(LinkError, match="2 sub-sections, not 1"):
        link_buttons(double.image(), [])


def test_only_changed_bytes_differ() -> None:
    image = _image()
    programs = _programs(image)
    programs[0] = ButtonPrograms(
        0xFE, {"press": ["RecallPreset(LC=14, P=3, F=2)", "Null"]}
    )
    (change,) = changes(image, link_buttons(image, programs))
    assert change.data == b"\x03"


# Tasks.

TASKS = 0x4400


def _task_panel(programs: list[bytes | None] | None = None) -> Image:
    builder = MemoryBuilder()
    if programs is None:  # a panel that has never had tasks
        builder.section(TASKS, 0x02, b"", slot=11, size=0x40)
        builder.put(TASKS + 0x10, bytes.fromhex("01 ff 44 20 44 30"))
        builder.put(TASKS + 0x20, bytes.fromhex("ff 00 00"))
        builder.put(TASKS + 0x30, bytes.fromhex("ff 00 00"))
    else:
        builder.tasks(11, TASKS, programs)
    builder.section(0x4850, 0x01, b"", slot=20, size=0x10)
    return builder.image()


def _tasks(image: Image) -> dict[int, list[str]]:
    memory = decode(image)
    assert isinstance(memory, Panel)
    return {t.number: format_program(t.program) for t in memory.tasks}


def test_unchanged_tasks_link_to_the_same_bytes() -> None:
    image = _task_panel([PACKET + END, END, PACKET + PACKET + END])
    assert link_tasks(image, _tasks(image)).data == image.data


def test_a_panel_without_tasks_stays_empty() -> None:
    image = _task_panel()
    assert link_tasks(image, {}).data == image.data


def test_first_task_on_a_panel_without_tasks() -> None:
    image = _task_panel()
    linked = link_tasks(image, {3: ["Preset(A=5, P=1, F=0)", "Null"]})
    memory = decode(linked)
    assert isinstance(memory, Panel)
    (task,) = memory.tasks
    assert task.number == 3
    assert format_program(task.program) == ["Preset(A=5, P=1, F=0)", "Null"]
    # System Builder's form: 64 entries, a one-byte startup program, then
    # the tasks; the section ends at the last byte.
    assert linked.u16(TASKS + 0x31) == 64
    code = TASKS + 0x40 + 128
    assert linked.u16(TASKS + 0x16) == code
    assert linked.u8(code) == 0
    assert linked.u16(TASKS + 0x40) == code + 1
    assert TASKS + linked.u16(TASKS + 1) == code + 1 + 64 + 7
    assert linked.data[0x10000 - 1] == 0xFF  # nothing else touched


def test_task_edits_and_removal() -> None:
    image = _task_panel([PACKET + END, END, PACKET + END])
    linked = link_tasks(image, {1: ["Delay(1)", "Null"]})
    assert _tasks(linked) == {1: ["Delay(1)", "Null"]}


def test_moved_raw_task_is_refused() -> None:
    image = _task_panel([END, b"\xab\xcd" + END])
    tasks = _tasks(image)
    assert tasks[2][0].startswith("Raw(ab cd")
    assert link_tasks(image, tasks).data == image.data
    with pytest.raises(LinkError, match=r"task 2: .* can't be moved"):
        link_tasks(image, {**tasks, 1: ["INC", "Null"]})


def test_a_new_raw_task_is_allowed() -> None:
    linked = link_tasks(_task_panel(), {2: ["Raw(ab ff 00)"]})
    assert _tasks(linked) == {2: ["Raw(ab ff 00)"]}


@pytest.mark.parametrize(
    ("tasks", "message"),
    [
        ({0: ["Null"], 65: ["Null"]}, "task numbers must be 1-64, not 0, 65"),
        ({1: ["Bogus"]}, "task 1: instruction 1: unknown instruction"),
        ({1: ["INC"] * 0x400}, "only .* fit before the next section at 0x4850"),
    ],
)
def test_bad_tasks(tasks: dict[int, list[str]], message: str) -> None:
    with pytest.raises(LinkError, match=message):
        link_tasks(_task_panel([END]), tasks)


SENSOR_TASKS = 0x2000


def _task_sensor() -> Image:
    """A sensor's empty task section, as every sensor at the test site has.

    ``02 00 40``, then ``01 ff 20 20 20 30`` (listeners at 0x2020, the task
    table at 0x2030, no code) and two empty lists, followed here by another
    section at 0x3000, as on every sensor at the test site.
    """
    builder = sensor()
    builder.section(SENSOR_TASKS, 0x02, b"", slot=19, size=0x40)
    builder.put(SENSOR_TASKS + 0x10, bytes.fromhex("01 ff 20 20 20 30"))
    builder.put(SENSOR_TASKS + 0x20, bytes.fromhex("ff 00 00"))
    builder.put(SENSOR_TASKS + 0x30, bytes.fromhex("ff 00 00"))
    builder.section(0x3000, DATA, b"", slot=20, size=0x10)
    return builder.image()


def test_a_sensor_without_tasks_stays_empty() -> None:
    image = _task_sensor()
    memory = decode(image)
    assert isinstance(memory, Sensor)
    assert (memory.tasks, memory.listeners) == ([], [])
    assert link_tasks(image, {}).data == image.data


def test_first_task_and_listener_on_a_sensor() -> None:
    image = _task_sensor()
    listener = parse_listener("Start(A=19, P=3)", 1)
    linked = link_tasks(image, {1: ["Preset(A=19, P=2, F=1)", "Null"]}, [listener])
    memory = decode(linked)
    assert isinstance(memory, Sensor)
    (task,) = memory.tasks
    assert format_program(task.program) == ["Preset(A=19, P=2, F=1)", "Null"]
    (heard,) = memory.listeners
    assert format_listener(heard) == "Start(A=19, P=3)"
    # Only the task section changed, and it stays before the next section.
    assert all(SENSOR_TASKS <= c.address < 0x3000 for c in changes(image, linked))


def test_sensor_tasks_must_fit_before_the_next_section() -> None:
    with pytest.raises(LinkError, match="fit before the next section at 0x3000"):
        link_tasks(_task_sensor(), {1: ["INC"] * 0x1000})


def test_task_sections_link_tasks_refuses() -> None:
    with pytest.raises(LinkError, match="only panels and sensors"):
        link_tasks(MemoryBuilder(device_code=0x4C, size=0x8000).image(), {})
    with pytest.raises(LinkError, match="the sensor has no task section"):
        link_tasks(MemoryBuilder(device_code=0xB3, size=0x8000).image(), {})
    with pytest.raises(LinkError, match="no task section"):
        link_tasks(MemoryBuilder().image(), {})
    odd = bytearray(_task_panel([END]).data)
    odd[TASKS + 0x14 : TASKS + 0x16] = (0x4440).to_bytes(2)  # table elsewhere
    odd[0x4441:0x4443] = (64).to_bytes(2)
    with pytest.raises(LinkError, match="isn't straight after the listeners"):
        link_tasks(Image(bytes(odd)), {1: ["Null"]})


# Text.


def test_text_moves_the_sub_sections_after_it() -> None:
    builder = MemoryBuilder()
    builder.text(0x3A00, {"D": "Hall", "SW1": "On"}, extra=[b"\x06\x00\x0d<Widgets/>"])
    image = builder.image()
    linked = link_text(image, {"D": "Hall", "SW1": "A much longer label"})
    memory = decode(linked)
    assert memory.text == {"D": "Hall", "SW1": "A much longer label"}
    (widgets,) = memory.other_text_sections
    assert widgets[0] % 16 == 0
    assert linked.read(widgets[0], 13) == b"\x06\x00\x0d<Widgets/>"
    assert 0x3A00 + linked.u16(0x3A01) == widgets[0] + 13
    assert link_text(image, {"SW1": "On", "D": "Hall"}).data == image.data


def test_odd_text_sections_are_refused() -> None:
    plain = MemoryBuilder()
    plain.section(0x3A00, DATA, b"", slot=0, size=0x20)
    with pytest.raises(LinkError, match="isn't a container"):
        link_text(plain.image(), {})
    moved = MemoryBuilder()
    moved.section(0x3A30, DATA, b"D=x\x00")
    moved.container(0, 0x3A00, [0x3A30], size=0x37)
    with pytest.raises(LinkError, match="isn't laid out as expected"):
        link_text(moved.image(), {})


# Sensor programs.

SETTINGS = 0x0220
LIGHT = 0x0600


def _sensor_image(builder: MemoryBuilder | None = None) -> Image:
    return (builder or sensor()).image()


def _sensor_programs(image: Image) -> tuple[list[Programs], list[list[str] | None]]:
    memory = decode(image)
    assert isinstance(memory, Sensor)
    assert memory.light is not None

    def text(program: list[Instruction] | None) -> list[str] | None:
        return None if program is None else format_program(program, memory.channels)

    presets: list[Programs] = [
        (text(p.on_motion), text(p.on_no_motion)) for p in memory.presets
    ]
    return presets, [text(b.actions) for b in memory.light.bands]


def test_sensor_programs_relink_to_the_same_bytes() -> None:
    image = _sensor_image()
    presets, bands = _sensor_programs(image)
    assert link_sensor_presets(image, presets).data == image.data
    assert link_light_bands(image, bands).data == image.data


def test_a_new_preset_program_is_packed_in_order() -> None:
    image = _sensor_image()
    presets, _ = _sensor_programs(image)
    presets[1] = (["RecallPreset(LC=0, P=2, F=1)", "Null"], presets[1][1])
    result = link_sensor_presets(image, presets)
    memory = decode(result)
    assert isinstance(memory, Sensor)
    assert [p.raw[3:].hex() for p in memory.presets[1:]] == [
        "025c0269",  # P2: on motion first, then on no motion
        "ffff0276",
        "0283ffff",
    ]
    end = 0x283 + 13
    assert result.u16(SETTINGS + 1) == end - SETTINGS
    assert _sensor_programs(result)[0][1][0] == [
        "RecallPreset(LC=0, P=2, F=1)  // area 26",
        "Null",
    ]


def test_shorter_preset_programs_leave_the_old_bytes_past_the_end() -> None:
    image = _sensor_image()
    presets, _ = _sensor_programs(image)
    presets[3] = (None, None)
    result = link_sensor_presets(image, presets)
    assert result.u16(SETTINGS + 1) == 0x276 - SETTINGS
    assert result.data[0x276:0x283] == image.data[0x276:0x283]


def test_band_actions_relink() -> None:
    image = _sensor_image()
    _, bands = _sensor_programs(image)
    result = link_light_bands(image, [None, ["RecallPreset(LC=0, P=4, F=1)", "Null"]])
    memory = decode(result)
    assert isinstance(memory, Sensor)
    assert memory.light is not None
    dark, bright = memory.light.bands
    assert dark.actions is None
    assert bright.actions is not None
    assert result.u16(LIGHT + 1) == 0x64C + 13 - LIGHT
    assert link_light_bands(result, [bands[0], None]).u16(LIGHT + 1) == 0x654 - LIGHT


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda p: p.pop(), "expected programs for 4 presets, not 3"),
        (lambda p: p.__setitem__(1, (None,)), "preset 2: expected 2 programs"),
        (
            lambda p: p.__setitem__(0, (["Null"], None)),
            "preset 1 was never set up, so it can't have programs",
        ),
        (lambda p: p.__setitem__(1, (["Bogus"], None)), "preset 2: instruction 1"),
        (
            lambda p: p.__setitem__(1, (["Null"] * 0x400, None)),
            "the preset programs need 1050 bytes, but only 932 fit",
        ),
    ],
)
def test_bad_preset_programs(
    change: Callable[[list[Programs]], object], message: str
) -> None:
    image = _sensor_image()
    presets, _ = _sensor_programs(_sensor_image())
    change(presets)
    with pytest.raises(LinkError, match=message):
        link_sensor_presets(image, presets)


def test_a_fixed_address_program_cant_move() -> None:
    builder = sensor()
    jump = bytes.fromhex("30 40 1a 00 55 60 02 60") + END  # branches to 0x0260
    builder.sensor_settings(
        [(0xFE, 0xFFFF, None, None), (0xFE, 0xFFFF, jump, None)], timeout=300
    )
    image = builder.image()
    presets, _ = _sensor_programs(image)
    presets[0] = (["Null"], None)
    with pytest.raises(LinkError, match="preset 2: a program branches to a fixed"):
        link_sensor_presets(image, presets)


def test_sensor_linkers_need_a_sensor() -> None:
    with pytest.raises(LinkError, match="only sensors"):
        link_sensor_presets(_image(), [])
    bare = MemoryBuilder(device_code=0xB3, size=0x8000).image()
    with pytest.raises(LinkError, match="no settings section"):
        link_sensor_presets(bare, [])
    with pytest.raises(LinkError, match="no light detector section"):
        link_light_bands(bare, [])


def test_bands_must_end_the_light_section() -> None:
    builder = sensor()
    builder.put(LIGHT + 0x12, (0x0640).to_bytes(2))  # closed loop after open loop
    with pytest.raises(LinkError, match="open-loop settings aren't the last part"):
        link_light_bands(builder.image(), [None, None])


def _listener_panel() -> Image:
    builder = MemoryBuilder()
    start = bytes.fromhex("ff 10 01 15 1c f1 0a 00 00 00 ff")
    builder.tasks(11, TASKS, [PACKET + END, END], listeners=[start])
    builder.section(0x4850, 0x01, b"", slot=20, size=0x10)
    return builder.image()


def test_listeners_relink_to_the_same_bytes() -> None:
    image = _listener_panel()
    memory = decode(image)
    assert isinstance(memory, Panel)
    entries = [listener.raw for listener in memory.listeners]
    assert link_tasks(image, _tasks(image), entries).data == image.data


def test_added_listeners_move_the_task_table_and_code() -> None:
    image = _listener_panel()
    tasks = _tasks(image)
    entries = [
        parse_listener("Start(A=241, P=1)", 1),
        parse_listener("Stop(A=241, P=4)", 1),
        parse_listener("Start(A=7, P=3)", 2),
    ]
    linked = link_tasks(image, tasks, entries)
    memory = decode(linked)
    assert isinstance(memory, Panel)
    assert [format_listener(listener) for listener in memory.listeners] == [
        "Start(A=241, P=1)",
        "Stop(A=241, P=4)",
        "Start(A=7, P=3)",
    ]
    assert _tasks(linked) == tasks
    table = TASKS + 0x30 + 3 * 16
    assert linked.u16(TASKS + 0x14) == table
    assert linked.data[table : table + 3] == b"\xff\x00\x40"
    assert linked.u16(TASKS + 0x16) == table + 0x10 + 128
    # Removing them all moves everything back.
    emptied = link_tasks(linked, tasks, [])
    assert emptied.u16(TASKS + 0x14) == TASKS + 0x30
    assert _tasks(emptied) == tasks


def test_a_listener_on_a_panel_without_tasks() -> None:
    linked = link_tasks(_task_panel(), {}, [parse_listener("Start(A=5, P=1)", 1)])
    memory = decode(linked)
    assert isinstance(memory, Panel)
    assert [listener.task for listener in memory.listeners] == [1]
    assert linked.u16(TASKS + 0x41) == 64  # the table, after one entry


def test_bad_listener_entries() -> None:
    with pytest.raises(LinkError, match="listener entries are 16 bytes"):
        link_tasks(_listener_panel(), {}, [b"\x00" * 16])
    with pytest.raises(LinkError, match="listener entries are 16 bytes"):
        link_tasks(_listener_panel(), {}, [b"\xff" * 8])


def test_a_panel_without_tasks_or_listeners_stays_empty() -> None:
    image = _task_panel()
    assert link_tasks(image, {}, []).data == image.data
