from typing import Final

from dynalite_eeprom import (
    Gateway,
    Panel,
    RecallPreset,
    RelayController,
    SendPacket,
    Sensor,
    Unsupported,
    decode,
)
from dynalite_eeprom.devices import button_records, level_percent
from dynalite_eeprom.report import render

from .builder import BNE, DATA, END, MemoryBuilder, branch, lda_port, ramp, recall, stop

PACKET = bytes.fromhex("1c 14 32 00 00 00 ff")


def panel() -> MemoryBuilder:
    builder = MemoryBuilder()
    builder.text(
        0x3A00,
        {
            "APM1": "Primary Mode",
            "D": "Hall",
            "SN": "0",
            "SW1": "On",
            "SW2": "",
            "T4": "Start probe",
            "T5": "Task 5",
        },
        extra=[b"\x06\x00\x0d<Widgets/>"],
    )
    channels = [(1, 0)] * 14 + [(5, 0), (5, 0), (144, 0)]
    builder.channels(channels)
    on, off = recall(0x10, 1, 0), recall(0x10, 4, 0)
    builder.buttons(
        0x2150,
        [
            [recall(0x0E, 1, 0xC8) + END],
            [
                None,
                recall(0x0F, 2, 0x64) + END,
                ramp(0x0F, 0xFE, 0x1F4) + END,
                stop(0x0F) + END,
            ],
            [lda_port(0x1A, 0x10) + branch(BNE, 0x21DC) + on + END + off + END],
        ],
    )
    builder.indicators(
        0x3200,
        [
            bytes.fromhex("7f 30 11 00 fe ff 00 00"),
            bytes.fromhex("fe ff 20 00 80 ff ff ff"),
        ],
    )
    builder.tasks(11, 0x4400, [PACKET + END, b"\x00", None, b"\x00", b"\x00"])
    return builder


def test_panel() -> None:
    memory = decode(panel().stamp(100).image())
    assert isinstance(memory, Panel)
    assert memory.name == "Hall"
    assert memory.text["SW1"] == "On"
    assert memory.stamp is not None
    ((_, size),) = memory.other_text_sections
    assert size == 0x0D
    assert [c.area for c in memory.channels[14:]] == [5, 5, 144]
    first, second, third = memory.buttons
    assert (first.number, first.label, first.flags) == (1, "On", 0xFE)
    assert second.label == ""  # an empty label
    assert third.label is None  # no label at all
    assert [e.name for e in first.events] == ["press"]
    assert [e.name for e in second.events] == ["short press", "hold", "release"]
    recall_1 = first.events[0].program[0]
    assert isinstance(recall_1, RecallPreset)
    assert (recall_1.channel, recall_1.preset, recall_1.fade_ms) == (0x0E, 1, 2000)
    assert [type(i).__name__ for i in third.events[0].program] == [
        "Op",
        "Branch",
        "RecallPreset",
        "End",
        "RecallPreset",
        "End",
    ]
    assert [(i.number, i.mode, i.option, i.preset) for i in memory.indicators] == [
        (1, 0x30, 0xFF, 1),
        (2, 0xFF, 0xFF, None),
    ]
    assert [
        (i.led, i.lights, i.inactive_level, i.active_level) for i in memory.indicators
    ] == [(True, True, 0x11, 0xFE), (False, False, 0x20, 0x80)]
    # Task 2 is empty, task 3 has no pointer, and task 5 is empty with its
    # default name: all left out. Task 4 is empty but named, so it's kept.
    task, named = memory.tasks
    assert (task.number, task.name) == (1, None)
    assert (named.number, named.name, len(named.program)) == (4, "Start probe", 1)
    assert task.program[0] == SendPacket(
        address=task.program[0].address, raw=PACKET, packet=PACKET
    )
    assert memory.notes == []


def test_panel_without_sections() -> None:
    memory = decode(MemoryBuilder().image())
    assert isinstance(memory, Panel)
    assert (memory.name, memory.buttons, memory.channels, memory.tasks) == (
        None,
        [],
        [],
        [],
    )


def test_broken_sections_become_notes() -> None:
    builder = MemoryBuilder()
    builder.section(0x90, DATA, b"", slot=2, size=0x40)  # no channel list header
    builder.container(3, 0x2150, [0xFFF0], size=0x20)  # button sub-section off the end
    builder.container(4, 0x3200, [0x3210], size=0x20)
    builder.put(0x3210, b"\x01\x00\x38\x40\x00")  # 0x4000 indicators: past the end
    builder.section(0x4400, DATA, b"", slot=11, size=0x20)
    builder.put(0x4414, b"\xff\xf0")  # task table header near the end
    builder.container(0, 0x3A00, [0xFFFE], size=0x20)  # text sub-section off the end
    memory = decode(builder.image())
    assert [note.split(":")[0] for note in memory.notes] == [
        "text",
        "channels",
        "buttons",
        "indicators",
        "tasks",
        "listeners",
    ]


def test_channel_records_must_fit() -> None:
    builder = MemoryBuilder()
    builder.channels([(5, 0)])
    builder.put(0x90 + 0x12, b"\x00\x09")  # claims 9 records in room for 1
    memory = decode(builder.image())
    assert memory.channels == []
    assert memory.notes[0].startswith("channels: 9 channel records")


def test_text_skips_items_that_are_not_key_value() -> None:
    builder = MemoryBuilder()
    builder.section(0x3A20, DATA, b"D=Kitchen\x00junk\x00K=\xe9\x00\xff\xff")
    builder.container(0, 0x3A00, [0x3A20], size=0x40)
    memory = decode(builder.image())
    assert memory.text == {"D": "Kitchen"}


def sensor() -> MemoryBuilder:
    """The deck sensor's motion table, as System Builder showed it."""
    builder = MemoryBuilder(device_code=0xB3, model_id=888, size=0x8000)
    builder.channels([(26, 0), (26, 0)])
    builder.sensor_settings(
        [
            (0xFF, 0xFFFF, None, None),
            (0xFE, 0xFFFF, None, recall(0, 3, 500) + END),
            (0xFE, 30, None, recall(0, 4, 1000) + END),
            (0xEE, 0xFFFF, recall(0, 2, 200) + END, None),
        ],
        timeout=300,
    )
    builder.light_section(
        [
            (0, 100, bytes.fromhex("1c 1a ff 31 00 01 ff") + END),
            (100, 0xFFFF, None),
        ]
    )
    return builder


def test_sensor() -> None:
    memory = decode(sensor().image())
    assert isinstance(memory, Sensor)
    assert memory.motion_area == 26
    assert memory.motion_led is True
    assert memory.no_motion_timeout_s == 300
    light = memory.light
    assert light is not None
    assert (
        light.reporting_min_s,
        light.reporting_max_s,
        light.reporting_delta_lux,
    ) == (
        5,
        30,
        16,
    )
    assert (light.closed_loop_update_ms, light.switch_off_delay_min) == (17000, 15)
    assert (light.decrement_steps, light.increment_steps) == (16, 16)
    assert (light.open_loop_enabled, light.open_loop_update_ms) == (True, 17000)
    dark, bright = light.bands
    assert (dark.number, dark.low_lux, dark.high_lux) == (0, 0, 100)
    assert dark.actions is not None
    assert (bright.low_lux, bright.high_lux, bright.actions) == (100, 0xFFFF, None)
    assert (memory.action_delay_s, memory.resend_inhibit_s) == (10, 30)
    off, medium, low, high = memory.presets
    assert (off.preset, off.enabled, off.on_motion, off.on_no_motion) == (
        1,
        False,
        None,
        None,
    )
    assert (medium.enabled, medium.timeout_s, medium.on_motion) == (True, None, None)
    assert medium.on_no_motion is not None
    first = medium.on_no_motion[0]
    assert isinstance(first, RecallPreset)
    assert (first.preset, first.fade_ms, first.channel) == (3, 5000, 0)
    assert low.timeout_s == 30
    assert high.flags == 0xEE
    assert high.on_motion is not None
    assert high.on_no_motion is None


def test_sensor_led_off_and_missing_sections() -> None:
    builder = sensor()
    builder.put(0x0223, b"\xf8")
    memory = decode(builder.image())
    assert isinstance(memory, Sensor)
    assert memory.motion_led is False
    bare = decode(MemoryBuilder(device_code=0xB3, size=0x8000).image())
    assert isinstance(bare, Sensor)
    assert (bare.motion_area, bare.motion_led, bare.light) == (
        None,
        None,
        None,
    )


def test_sensor_settings_out_of_range() -> None:
    builder = MemoryBuilder(device_code=0xB3, size=0x8000)
    builder.section(
        0x7FFA, DATA, b"\x00\x00\x00", slot=4
    )  # timeout would be past the end
    memory = decode(builder.image())
    assert memory.notes[0].startswith("sensor settings:")


def test_relay_controller() -> None:
    builder = MemoryBuilder(device_code=0x4C, model_id=949, size=0x8000)
    builder.channels([(111, 1), (1, 3)] + [(1, n) for n in range(3, 13)] + [(1, 0)] * 5)
    builder.text(0x2D00, {"D": "Relays 2", "A111": "Exhaust fan"})
    memory = decode(builder.image())
    assert isinstance(memory, RelayController)
    assert len(memory.outputs) == 12
    first, second = memory.outputs[:2]
    assert (first.number, first.channel.area, first.channel.channel) == (1, 111, 1)
    assert first.area_name == "Exhaust fan"
    assert second.area_name is None


def test_relay_controller_of_unknown_model() -> None:
    builder = MemoryBuilder(device_code=0x4C, model_id=1, size=0x8000)
    builder.channels([(5, 1)])
    memory = decode(builder.image())
    assert isinstance(memory, RelayController)
    assert memory.outputs == []
    assert memory.notes == ["outputs: unknown output count for model 1"]


def test_gateway() -> None:
    builder = MemoryBuilder(device_code=0xDC, model_id=837)
    builder.text(
        0x2370, {"CI": "Somewhere", "T1": "Bye"}, extra=[b"\x01\x00\x08secret"]
    )
    builder.section(
        0x0710, DATA, b"", slot=2, size=0x20
    )  # not a channel array on a PDEG
    builder.tasks(19, 0x1600, [PACKET + PACKET + END])
    memory = decode(builder.image())
    assert isinstance(memory, Gateway)
    assert memory.channels == []
    (task,) = memory.tasks
    assert (task.number, task.name, len(task.program)) == (1, "Bye", 3)
    assert len(memory.other_text_sections) == 1


def test_gateway_without_tasks() -> None:
    memory = decode(MemoryBuilder(device_code=0xDC).image())
    assert isinstance(memory, Gateway)
    assert memory.tasks == []


def test_unknown_device_code() -> None:
    memory = decode(MemoryBuilder(device_code=0x64, model_id=1117).image())
    assert isinstance(memory, Unsupported)
    assert memory.notes == ["layout of device code 0x64 isn't known"]


def test_persistent_memory_and_names() -> None:
    builder = panel()
    builder.section(0xFED0, DATA, b"", slot=17, size=0x120)
    builder.put(0xFEF0, b"\xa5").put(0xFFEF, b"\x5a")
    builder.text(
        0x3A00, {"D": "Hall", "PMN0": "index 0", "PMN7": "spare", "PMNx": "no"}
    )
    memory = decode(builder.image())
    assert memory.persistent == {0: 0xA5, 7: 0xFF, 255: 0x5A}
    assert memory.persistent_names == {0: "index 0", 7: "spare"}


def test_no_persistent_memory_section() -> None:
    memory = decode(panel().image())
    assert (memory.persistent, memory.persistent_names) == ({}, {})


def test_listeners() -> None:
    builder = MemoryBuilder()
    builder.tasks(
        11,
        0x4400,
        [END],
        listeners=[
            bytes.fromhex("ff 10 02 35 1c f2 0a 01 00 00 01"),
            bytes.fromhex("ff 20 05 15 1c f5 0a 03 00 00 ff"),
            bytes.fromhex("ff 13 06 ff 00 00 81"),
            bytes.fromhex("ff 99 07 00 1c 00 00 00 00 00 00"),
        ],
    )
    memory = decode(builder.image())
    assert isinstance(memory, Panel)
    start, stop, text, odd = memory.listeners
    assert (start.kind, start.task, start.mask) == ("start", 2, 0x35)
    assert start.matches == [0x1C, 0xF2, None, 0x01, None, 0x00, 0x01]
    assert (stop.kind, stop.task) == ("stop", 5)
    assert text.kind == "start text"
    assert odd.kind == "kind 0x99"


def test_gateway_listeners() -> None:
    builder = MemoryBuilder(device_code=0xDC)
    builder.tasks(
        19, 0x1600, [END], listeners=[bytes.fromhex("ff 10 01 07 5c ee 07 10")]
    )
    memory = decode(builder.image())
    assert isinstance(memory, Gateway)
    (listener,) = memory.listeners
    assert listener.matches == [0x5C, 0xEE, 0x07, 0x10, None, None, None]


def test_button_records() -> None:
    memory = decode(panel().image())  # 17 records: too few for the mirrors
    assert isinstance(memory, Panel)
    assert button_records(memory) is None


# The playroom corridor (parent, fd:10) and the office's child records (fd:9)
# from the test site, with the parent's programs moved to 0x36a0.
UNOCCUPIED = bytes.fromhex("00 fe 00 3c 08 ff 36 a0 02 02 ff ff ff ff ff ff")
OCCUPIED = bytes.fromhex("02 fe ff ff 08 ff 36 ad 03 03 ff ff ff ff ff ff")
CHILD = bytes.fromhex("01 fe 00 1e 08 09 ff ff 00 02 04 06 ff ff ff ff")
CORRIDOR_CODE = recall(0x08, 4, 0x1F4) + END + recall(0x08, 3, 0x64) + END


def cascading_panel() -> MemoryBuilder:
    builder = panel()
    builder.channels([(20, 0)] * 9 + [(19, 0)] + [(1, 0)] * 7)
    return builder.cascading(10, 0x3650, [UNOCCUPIED, OCCUPIED, CHILD], CORRIDOR_CODE)


def test_area_cascading() -> None:
    memory = decode(cascading_panel().image())
    unoccupied, occupied, child = memory.cascading
    assert (unoccupied.role, unoccupied.time_s, unoccupied.channel) == (
        "unoccupied",
        60,
        8,
    )
    assert (unoccupied.presets, unoccupied.parent_channel) == ([(3, 3)], None)
    assert unoccupied.program is not None
    first = unoccupied.program[0]
    assert isinstance(first, RecallPreset)
    assert (first.preset, first.fade_ms, first.channel) == (4, 5000, 8)
    assert (occupied.role, occupied.time_s, occupied.presets) == (
        "occupied",
        None,
        [(4, 4)],
    )
    assert occupied.program is not None
    assert occupied.program[0].address == 0x36AD
    assert (child.role, child.flags, child.time_s) == ("child", 0xFE, 30)
    assert (child.channel, child.parent_channel, child.program) == (8, 9, None)
    assert child.presets == [(1, 3), (5, 7)]
    assert child.presets_text == "1-3, 5-7"
    assert unoccupied.presets_text == "3"


def test_area_cascading_on_a_sensor_and_unknown_types() -> None:
    builder = sensor()
    ranges = bytes.fromhex("00 00 02 02 04 04 06 07")
    builder.cascading(17, 0x7000, [b"\x07" + CHILD[1:8] + ranges])
    memory = decode(builder.image())
    assert isinstance(memory, Sensor)
    (record,) = memory.cascading
    assert record.role == "type 0x07"
    assert record.presets_text == "1, 3, 5, 7-8"


def test_area_cascading_records_must_fit() -> None:
    builder = panel()
    builder.cascading(10, 0x3650, [CHILD])
    builder.put(0x3650 + 0x12, b"\x00\x09")
    memory = decode(builder.image())
    assert memory.cascading == []
    assert memory.notes == ["area cascading: 9 cascading records don't fit in 0x3650"]


TEMPERATURE = bytes.fromhex("00" + "ff" * 12 + "01 fc 00 1e 03 84 02 ff")
"""The plant room panel's temperature section (slot 9) after its header."""


def temperature_panel() -> MemoryBuilder:
    return panel().section(0x0E30, 0x02, TEMPERATURE, slot=9, size=0x20)


def test_panel_temperature() -> None:
    memory = decode(temperature_panel().image())
    assert isinstance(memory, Panel)
    temperature = memory.temperature
    assert temperature is not None
    assert (temperature.broadcast, temperature.flags) == (True, 0xFC)
    assert (temperature.min_trigger_s, temperature.max_trigger_s) == (30, 900)
    assert temperature.delta_tenths == 2
    quiet = decode(temperature_panel().put(0x0E41, b"\xfe").image())
    assert isinstance(quiet, Panel)
    assert quiet.temperature is not None
    assert quiet.temperature.broadcast is False
    bare = decode(panel().image())
    assert isinstance(bare, Panel)
    assert bare.temperature is None


def test_panel_proximity_timeout() -> None:
    body = bytes.fromhex("ff" * 13 + "01 fe 0e 80 0e f6 00 07")
    memory = decode(panel().section(0x0E60, 0x01, body, slot=6, size=0xB4).image())
    assert isinstance(memory, Panel)
    assert memory.proximity_timeout_s == 7
    bare = decode(panel().image())
    assert isinstance(bare, Panel)
    assert bare.proximity_timeout_s is None


def test_panel_lightwash() -> None:
    body = bytes.fromhex("ff" * 13 + "01 ff ff 00 02 ff ff ff ff fe ff ff fe ff fe")
    builder = panel().section(0x0FC0, 0x01, body, slot=5, size=0x22)
    memory = decode(builder.image())
    assert isinstance(memory, Panel)
    assert memory.lightwash is True
    off = decode(builder.put(0x0FD9, b"\xff").image())
    assert isinstance(off, Panel)
    assert off.lightwash is False
    bare = decode(panel().image())
    assert isinstance(bare, Panel)
    assert bare.lightwash is None


IR_SECTION: Final = bytes.fromhex(
    "fe" + "ff" * 12 + "02 ff 00 00 00 c8 00 01 2c 00 00 c8 32 00 00 00 04 65"
)


def ir_sensor() -> MemoryBuilder:
    """The hall sensor's IR, start-up and day rhythm settings (2026-11-30)."""
    builder = sensor()
    builder.channels([(7, 0)] * 21 + [(19, 0)] + [(1, 0)] * 4)
    builder.section(0x0A00, 0x02, IR_SECTION, slot=6, size=0x30)
    builder.section(0x1800, DATA, bytes.fromhex("ff 00 01"), slot=23, size=0x1F4)
    return builder


def test_sensor_ir_start_up_and_day_rhythms() -> None:
    memory = decode(ir_sensor().image())
    assert isinstance(memory, Sensor)
    assert memory.settings is None  # this test sensor has no slot 1
    assert memory.day_rhythm_areas == [19, 1, 1, 1, 1]
    assert memory.ir is not None
    ir = memory.ir
    assert (ir.enabled, ir.preset_fade_ms, ir.switch_fade_ms, ir.ramp_fade_ms) == (
        True,
        2000,
        2000,  # +0x19
        3000,  # +0x16
    )
    assert (ir.ramp_wait_ms, ir.off_preset, ir.ramp_down_level) == (500, 4, 0x65)
    assert level_percent(0x4B) == 30
    lines = render(memory).splitlines()
    assert "day rhythm areas: 19, 1, 1, 1, 1" in lines
    assert (
        "IR: enabled, fades 2 s preset / 2 s switch / 3 s ramp, ramp wait 0.5 s, "
        "off preset 4, ramp down to 40 %"
    ) in lines
    plain = decode(sensor().image())
    assert isinstance(plain, Sensor)
    assert (plain.settings, plain.ir, plain.day_rhythm_areas) == (None, None, [])


def test_panel_temperature_offset_is_signed() -> None:
    memory = decode(temperature_panel().put(0x0E33, b"\xf1").image())
    assert isinstance(memory, Panel)
    assert memory.temperature is not None
    assert memory.temperature.offset_tenths == -15
