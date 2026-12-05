"""Export configuration as YAML and compile it back."""

from __future__ import annotations

import io
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

import pytest
import yaml

from dynalite_eeprom import (
    Change,
    EncodeError,
    Image,
    Panel,
    RelayController,
    Sensor,
    changes,
    decode,
    encode,
)
from dynalite_eeprom.cli import EXIT_ERROR, EXIT_OK, run
from dynalite_eeprom.config import (
    ConfigError,
    Data,
    compare,
    compile_config,
    export,
    load,
    to_config,
)
from dynalite_eeprom.devices import SENSOR_SETTINGS_SLOT, button_records
from dynalite_eeprom.functions import expand
from dynalite_eeprom.link import (
    LinkError,
    resize_closed_loop_presets,
    resize_light_bands,
    resize_sensor_presets,
)
from dynalite_eeprom.report import render
from dynalite_eeprom.site import AreaName

from .builder import DATA, END, MemoryBuilder, recall
from .test_devices import (
    PACKET,
    TEMPERATURE,
    cascading_panel,
    ir_sensor,
    panel,
    sensor,
    temperature_panel,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


def _panel_with_everything() -> MemoryBuilder:
    builder = panel()
    builder.section(0xFED0, DATA, b"", slot=17, size=0x120)
    builder.put(0xFEF0, b"\xa5")
    builder.tasks(
        11,
        0x4400,
        [PACKET + END],
        listeners=[bytes.fromhex("ff 10 01 15 1c f1 0a 00 00 00 ff")],
    )
    builder.text(0x3A00, {"D": "Hall", "SW1": "On", "T1": "Bye", "PMN0": "index 0"})
    return builder.stamp(1)


def _relay_controller() -> MemoryBuilder:
    builder = MemoryBuilder(device_code=0x4C, model_id=949, size=0x8000)
    builder.channels([(111, 1)] + [(1, n) for n in range(2, 13)])
    return builder.text(0x2D00, {"D": "Relays", "A111": "Exhaust fan"})


def _gateway() -> MemoryBuilder:
    builder = MemoryBuilder(device_code=0xDC, model_id=837)
    return builder.tasks(
        19, 0x1600, [PACKET + END], listeners=[bytes.fromhex("ff 10 01 07 5c ee")]
    )


def _task_sensor() -> MemoryBuilder:
    """A sensor with one task and a listener in its task section (slot 19)."""
    return sensor().tasks(
        19,
        0x2000,
        [PACKET + END],
        listeners=[bytes.fromhex("ff 10 01 15 1c f1 0a 00 00 00 ff")],
    )


def _unsupported() -> MemoryBuilder:
    return MemoryBuilder(device_code=0x64, model_id=1117)


def _bare_sensor() -> MemoryBuilder:
    return MemoryBuilder(device_code=0xB3, size=0x8000)


BUILDERS: list[Callable[[], MemoryBuilder]] = [
    _panel_with_everything,
    cascading_panel,
    temperature_panel,
    sensor,
    ir_sensor,
    _task_sensor,
    _bare_sensor,
    _relay_controller,
    _gateway,
    _unsupported,
]


def _document(image: Image) -> Data:
    return load(export(decode(image)))


@pytest.mark.parametrize("builder", BUILDERS)
def test_unchanged_document_compiles_to_the_same_image(
    builder: Callable[[], MemoryBuilder],
) -> None:
    image = builder().image()
    result = compile_config(_document(image), image, stamp=NOW)
    assert result.data == image.data  # and the stamp isn't touched


def test_export_shows_the_device() -> None:
    text = export(decode(_panel_with_everything().image()))
    assert text.startswith("# Device 0xfd box 7 (Hall), exported by dynalite-eeprom.\n")
    data = yaml.safe_load(text)
    assert data["device"] == {
        "code": 0xFD,
        "box": 7,
        "model": 864,
        "firmware": "3.23",
        "pcb": "2.3",
        "kind": "Panel",
    }
    assert "code: 0xfd" in text
    assert "- {index: 0, area: 1, channel: 0, join: 0xff, role: native}" in text
    assert data["programmed"] == "2025-01-01T00:00:01+00:00"
    assert data["persistent"] == {0: {"value": 0xA5, "name": "index 0"}}
    first, second = data["panel"]["buttons"][:2]
    assert first["label"] == "On"
    assert first["function"] == {
        "name": "RecallUserPreset",
        "area": 5,
        "preset": 1,
        "fade": 2,
        "lc": 14,
    }
    assert (
        "function: {name: RecallUserPreset, area: 5, preset: 1, fade: 2, lc: 14}"
        in text
    )
    assert second["events"] == {
        "short press": ["RecallPreset(LC=15, P=2, F=1)  // area 5", "Null"],
        "hold": ["RampToLevel(LC=15, L=100%, T=5)  // area 5", "Null"],
        "release": ["StopFade(LC=15)  // area 5", "Null"],
    }
    (task,) = data["panel"]["tasks"]
    assert (task["number"], task["name"]) == (1, "Bye")
    (listener,) = data["panel"]["listeners"]
    assert listener == {"task": 1, "listen": "Start(A=241, P=1)"}


def test_export_function_with_dynet_mute() -> None:
    builder = MemoryBuilder()
    builder.channels([(5, 0)])
    builder.buttons(0x2000, [[recall(0, 1, 0, join=0xDF) + END]])
    text = export(decode(builder.image()))
    assert (
        "function: {name: RecallUserPreset, area: 5, preset: 1, fade: 0, "
        "dynet_mute: true, lc: 0}" in text
    )


def test_export_sensor() -> None:
    data = _document(sensor().image())
    settings = data["sensor"]
    assert isinstance(settings, dict)
    off, medium, low, _ = settings["presets"]
    assert off == {"preset": 1, "enabled": False}
    assert medium["timeout_s"] == "global"
    assert medium["on_motion"] is None
    assert low["timeout_s"] == 30
    assert settings["light"]["bands"][1]["actions"] is None


def test_export_sensor_tasks() -> None:
    sensor_data = _document(_task_sensor().image())["sensor"]
    assert isinstance(sensor_data, dict)
    (task,) = sensor_data["tasks"]
    assert task["number"] == 1
    assert task["program"] is not None
    assert sensor_data["listeners"] == [{"task": 1, "listen": "Start(A=241, P=1)"}]
    assert "tasks:" in render(decode(_task_sensor().image()))
    bare = _document(sensor().image())["sensor"]
    assert isinstance(bare, dict)
    assert (bare["tasks"], bare["listeners"]) == ([], [])


def test_sensor_task_and_listener_edits() -> None:
    image = _task_sensor().image()
    data = _document(image)
    sensor_data = data["sensor"]
    assert isinstance(sensor_data, dict)
    sensor_data["tasks"] = [
        {"number": 1, "program": ["Preset(A=19, P=2, F=1)", "Null"]},
        {"number": 2, "program": ["Delay(1)", "Null"]},
    ]
    sensor_data["listeners"] = [{"task": 2, "listen": "Start(A=19, P=3)"}]
    result = compile_config(data, image, stamp=NOW)
    memory = decode(result)
    assert isinstance(memory, Sensor)
    assert [t.number for t in memory.tasks] == [1, 2]
    edited = to_config(memory)["sensor"]
    assert isinstance(edited, dict)
    assert edited["listeners"] == [{"task": 2, "listen": "Start(A=19, P=3)"}]
    # Only the new stamp, and the names the document left out.
    assert [d.path for d in compare(data, memory)] == [
        "programmed",
        "sensor.tasks[0].name",
        "sensor.tasks[1].name",
    ]


def test_the_device_tasks_are_kept_when_only_listeners_are_given() -> None:
    image = _task_sensor().image()
    data = _document(image)
    del data["sensor"]["tasks"]  # type: ignore[attr-defined]
    data["sensor"]["listeners"] = []  # type: ignore[index]
    memory = decode(compile_config(data, image))
    assert isinstance(memory, Sensor)
    assert ([t.number for t in memory.tasks], memory.listeners) == ([1], [])
    data = _document(image)
    del data["sensor"]["listeners"]  # type: ignore[attr-defined]
    data["sensor"]["tasks"] = []  # type: ignore[index]
    memory = decode(compile_config(data, image))
    assert isinstance(memory, Sensor)
    assert (memory.tasks, len(memory.listeners)) == ([], 1)


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        ("tasks", "nope", "sensor.tasks: expected a list of tasks"),
        ("listeners", [{"task": 1}], r"sensor.listeners\[0\]: expected task"),
    ],
)
def test_bad_sensor_tasks(key: str, value: object, message: str) -> None:
    image = _task_sensor().image()
    data = _document(image)
    data["sensor"][key] = value  # type: ignore[index]
    with pytest.raises(ConfigError, match=message):
        compile_config(data, image)


def test_a_sensor_without_a_task_section_ignores_empty_tasks() -> None:
    image = _bare_sensor().image()
    data = _document(image)
    assert data["sensor"]["tasks"] == []  # type: ignore[index]
    assert compile_config(data, image).data == image.data


def test_documents_without_sensor_tasks_still_compile() -> None:
    image = _task_sensor().image()
    data = _document(image)
    del data["sensor"]["tasks"]  # type: ignore[attr-defined]
    del data["sensor"]["listeners"]  # type: ignore[attr-defined]
    assert compile_config(data, image).data == image.data
    # Drift checks still list them, as only on the device.
    assert [(d.path, d.note) for d in compare(data, decode(image))] == [
        ("sensor.tasks", "missing"),
        ("sensor.listeners", "missing"),
    ]


def test_export_relay_controller_and_notes() -> None:
    data = _document(_relay_controller().image())
    outputs = data["relay_controller"]["outputs"]  # type: ignore[index]
    assert outputs[0] == {"number": 1, "area": 111, "channel": 1, "join": 0xFF}
    assert _document(_relay_controller().image())["text"] == {
        "A111": "Exhaust fan"  # area names are text
    }
    assert data["channels"] == []  # all 12 records are outputs
    unknown = MemoryBuilder(device_code=0x4C, model_id=1, size=0x8000).image()
    assert _document(unknown)["notes"] == ["outputs: unknown output count for model 1"]


def test_sensor_edit() -> None:
    image = sensor().image()
    data = _document(image)
    settings = data["sensor"]
    assert isinstance(settings, dict)
    settings["motion_led"] = False
    settings["no_motion_timeout_s"] = 600
    settings["presets"][2]["timeout_s"] = "global"
    settings["presets"][1]["timeout_s"] = 45
    settings["light"]["open_loop_enabled"] = False
    settings["light"]["bands"][0]["high_lux"] = 150
    result = compile_config(data, image, stamp=NOW)
    assert Change(0x0223, b"\xf8") in changes(image, result)
    edited = to_config(decode(result))
    assert edited["programmed"] == NOW.isoformat()
    assert edited["sensor"] == settings


def test_edit_without_a_stamp_keeps_the_old_one() -> None:
    image = sensor().stamp(1).image()
    data = _document(image)
    data["sensor"]["motion_led"] = False  # type: ignore[index]
    assert changes(image, compile_config(data, image)) == [Change(0x0223, b"\xf8")]


def test_programmed_in_the_document_is_ignored() -> None:
    image = sensor().image()
    data = _document(image)
    data["programmed"] = "2030-01-01T00:00:00+00:00"
    assert compile_config(data, image).data == image.data


def test_edits_that_cant_be_written_are_listed() -> None:
    image = sensor().image()
    data = _document(image)
    settings = data["sensor"]
    assert isinstance(settings, dict)
    settings["presets"][1]["flags"] = 0xEE
    settings["motion_area"] = 99
    settings["light"]["bands"][0]["number"] = 5
    del data["channels"]  # left out, so left as it is
    data["extra"] = 1
    with pytest.raises(ConfigError) as error:
        compile_config(data, image)
    assert str(error.value) == (
        "can't write these (yet): sensor.motion_area, "
        "sensor.presets[1].flags, sensor.light.bands[0].number, extra (unknown)"
    )


def test_bool_and_int_are_told_apart() -> None:
    image = sensor().image()
    data = _document(image)
    data["format"] = True
    with pytest.raises(ConfigError, match="unknown format True"):
        load(yaml.safe_dump(data))
    data["format"] = 1
    data["channels"][0]["channel"] = False  # type: ignore[index]
    with pytest.raises(ConfigError, match=r"channels\[0\].channel"):
        compile_config(data, image)


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (
            lambda d: d["sensor"].update(motion_led=1),
            "sensor.motion_led: expected true or false, got 1",
        ),
        (
            lambda d: d["sensor"].update(action_delay_s="10"),
            "sensor.action_delay_s: expected a whole number",
        ),
        (
            lambda d: d["sensor"].update(action_delay_s=True),
            "sensor.action_delay_s: expected a whole number",
        ),
        (
            lambda d: d["sensor"]["presets"][1].update(timeout_s="never"),
            r"sensor.presets\[1\].timeout_s: expected a whole number",
        ),
        (
            lambda d: d["sensor"].update(presets="none"),
            r"sensor.presets: expected a list of 4 presets",
        ),
        (lambda d: d["sensor"].pop("light"), "sensor.light: missing"),
        (
            lambda d: d["sensor"]["light"].update(bands="none"),
            r"sensor.light.bands: expected a list of 2 bands",
        ),
        (lambda d: d.pop("sensor"), "^sensor: missing"),
        (
            lambda d: d["sensor"].update(action_delay_s=256),
            "action delay: 256 doesn't fit",
        ),
        (
            lambda d: d["device"].update(box=8),
            "for device 0xb3 box 8, but the dump is 0xb3 box 7",
        ),
    ],
)
def test_bad_documents(edit: Callable[[Data], object], message: str) -> None:
    image = sensor().image()
    data = _document(image)
    edit(data)
    with pytest.raises(ConfigError, match=message):
        compile_config(data, image)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("format: [", "not valid YAML"),
        ("- 1", "isn't a mapping"),
        ("format: 2", "unknown format 2"),
    ],
)
def test_bad_yaml(text: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load(text)


def test_cli_export_and_compile(tmp_path: Path) -> None:
    dump = tmp_path / "hall.bin"
    dump.write_bytes(sensor().image().data)
    config = tmp_path / "hall.yaml"
    out, err = io.StringIO(), io.StringIO()
    assert run(["export", str(dump), "-o", str(config)], out, err) == EXIT_OK
    assert run(["export", str(dump)], out, err) == EXIT_OK
    assert out.getvalue() == config.read_text()

    new = tmp_path / "new.bin"
    out = io.StringIO()
    compile_args = ["compile", str(config), "--base", str(dump), "-o", str(new)]
    assert run(compile_args, out, err) == EXIT_OK
    assert out.getvalue() == "no changes\n"
    assert new.read_bytes() == dump.read_bytes()

    config.write_text(
        config.read_text().replace("motion_led: true", "motion_led: false")
    )
    out = io.StringIO()
    assert run([*compile_args, "--keep-stamp"], out, err) == EXIT_OK
    assert out.getvalue() == "0x0223: f8\n"
    out = io.StringIO()
    assert run(compile_args, out, err) == EXIT_OK
    assert out.getvalue().splitlines()[-1] == "0x0223: f8"
    assert out.getvalue().startswith("0x001a: 00")
    assert err.getvalue() == ""


def test_cli_errors(tmp_path: Path) -> None:
    dump = tmp_path / "hall.bin"
    dump.write_bytes(sensor().image().data)
    config = tmp_path / "hall.yaml"
    config.write_text("format: 2\n")
    err = io.StringIO()
    args = ["compile", str(config), "--base", str(dump), "-o", str(tmp_path / "x")]
    assert run(args, io.StringIO(), err) == EXIT_ERROR
    assert err.getvalue() == "dynalite-eeprom: unknown format 2 (expected 1)\n"
    assert not (tmp_path / "x").exists()
    err = io.StringIO()
    assert (
        run(["export", str(tmp_path / "missing.bin")], io.StringIO(), err) == EXIT_ERROR
    )
    assert err.getvalue().startswith("dynalite-eeprom: ")


def test_cli_show_is_the_default(tmp_path: Path) -> None:
    dump = tmp_path / "hall.bin"
    dump.write_bytes(sensor().image().data)
    out = io.StringIO()
    assert run(["show", str(dump)], out, io.StringIO()) == EXIT_OK
    shown = out.getvalue()
    out = io.StringIO()
    assert run([str(dump)], out, io.StringIO()) == EXIT_OK
    assert out.getvalue() == shown


def _panel_document() -> tuple[Image, Data]:
    image = _panel_with_everything().image()
    return image, _document(image)


def _buttons(data: Data) -> list[dict[str, object]]:
    return data["panel"]["buttons"]  # type: ignore[index,no-any-return]


def test_button_function_edit() -> None:
    image, data = _panel_document()
    _buttons(data)[0]["function"]["preset"] = 3  # type: ignore[index]
    result = compile_config(data, image)
    # The preset in button 1's program, and its indicator follows it.
    assert [c.data for c in changes(image, result)] == [b"\x03", b"\x02\x02"]
    exported = to_config(decode(result))["panel"]
    assert exported["buttons"][0]["function"]["preset"] == 3  # type: ignore[index]
    assert exported["indicators"][0] == {  # type: ignore[index]
        "number": 1,
        "mode": 0x30,
        "preset": 3,
        **INDICATOR_LEVELS,
    }


def test_button_events_edit_moves_later_programs() -> None:
    image, data = _panel_document()
    first = _buttons(data)[0]
    del first["function"]
    first["events"] = {
        "press": ["start: RecallPreset(LC=14, P=1, F=2)", "Delay(1)", "Jump(start)"]
    }
    first["flags"] = 0xF6
    result = compile_config(data, image)
    exported = to_config(decode(result))["panel"]["buttons"]  # type: ignore[index]
    assert exported[0]["flags"] == 0xF6
    assert exported[0]["events"]["press"][-1] == "Jump(L1)"
    assert exported[1:] == _buttons(data)[1:]


def test_events_that_equal_a_function_are_accepted() -> None:
    image, data = _panel_document()
    first = _buttons(data)[0]
    del first["function"]
    first["events"] = {"press": ["RecallPreset(LC=14, P=1, F=2)  // anything", "Null"]}
    assert compile_config(data, image).data == image.data


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (
            lambda b: b[0]["function"].update(area=99),
            r"buttons\[0\]: can't point this button at area 99: its channel records",
        ),
        (
            lambda b: b[0]["function"].update(lc=99, area=5),
            r"buttons\[0\]: can't point this button at area 5",
        ),
        (lambda b: b[0]["function"].update(name="Frob"), "unknown button function"),
        (
            lambda b: b[0]["function"].update(preset="x"),
            "button 1 press: instruction 1: P: expected a number",
        ),
        (
            lambda b: b[0].update(function=[1]),
            r"buttons\[0\].function: expected a mapping",
        ),
        (
            lambda b: b[1].update(events=["Null"]),
            r"buttons\[1\].events: expected a mapping",
        ),
        (
            lambda b: b[1].update(events={"hold": "Null"}),
            r"buttons\[1\].events.hold: expected a list of program lines",
        ),
        (lambda b: b[1].pop("events"), r"buttons\[1\].events: missing"),
        (lambda b: b.pop(), "expected a list of 3 buttons"),
        (lambda b: b.__setitem__(0, "x"), r"buttons\[0\].flags: missing"),
        (
            lambda b: b[1].update(events={"hold": ["Bogus"]}),
            "button 2 hold: instruction 1: unknown instruction",
        ),
        (lambda b: b[0].update(label=5), r"buttons\[0\].label: expected text"),
    ],
)
def test_bad_button_edits(edit: Callable[[list[Data]], object], message: str) -> None:
    image, data = _panel_document()
    edit(_buttons(data))
    with pytest.raises(ConfigError, match=message):
        compile_config(data, image)


def test_function_without_an_area_is_fine() -> None:
    image, data = _panel_document()
    function = _buttons(data)[0]["function"]
    del function["area"]  # type: ignore[attr-defined]
    assert compile_config(data, image).data == image.data


def test_task_edit_and_new_task() -> None:
    image, data = _panel_document()
    tasks = data["panel"]["tasks"]  # type: ignore[index]
    tasks[0]["program"] = ["Preset(A=5, P=2, F=1)", "Null"]
    tasks.append({"number": 9, "name": None, "program": ["Delay(1)", "Null"]})
    result = compile_config(data, image)
    exported = to_config(decode(result))["panel"]["tasks"]  # type: ignore[index]
    assert exported[0]["program"] == ["Preset(A=5, P=2, F=1)", "Null"]
    assert exported[-1] == {"number": 9, "name": None, "program": ["Delay(1)", "Null"]}


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda t: t.append(dict(t[0])), r"tasks\[1\]: task 1 is listed twice"),
        (lambda t: t[0].update(program="Null"), r"tasks\[0\].program: expected a list"),
        (lambda t: t[0].update(name=5), r"tasks\[0\].name: expected text"),
    ],
)
def test_bad_task_edits(edit: Callable[[list[Data]], object], message: str) -> None:
    image, data = _panel_document()
    edit(data["panel"]["tasks"])  # type: ignore[index]
    with pytest.raises(ConfigError, match=message):
        compile_config(data, image)


def test_tasks_must_be_a_list() -> None:
    image, data = _panel_document()
    data["panel"]["tasks"] = {}  # type: ignore[index]
    with pytest.raises(ConfigError, match=r"panel\.tasks: expected a list"):
        compile_config(data, image)


def test_panel_without_button_or_task_sections() -> None:
    image = MemoryBuilder().image()
    data = _document(image)
    data["panel"]["buttons"] = "x"  # type: ignore[index]
    data["panel"]["tasks"] = "y"  # type: ignore[index]
    with pytest.raises(
        ConfigError, match=r"can.t write these .*: panel\.buttons, panel\.tasks"
    ):
        compile_config(data, image)


def test_labels_names_and_text() -> None:
    image, data = _panel_document()
    buttons = _buttons(data)
    buttons[0]["label"] = "All on"
    buttons[1]["label"] = None  # left as it is (empty)
    buttons[2]["label"] = "New"  # had no label
    data["panel"]["tasks"][0]["name"] = "Morning"  # type: ignore[index]
    data["name"] = "Hall panel"
    text = data["text"]
    assert isinstance(text, dict)
    text["SN"] = "7"
    text["X"] = "added"
    result = compile_config(data, image)
    memory = decode(result)
    assert memory.text["D"] == "Hall panel"
    assert (memory.text["SW1"], memory.text["SW3"]) == ("All on", "New")
    assert "SW2" not in memory.text  # had no label, and None leaves it so
    assert memory.text["T1"] == "Morning"
    assert (memory.text["SN"], memory.text["X"]) == ("7", "added")
    exported = to_config(memory)
    assert exported["text"] == text
    assert [b["label"] for b in exported["panel"]["buttons"]] == ["All on", None, "New"]  # type: ignore[index]


def test_text_keys_can_be_removed_and_hidden_names_are_kept() -> None:
    image = panel().image()
    data = _document(image)
    text = data["text"]
    assert isinstance(text, dict)
    del text["APM1"]
    memory = decode(compile_config(data, image))
    assert "APM1" not in memory.text
    assert memory.text["T5"] == "Task 5"  # an unused task's name: not shown, kept


def test_unchanged_text_isnt_rewritten() -> None:
    image, data = _panel_document()
    assert compile_config(data, image).data == image.data


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda d: d["text"].update(SW1="x"), r"text\.SW1: set it through name"),
        (lambda d: d.update(text=["x"]), "text: expected a mapping"),
        (lambda d: d["text"].update(SN=0), "text: expected a mapping"),
        (lambda d: d.update(name=5), r"^\.name: expected text|name: expected text"),
        (lambda d: d.update(name="Café"), "only printable ASCII is stored"),
        (lambda d: d["text"].update({"A=B": "x"}), "must be non-empty and have no '='"),
        (lambda d: d.update(name="x" * 0xA00), "only .* fit before the next section"),
    ],
)
def test_bad_text(edit: Callable[[Data], object], message: str) -> None:
    image, data = _panel_document()
    edit(data)
    with pytest.raises(ConfigError, match=message):
        compile_config(data, image)


def test_devices_without_writable_text() -> None:
    image = sensor().image()  # no text section
    data = _document(image)
    data["name"] = "Hall"
    with pytest.raises(ConfigError, match="the device has no text section"):
        compile_config(data, image)
    gateway = _gateway()
    gateway.text(0x2370, {"D": "Gateway"})
    image = gateway.image()
    data = _document(image)
    data["name"] = "Renamed"
    with pytest.raises(ConfigError, match="a gateway's text isn't writable"):
        compile_config(data, image)


def test_relay_output_edit() -> None:
    image = _relay_controller().image()
    data = _document(image)
    outputs = data["relay_controller"]["outputs"]  # type: ignore[index]
    outputs[11]["area"] = 19
    outputs[11]["channel"] = 4
    result = compile_config(data, image)
    record = 0x90 + 0x1C + 14 * 11
    assert changes(image, result) == [
        Change(record + 6, b"\x13"),
        Change(record + 8, b"\x04"),
    ]
    memory = decode(result)
    assert isinstance(memory, RelayController)
    assert (memory.outputs[11].channel.area, memory.outputs[11].channel.channel) == (
        19,
        4,
    )


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda o: o.pop(), "expected a list of 12 outputs"),
        (
            lambda o: o[0].update(area="x"),
            r"outputs\[0\].area: expected a whole number",
        ),
        (lambda o: o[0].update(area=70000), "channel 0 area: 70000 doesn't fit"),
    ],
)
def test_bad_relay_edits(edit: Callable[[list[Data]], object], message: str) -> None:
    image = _relay_controller().image()
    data = _document(image)
    edit(data["relay_controller"]["outputs"])  # type: ignore[index]
    with pytest.raises(ConfigError, match=message):
        compile_config(data, image)


def _paired_panel(areas: tuple[int, ...] = (5, 5, 144)) -> MemoryBuilder:
    """A panel with System Builder's record layout: button n uses 13+n and 109+n."""
    records = [(1, 0)] * 238
    for number, area in enumerate(areas, 1):
        records[13 + number] = records[109 + number] = (area, 0)
    builder = MemoryBuilder()
    builder.channels(records)
    builder.buttons(
        0x2150,
        [
            [recall(14, 1, 200) + END],
            [recall(15, 2, 200) + END],
            [recall(16, 1, 0) + bytes.fromhex("04 00 32") + recall(16, 4, 0) + END],
        ],
    )
    return builder


def test_button_targets_and_channels_in_the_export() -> None:
    data = _document(_paired_panel().image())
    first, _, third = _buttons(data)
    assert first["function"]["area"] == 5  # type: ignore[index]
    assert third["area"] == 144
    assert "channel" not in third
    channels = data["channels"]
    assert isinstance(channels, list)
    shown = {c["index"] for c in channels}
    assert not shown & {14, 15, 16, 110, 111, 112}
    assert len(shown) == 238 - 6


def test_retarget_a_function_writes_both_records() -> None:
    image = _paired_panel().image()
    data = _document(image)
    _buttons(data)[0]["function"]["area"] = 19  # type: ignore[index]
    result = compile_config(data, image)
    first = 0x90 + 0x1C + 6
    assert changes(image, result) == [
        Change(first + 14 * 14, b"\x13"),
        Change(first + 14 * 110, b"\x13"),
    ]
    assert _buttons(_document(result))[0]["function"]["area"] == 19  # type: ignore[index]


def test_retarget_a_program_button_with_a_channel() -> None:
    image = _paired_panel().image()
    data = _document(image)
    _buttons(data)[2]["area"] = 7
    _buttons(data)[2]["channel"] = 3
    exported = _buttons(_document(compile_config(data, image)))[2]
    assert (exported["area"], exported["channel"]) == (7, 3)


def test_retarget_refused_without_the_usual_layout() -> None:
    builder = _paired_panel()
    builder.put(0x90 + 0x1C + 14 * 111 + 5, b"\x00\x09")  # button 2's pair disagrees
    image = builder.image()
    data = _document(image)
    assert len(data["channels"]) == 238  # type: ignore[arg-type]
    assert compile_config(data, image).data == image.data  # unchanged is fine
    _buttons(data)[0]["function"]["area"] = 19  # type: ignore[index]
    with pytest.raises(ConfigError, match="its channel records aren't laid out"):
        compile_config(data, image)


def test_retarget_refused_for_a_shared_record() -> None:
    image = _paired_panel().image()
    data = _document(image)
    function = _buttons(data)[1]["function"]
    function.update(lc=14, area=99)  # type: ignore[attr-defined]
    with pytest.raises(ConfigError, match="can't point this button at area 99"):
        compile_config(data, image)


INDICATORS: Final = 0x3218
"""Where `_indicator_panel`'s indicator records start."""
INDICATOR_LEVELS: Final[Data] = {
    "led": True,
    "lights": True,
    "active_level": "100%",
    "inactive_level": "0x11",
    "fade_s": 0.0,
}
"""What every indicator in these tests has besides its mode and preset."""


def _indicator_panel() -> MemoryBuilder:
    builder = _paired_panel()
    return builder.indicators(
        0x3200,
        [
            bytes.fromhex("7f 30 11 00 fe ff 00 00"),
            bytes.fromhex("7f 30 11 00 fe ff 01 01"),
            bytes.fromhex("7f 3f 11 00 fe ff 00 02"),  # bytes 6 and 7 differ
        ],
    )


def _indicator_bytes(image: Image, number: int) -> str:
    start = INDICATORS + 8 * (number - 1)
    return image.data[start : start + 8].hex(" ")


def _off_presets(image: Image, number: int) -> tuple[int, int]:
    """Byte 13 of button `number`'s two channel records."""
    first = 0x90 + 0x1C + 13
    return (
        image.data[first + 14 * (13 + number)],
        image.data[first + 14 * (109 + number)],
    )


@pytest.mark.parametrize(
    ("function", "record", "off"),
    [
        (
            {"name": "TogglePreset", "on_preset": 2, "off_preset": 4, "fade": 0},
            "7f 70 11 00 fe ff 03 03",
            4,
        ),
        (
            {
                "name": "OneTouchRampOnly",
                "on_preset": 1,
                "off_preset": 5,
                "fade": 1,
                "ramp_time": 5,
                "min_level": "10%",
                "max_level": "100%",
            },
            "7f 4f 11 00 fe 00 04 04",
            5,
        ),
        ({"name": "LocalTaskControl", "task": 1}, "7f ff 11 00 fe ff ff ff", 0),
        (
            {
                "name": "TaskControl",
                "device": 0xDC,
                "box": 90,
                "task": 2,
                "action": "start",
            },
            "7f ff 11 00 fe ff ff ff",
            0,
        ),
    ],
)
def test_indicator_follows_a_new_function(
    function: Data, record: str, off: int
) -> None:
    image = _indicator_panel().image()
    data = _document(image)
    if function["name"] not in {"LocalTaskControl", "TaskControl"}:
        function = {**function, "area": 5, "lc": 14}
    _buttons(data)[0]["function"] = function
    result = compile_config(data, image)
    assert _indicator_bytes(result, 1) == record
    assert _indicator_bytes(result, 2) == _indicator_bytes(image, 2)
    assert _off_presets(result, 1) == (off, off)
    assert _off_presets(result, 2) == (0, 0)


def test_a_toggle_made_a_recall_loses_its_off_preset() -> None:
    builder = _indicator_panel()
    for record in (16, 112):
        builder.put(0x90 + 0x1C + 14 * record + 13, b"\x04")
    builder.put(INDICATORS + 16, bytes.fromhex("7f 70 11 00 fe ff 03 03"))
    image = builder.image()
    data = _document(image)
    _buttons(data)[2].pop("events")
    _buttons(data)[2]["function"] = {
        "name": "RecallUserPreset",
        "area": 144,
        "preset": 2,
        "fade": 0,
        "lc": 16,
    }
    del _buttons(data)[2]["area"]
    result = compile_config(data, image)
    assert _off_presets(result, 3) == (0, 0)
    assert _indicator_bytes(result, 3) == "7f 30 11 00 fe ff 01 01"


def test_a_toggle_needs_the_usual_record_layout() -> None:
    image, data = _panel_document()
    _buttons(data)[0]["function"] = {
        "name": "TogglePreset",
        "area": 5,
        "on_preset": 1,
        "off_preset": 4,
        "fade": 0,
        "lc": 14,
    }
    with pytest.raises(ConfigError, match="can't make this button a TogglePreset"):
        compile_config(data, image)


def test_indicator_kept_when_the_function_keeps_its_preset() -> None:
    image = _indicator_panel().image()
    data = _document(image)
    _buttons(data)[0]["function"]["fade"] = 5  # type: ignore[index]
    result = compile_config(data, image)
    assert result.data != image.data
    assert _indicator_bytes(result, 1) == _indicator_bytes(image, 1)


def test_indicator_kept_for_a_button_given_events() -> None:
    image = _indicator_panel().image()
    data = _document(image)
    first = _buttons(data)[0]
    del first["function"]
    first["events"] = {"press": ["RecallPreset(LC=14, P=6, F=0)", "Null"]}
    result = compile_config(data, image)
    assert _indicator_bytes(result, 1) == _indicator_bytes(image, 1)


def test_indicator_edit() -> None:
    image = _indicator_panel().image()
    data = _document(image)
    data["panel"]["indicators"][1].update(mode=0x70, preset=None)  # type: ignore[index]
    result = compile_config(data, image)
    assert _indicator_bytes(result, 2) == "7f 70 11 00 fe ff ff ff"
    exported = to_config(decode(result))["panel"]["indicators"][1]  # type: ignore[index]
    assert exported == {"number": 2, "mode": 0x70, "preset": None, **INDICATOR_LEVELS}


@pytest.mark.parametrize(
    ("changes", "record"),
    [
        ({"led": False}, "ff 30 11 00 fe ff 01 01"),
        ({"lights": False}, "7e 30 11 00 fe ff 01 01"),
        ({"active_level": "50%", "inactive_level": 0}, "7f 30 00 00 7f ff 01 01"),
        ({"inactive_level": "0x20"}, "7f 30 20 00 fe ff 01 01"),
        # The bytes System Builder wrote for a 1.5 s fade, 99 % and 6 %
        # (pantry, 2026-12-01). Its percentages for these levels aren't
        # this package's linear ones: 99 % is 0xfd, not 0xfb.
        (
            {"fade_s": 1.5, "active_level": "0xfd", "inactive_level": "0x0f"},
            "7f 30 0f 96 fd ff 01 01",
        ),
    ],
)
def test_indicator_led_and_level_edits(changes: Data, record: str) -> None:
    image = _indicator_panel().image()
    data = _document(image)
    data["panel"]["indicators"][1].update(changes)  # type: ignore[index]
    result = compile_config(data, image)
    assert _indicator_bytes(result, 2) == record
    assert _indicator_bytes(result, 1) == _indicator_bytes(image, 1)


def test_an_indicator_that_never_lights_round_trips() -> None:
    builder = _indicator_panel()
    builder.put(INDICATORS, bytes.fromhex("7e"))
    image = builder.image()
    data = _document(image)
    assert data["panel"]["indicators"][0]["lights"] is False  # type: ignore[index]
    assert compile_config(data, image).data == image.data


def test_indicator_edit_wins_over_a_new_function() -> None:
    image = _indicator_panel().image()
    data = _document(image)
    _buttons(data)[0]["function"]["preset"] = 3  # type: ignore[index]
    data["panel"]["indicators"][0]["preset"] = 6  # type: ignore[index]
    result = compile_config(data, image)
    assert _indicator_bytes(result, 1) == "7f 30 11 00 fe ff 05 05"


def test_indicators_left_out_stay_as_they_are() -> None:
    image = _indicator_panel().image()
    data = _document(image)
    del data["panel"]["indicators"]  # type: ignore[attr-defined]
    assert compile_config(data, image).data == image.data


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda i: i.pop(), "panel.indicators: expected a list of 3 indicators"),
        (lambda i: i[0].update(number=2), r"indicators\[0\].number: expected 1"),
        (lambda i: i[0].update(colour=1), r"indicators\[0\]: unknown keys colour"),
        (lambda i: i[0].update(mode="x"), r"indicators\[0\].mode: expected a whole"),
        (lambda i: i[0].update(mode=256), "indicator 1 mode: 256 doesn't fit"),
        (lambda i: i[0].update(led=1), r"indicators\[0\].led: expected true"),
        (lambda i: i[0].pop("lights"), r"indicators\[0\].lights: missing"),
        (lambda i: i[0].update(active_level=None), "active_level: expected a level"),
        (lambda i: i[0].update(active_level="x%"), "active_level: expected a numb"),
        (lambda i: i[0].update(active_level="101%"), r"outside 0-100%"),
        (lambda i: i[0].update(active_level=256), "active level: 256 doesn't fit"),
        (lambda i: i[0].update(preset=0), "indicator 1 preset: 0 isn't from 1 to 255"),
        (lambda i: i[2].update(preset=2), "indicator 3: can't change the preset"),
    ],
)
def test_bad_indicator_edits(
    edit: Callable[[list[Data]], object], message: str
) -> None:
    image = _indicator_panel().image()
    data = _document(image)
    edit(data["panel"]["indicators"])  # type: ignore[index]
    with pytest.raises(ConfigError, match=message):
        compile_config(data, image)


def test_a_button_without_an_indicator_can_change_function() -> None:
    image, data = _panel_document()
    third = _buttons(data)[2]
    third.pop("events", None)
    third.pop("area", None)
    third["function"] = {"name": "LocalTaskControl", "task": 1}
    exported = to_config(decode(compile_config(data, image)))["panel"]
    assert exported["buttons"][2]["function"] == {"name": "LocalTaskControl", "task": 1}  # type: ignore[index]
    assert exported["indicators"] == data["panel"]["indicators"]  # type: ignore[index]


def _sensor_presets(data: Data) -> list[Data]:
    presets = data["sensor"]["presets"]  # type: ignore[index]
    assert isinstance(presets, list)
    return presets


def test_sensor_program_edit() -> None:
    image = sensor().image()
    data = _document(image)
    presets = _sensor_presets(data)
    presets[1]["on_motion"] = ["RecallPreset(LC=0, P=2, F=1)", "Null"]
    presets[2]["on_no_motion"] = None
    result = compile_config(data, image)
    exported = _sensor_presets(to_config(decode(result)))
    assert exported[1]["on_motion"] == [
        "RecallPreset(LC=0, P=2, F=1)  // area 26",
        "Null",
    ]
    assert exported[2]["on_no_motion"] is None
    assert exported[3] == _sensor_presets(_document(image))[3]


def test_band_actions_edit() -> None:
    image = sensor().image()
    data = _document(image)
    bands = data["sensor"]["light"]["bands"]  # type: ignore[index]
    bands[1]["actions"] = ["RecallPreset(LC=0, P=4, F=1)", "Null"]
    exported = to_config(decode(compile_config(data, image)))
    assert exported["sensor"]["light"]["bands"][1]["actions"] == [  # type: ignore[index]
        "RecallPreset(LC=0, P=4, F=1)  // area 26",
        "Null",
    ]


def test_a_sensor_without_a_light_section_gets_new_programs() -> None:
    builder = MemoryBuilder(device_code=0xB3, model_id=888, size=0x8000)
    builder.channels([(26, 0)])
    builder.sensor_settings([(0xFE, 0xFFFF, None, None)])
    image = builder.image()
    data = _document(image)
    _sensor_presets(data)[0]["on_motion"] = ["RecallPreset(LC=0, P=3, F=2)", "Null"]
    exported = _sensor_presets(to_config(decode(compile_config(data, image))))
    assert exported[0]["on_motion"] == [
        "RecallPreset(LC=0, P=3, F=2)  // area 26",
        "Null",
    ]


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (
            lambda d: d["sensor"]["presets"][1].update(on_motion="Null"),
            r"presets\[1\].on_motion: expected a list of program lines, or null",
        ),
        (
            lambda d: d["sensor"]["presets"][1].update(on_motion=["Bogus"]),
            r"presets\[1\].on_motion: instruction 1",
        ),
        (
            lambda d: d["sensor"]["light"]["bands"][0].update(actions=["Bogus"]),
            r"bands\[0\].actions: instruction 1",
        ),
    ],
)
def test_bad_sensor_programs(edit: Callable[[Data], object], message: str) -> None:
    image = sensor().image()
    data = _document(image)
    edit(data)
    with pytest.raises(ConfigError, match=message):
        compile_config(data, image)


def _listeners(data: Data) -> list[Data]:
    listeners = data["panel"]["listeners"]  # type: ignore[index]
    assert isinstance(listeners, list)
    return listeners


def test_listener_edits() -> None:
    image, data = _panel_document()
    listeners = _listeners(data)
    listeners[0]["listen"] = "Start(A=7,P=3)"  # spacing doesn't matter
    listeners.append({"task": 1, "listen": "Stop(0x1c, 7, x, 0x03, x, x, x)"})
    listeners.append({"raw": "ff 13 01 ff 00 00 81 ff ff ff ff ff ff ff ff ff"})
    exported = _listeners(to_config(decode(compile_config(data, image))))
    assert exported == [
        {"task": 1, "listen": "Start(A=7, P=3)"},
        {"task": 1, "listen": "Stop(0x1c, 0x07, x, 0x03, x, x, x)"},
        {"raw": "ff 13 01 ff 00 00 81 ff ff ff ff ff ff ff ff ff"},
    ]


def test_listeners_can_be_removed() -> None:
    image, data = _panel_document()
    data["panel"]["listeners"] = []  # type: ignore[index]
    result = compile_config(data, image)
    assert _listeners(to_config(decode(result))) == []
    assert _document(result)["panel"]["tasks"] == data["panel"]["tasks"]  # type: ignore[index]


@pytest.mark.parametrize(
    ("listeners", "message"),
    [
        ({}, "panel.listeners: expected a list of listeners"),
        ([{"task": 1}], r"listeners\[0\]: expected task and listen, or raw"),
        (["Start(A=1, P=1)"], r"listeners\[0\]: expected task and listen, or raw"),
        ([{"task": 1, "listen": 5}], r"listeners\[0\].listen: expected text"),
        ([{"task": "x", "listen": "Start(A=1, P=1)"}], r"\[0\].task: expected a whole"),
        ([{"task": 1, "listen": "Start(A=1)"}], r"listeners\[0\]: missing argument"),
        ([{"raw": "ff 10"}], r"listeners\[0\].raw: expected 16 bytes in hex"),
        ([{"raw": "zz"}], r"listeners\[0\].raw: expected 16 bytes in hex"),
        ([{"raw": 5}], r"listeners\[0\].raw: expected 16 bytes in hex"),
    ],
)
def test_bad_listeners(listeners: object, message: str) -> None:
    image, data = _panel_document()
    data["panel"]["listeners"] = listeners  # type: ignore[index]
    with pytest.raises(ConfigError, match=message):
        compile_config(data, image)


def test_gateway_listeners_stay_read_only() -> None:
    image = _gateway().image()
    data = _document(image)
    gateway = data["gateway"]
    assert isinstance(gateway, dict)
    gateway["listeners"] = [{"task": 1, "listen": "Start(A=9, P=9)"}]
    with pytest.raises(
        ConfigError, match=r"can't write these \(yet\): gateway.listeners"
    ):
        compile_config(data, image)
    gateway["listeners"] = [{"task": 1, "listen": "Start(A=)"}]  # unparsable
    with pytest.raises(ConfigError, match=r"gateway\.listeners"):
        compile_config(data, image)


def test_gateway_listeners_left_out_stay_as_they_are() -> None:
    image = _gateway().image()
    data = _document(image)
    del data["gateway"]["listeners"]  # type: ignore[attr-defined]
    assert compile_config(data, image).data == image.data


def test_export_area_cascading() -> None:
    image = cascading_panel().image()
    data = _document(image)
    records = data["area_cascading"]
    assert isinstance(records, list)
    unoccupied, occupied, child = records
    assert unoccupied == {
        "role": "unoccupied",
        "lc": 8,
        "area": 20,
        "timeout_s": 60,
        "presets": "3",
        "program": ["RecallPreset(LC=8, P=4, F=5)  // area 20", "Null"],
    }
    assert "timeout_s" not in occupied
    assert child == {
        "role": "child",
        "lc": 8,
        "area": 20,
        "parent_lc": 9,
        "parent_area": 19,
        "heartbeat_s": 30,
        "presets": "1-3, 5-7",
    }
    assert "area_cascading" not in _document(panel().image())


def test_area_cascading_comments_dont_count() -> None:
    image = cascading_panel().image()
    names = {20: AreaName("Playroom", {4: "Off"})}
    data = load(export(decode(image), names))
    program = data["area_cascading"][0]["program"]  # type: ignore[index]
    assert program[0] == "RecallPreset(LC=8, P=4, F=5)  // area 20 Playroom: Off"
    assert compile_config(data, image).data == image.data
    data["area_cascading"][0]["program"] = ["Nonsense()"]  # type: ignore[index]
    with pytest.raises(ConfigError, match=r"area_cascading\[0\].program"):
        compile_config(data, image)


def test_export_area_cascading_beyond_the_channels() -> None:
    record = bytes.fromhex("01 ff 00 1e 08 60").ljust(16, b"\xff")
    builder = panel().cascading(10, 0x3650, [record])
    records = _document(builder.image())["area_cascading"]
    assert isinstance(records, list)
    (child,) = records
    assert (child["parent_lc"], child["parent_area"], child["presets"]) == (
        0x60,
        None,
        "",
    )
    assert child["flags"] == 0xFF


def test_compile_area_cascading_times() -> None:
    """The occupation timeout as System Builder wrote it on fd:10 (2026-12-01)."""
    image = cascading_panel().image()
    data = _document(image)
    data["area_cascading"][0]["timeout_s"] = 75  # type: ignore[index]
    assert changes(image, compile_config(data, image)) == [Change(0x3673, b"\x4b")]
    data = _document(image)
    data["area_cascading"][2]["heartbeat_s"] = 60  # type: ignore[index]
    result = compile_config(data, image)
    assert _document(result)["area_cascading"][2]["heartbeat_s"] == 60  # type: ignore[index]


def test_compile_area_cascading_programs_in_place() -> None:
    """The unoccupied action's fade, as System Builder changed it (5 s to 6 s)."""
    image = cascading_panel().image()
    data = _document(image)
    record = data["area_cascading"][0]  # type: ignore[index]
    record["program"] = ["RecallPreset(LC=8, P=4, F=6)", "Null"]
    result = compile_config(data, image)
    ((change,),) = [changes(image, result)]
    assert change.data == b"\x02\x58"  # 600 x 10 ms
    record["program"] = [
        "RecallPreset(LC=8, P=4, F=6)",
        "RecallPreset(LC=8, P=3, F=6)",
        "Null",
    ]
    with pytest.raises(ConfigError, match="only a program of the same length"):
        compile_config(data, image)
    record["program"] = ["Nonsense()"]
    with pytest.raises(ConfigError, match=r"area_cascading\[0\]\.program"):
        compile_config(data, image)
    data = _document(image)
    data["area_cascading"][0]["presets"] = "2-3"  # type: ignore[index]
    with pytest.raises(ConfigError, match=r"area_cascading\[0\]\.presets"):
        compile_config(data, image)  # preset ranges aren't placed yet


def test_area_cascading_times_cant_be_added() -> None:
    image = cascading_panel().image()
    memory = decode(image)
    memory.cascading[1] = replace(memory.cascading[1], time_s=5)
    with pytest.raises(EncodeError, match="its time can't be added or removed"):
        encode(memory, image)


def test_export_panel_temperature() -> None:
    panel_data = _document(temperature_panel().image())["panel"]
    assert isinstance(panel_data, dict)
    assert panel_data["temperature"] == {
        "control": True,
        "broadcast": True,
        "respond": True,
        "offset_c": 0.0,
        "flags": 0xFC,
        "min_trigger_s": 30,
        "max_trigger_s": 900,
        "delta_c": 0.2,
    }


def test_compile_panel_temperature() -> None:
    """Broadcast flips flags bit 1 only; times and delta are written in place."""
    image = temperature_panel().image()
    data = _document(image)
    settings = data["panel"]["temperature"]  # type: ignore[index]
    settings["broadcast"] = False
    compiled = compile_config(data, image)
    assert changes(image, compiled) == [Change(0x0E41, b"\xfe")]
    memory = decode(compiled)
    assert isinstance(memory, Panel)
    assert memory.temperature is not None
    assert (memory.temperature.broadcast, memory.temperature.flags) == (False, 0xFE)
    settings |= {"broadcast": True, "min_trigger_s": 60, "max_trigger_s": 600}
    settings["delta_c"] = 0.1 + 0.2  # float rounding: 0.30000000000000004
    assert changes(image, compile_config(data, image)) == [
        Change(0x0E43, b"\x3c\x02\x58\x03")
    ]


@pytest.mark.parametrize(
    ("key", "value", "error"),
    [
        ("delta_c", 0.25, "multiple of 0.1"),
        ("delta_c", "0.2", "expected a number"),
        ("delta_c", 25.6, "doesn't fit"),
        ("max_trigger_s", 70000, "doesn't fit"),
        ("broadcast", "yes", "expected true or false"),
    ],
)
def test_compile_panel_temperature_refuses(key: str, value: object, error: str) -> None:
    image = temperature_panel().image()
    data = _document(image)
    data["panel"]["temperature"][key] = value  # type: ignore[index]
    with pytest.raises(ConfigError, match=error):
        compile_config(data, image)


def test_panel_temperature_flags_are_read_only() -> None:
    """Bits other than broadcast can't be written yet."""
    image = temperature_panel().image()
    data = _document(image)
    data["panel"]["temperature"]["flags"] = 0xF8  # type: ignore[index]
    with pytest.raises(ConfigError, match=r"panel.temperature.flags"):
        compile_config(data, image)


def test_compare_reads_a_task_buttons_target_from_its_record() -> None:
    """A TaskControl function hides its record's area; programs show it."""
    image = _paired_panel().image()
    data = _document(image)
    function = {"name": "TaskControl", "device": 0xDC, "box": 90, "task": 2}
    _buttons(data)[0]["function"] = {**function, "action": "start"}
    memory = decode(compile_config(data, image))
    exported = to_config(memory)
    button = _buttons(exported)[0]
    assert "area" not in button
    assert isinstance(memory, Panel)
    records = button_records(memory)
    assert records is not None
    area = memory.channels[records[1][0]].area
    as_programs = load(export(memory))
    first = _buttons(as_programs)[0]
    first["events"] = expand(first.pop("function"))  # type: ignore[arg-type]
    first["area"] = area
    assert compare(as_programs, memory) == []
    first["area"] = area + 1
    assert [str(d) for d in compare(as_programs, memory)] == [
        "panel.buttons[0].target[0]"
    ]
    del as_programs["panel"]["buttons"]  # type: ignore[attr-defined]
    assert [str(d) for d in compare(as_programs, memory)] == ["panel.buttons (missing)"]


def test_export_sensor_ir_start_up_and_day_rhythms() -> None:
    image = ir_sensor().image()
    data = _document(image)
    sensor_data = data["sensor"]
    assert isinstance(sensor_data, dict)
    assert sensor_data["day_rhythm_areas"] == [19, 1, 1, 1, 1]
    assert sensor_data["ir"] == {
        "rc5_group": "A",
        "enabled": True,
        "preset_fade_s": 2.0,
        "switch_fade_s": 2.0,
        "ramp_fade_s": 3.0,
        "ramp_wait_s": 0.5,
        "off_preset": 4,
        "ramp_down_level": "40%",
        "temperature_midpoint_c": 0,
    }


def test_compile_disables_and_enables_a_sensor_preset() -> None:
    """System Builder's "disable actions" sets flags bit 0 and keeps the rest."""
    image = sensor().image()
    data = _document(image)
    data["sensor"]["presets"][3]["enabled"] = False  # type: ignore[index]
    disabled = compile_config(data, image)
    settings = decode(image).sections[SENSOR_SETTINGS_SLOT].address
    assert changes(image, disabled) == [Change(settings + 0x20 + 7 * 3, b"\xef")]
    shown = _document(disabled)["sensor"]["presets"][3]  # type: ignore[index]
    assert shown["enabled"] is False
    assert shown["flags"] == 0xEF
    assert shown["on_motion"] == data["sensor"]["presets"][3]["on_motion"]  # type: ignore[index]
    again = _document(disabled)
    again["sensor"]["presets"][3]["enabled"] = True  # type: ignore[index]
    assert compile_config(again, disabled).data == image.data


def test_compile_sets_up_a_never_used_sensor_preset() -> None:
    """As System Builder set up the pantry sensor's preset 1 (2026-12-01 08:01)."""
    image = sensor().image()
    data = _document(image)
    presets = data["sensor"]["presets"]  # type: ignore[index]
    presets[0] = {"preset": 1, "enabled": True}
    with pytest.raises(ConfigError, match=r"presets\[0\].timeout_s: missing"):
        compile_config(data, image)
    presets[0].update(
        timeout_s=45,
        on_motion=["RecallPreset(LC=0, P=6, F=3)", "Null"],
        on_no_motion=None,
    )
    result = compile_config(data, image)
    memory = decode(result)
    assert isinstance(memory, Sensor)
    first = memory.presets[0]
    assert (first.enabled, first.flags, first.timeout_s) == (True, 0xFE, 45)
    settings = memory.sections[SENSOR_SETTINGS_SLOT].address
    record = result.data[settings + 0x20 : settings + 0x27]
    assert record[:3] == b"\xfe\x00\x2d"
    assert record[5:] == b"\xff\xff"  # no action on no motion
    program = int.from_bytes(record[3:5])
    assert result.data[program : program + 13] == bytes.fromhex(
        "1d ff 70 00 00 70 00 06 70 00 01 2c 00"
    )
    shown = _document(result)["sensor"]["presets"][0]  # type: ignore[index]
    assert shown["on_motion"][0].startswith("RecallPreset(LC=0, P=6, F=3)")


def test_compile_leaves_settings_the_document_leaves_out() -> None:
    """A document from an older version, without newer keys, still compiles."""
    image = temperature_panel().image()
    data = _document(image)
    panel = data["panel"]
    assert isinstance(panel, dict)
    del panel["temperature"], panel["proximity_timeout_s"]
    assert compile_config(data, image).data == image.data
    data["name"] = "Renamed"
    assert decode(compile_config(data, image)).name == "Renamed"


def _entry(data: dict[str, object], index: int) -> dict[str, object]:
    entries = data["channels"]
    assert isinstance(entries, list)
    (entry,) = [e for e in entries if e["index"] == index]
    assert isinstance(entry, dict)
    return entry


def test_channels_show_join_and_role() -> None:
    data = _document(_paired_panel().image())
    assert _entry(data, 5) == {
        "index": 5,
        "area": 1,
        "channel": 0,
        "join": 0xFF,
        "role": "temperature",
    }
    assert "role" not in _entry(data, 6)
    sensor_data = _document(sensor().image())
    assert _entry(sensor_data, 1)["role"] == "light"


def test_compile_a_panel_channel_record() -> None:
    """The temperature sensor's address, as System Builder wrote it (2026-12-01)."""
    image = _paired_panel().image()
    data = _document(image)
    _entry(data, 5).update(area=19, channel=2, join=0xAA)
    result = compile_config(data, image)
    record = 0x90 + 0x1C + 14 * 5
    assert changes(image, result) == [
        Change(record + 6, b"\x13"),
        Change(record + 8, b"\x02\xaa"),
    ]
    assert _entry(_document(result), 5)["join"] == 0xAA


def test_compile_a_sensor_channel_record_and_a_relay_join() -> None:
    image = sensor().image()
    data = _document(image)
    _entry(data, 1)["area"] = 19
    memory = decode(compile_config(data, image))
    assert memory.channels[1].area == 19
    relays = _relay_controller().image()
    data = _document(relays)
    data["relay_controller"]["outputs"][0]["join"] = 0x0F  # type: ignore[index]
    result = compile_config(data, relays)
    assert changes(relays, result) == [Change(0x90 + 0x1C + 9, b"\x0f")]


def test_compile_refuses_bad_channel_edits() -> None:
    image = _paired_panel().image()
    data = _document(image)
    _entry(data, 5)["join"] = 256
    with pytest.raises(ConfigError, match="channel 5 join: 256 doesn't fit"):
        compile_config(data, image)
    data = _document(image)
    _entry(data, 5)["role"] = "lightwash"
    with pytest.raises(ConfigError, match=r"channels\[5\].role"):
        compile_config(data, image)


@pytest.mark.parametrize(
    ("key", "value", "change"),
    [
        # Each as System Builder wrote it on 2026-12-01 (pantry fd:23).
        ("control", False, Change(0x0E41, b"\xfd")),
        ("respond", False, Change(0x90 + 0x1C + 14 * 5 + 4, b"\xff")),
        ("offset_c", 1.5, Change(0x0E33, b"\x0f")),
    ],
)
def test_compile_panel_temperature_settings(
    key: str, value: object, change: Change
) -> None:
    image = temperature_panel().image()
    data = _document(image)
    data["panel"]["temperature"][key] = value  # type: ignore[index]
    result = compile_config(data, image)
    assert changes(image, result) == [change]
    assert _document(result)["panel"]["temperature"][key] == value  # type: ignore[index]


def test_negative_temperature_offsets_are_refused_for_now() -> None:
    image = temperature_panel().image()
    data = _document(image)
    data["panel"]["temperature"]["offset_c"] = -1.5  # type: ignore[index]
    with pytest.raises(ConfigError, match="negative offsets aren't checked yet"):
        compile_config(data, image)


SETTINGS = bytes.fromhex(
    "ff ff ff ff ff ff ff 00 00 64 ff ff ff 01 ff 00 01 cf 00 00 ff ff ff ff "
    "ff ff ff ff ff 01 00 c0 09 0a 00 40 00 01"
)
"""The pantry panel's slot 1 after its header (2026-12-01 dump)."""


def _settings_panel() -> MemoryBuilder:
    builder = _paired_panel()
    builder.section(0x50, DATA, SETTINGS, slot=1, size=0x33)
    builder.section(0x1000, DATA, b"\xff\xff\xff", slot=23, size=0x20)
    return builder


def test_export_settings() -> None:
    data = _document(_settings_panel().image())
    assert data["settings"] == {
        "startup_preset": "previous",
        "start_delay_s": 1.0,
        "area_zero_transmit": False,
        "default_dynet2": False,
        "area_link_optional_opcodes": True,
    }


@pytest.mark.parametrize(
    ("key", "value", "change"),
    [
        # Each as System Builder wrote it on 2026-12-01 (pantry fd:23).
        ("area_zero_transmit", True, Change(0x70, b"\x03")),
        ("default_dynet2", True, Change(0x61, b"\xfe")),
        ("area_link_optional_opcodes", False, Change(0x93, b"\xfd")),
        ("startup_preset", "panic", Change(0x1005, b"\xfe")),
        ("startup_preset", 2, Change(0x1004, b"\x00\x02")),
    ],
)
def test_compile_settings(key: str, value: object, change: Change) -> None:
    image = _settings_panel().image()
    data = _document(image)
    data["settings"][key] = value  # type: ignore[index]
    result = compile_config(data, image)
    assert changes(image, result) == [change]
    assert _document(result)["settings"][key] == value  # type: ignore[index]


def test_compile_refuses_bad_or_unchecked_settings() -> None:
    image = _settings_panel().image()
    data = _document(image)
    data["settings"]["startup_preset"] = 0  # type: ignore[index]
    with pytest.raises(ConfigError, match="expected previous, panic or a preset"):
        compile_config(data, image)
    data = _document(image)
    data["settings"]["start_delay_s"] = 2.0  # type: ignore[index]
    with pytest.raises(ConfigError, match=r"settings\.start_delay_s"):
        compile_config(data, image)
    unchecked = sensor()  # only a sensor's start-up preset is checked
    unchecked.section(0x50, DATA, SETTINGS, slot=1, size=0x33)
    image = unchecked.image()
    data = _document(image)
    data["settings"]["default_dynet2"] = True  # type: ignore[index]
    with pytest.raises(ConfigError, match="default_dynet2 can't be written on this"):
        compile_config(data, image)


def _features_panel() -> MemoryBuilder:
    builder = _paired_panel()
    proximity = bytes.fromhex("ff" * 13 + "01 fe 0e 80 0e f6 00 05")
    builder.section(0x0E60, 0x01, proximity, slot=6, size=0xB4)
    lightwash = bytes.fromhex(
        "ff" * 13 + "01 ff ff 00 02 ff ff ff ff fe ff ff fe ff fe"
    )
    return builder.section(0x0FC0, 0x01, lightwash, slot=5, size=0x22)


@pytest.mark.parametrize(
    ("key", "value", "change"),
    [
        # As System Builder wrote them on the pantry panel (2026-11-29).
        ("proximity_timeout_s", 7, Change(0x0E77, b"\x07")),
        ("lightwash", False, Change(0x0FD9, b"\xff")),
        ("lightwash_area", 19, Change(0x90 + 0x1C + 14 * 2 + 6, b"\x13")),
    ],
)
def test_compile_panel_features(key: str, value: object, change: Change) -> None:
    image = _features_panel().image()
    data = _document(image)
    data["panel"][key] = value  # type: ignore[index]
    result = compile_config(data, image)
    assert changes(image, result) == [change]
    assert _document(result)["panel"][key] == value  # type: ignore[index]


def test_lightwash_area_is_also_its_channel_record() -> None:
    image = _features_panel().image()
    data = _document(image)
    _entry(data, 2)["area"] = 19  # the record alone
    assert decode(compile_config(data, image)).channels[2].area == 19
    data["panel"]["lightwash_area"] = 19  # type: ignore[index]
    assert decode(compile_config(data, image)).channels[2].area == 19  # both
    data["panel"]["lightwash_area"] = 20  # type: ignore[index]
    with pytest.raises(ConfigError, match="disagrees with channel record 2"):
        compile_config(data, image)


def test_indicator_fade_must_fit() -> None:
    image = _indicator_panel().image()
    data = _document(image)
    data["panel"]["indicators"][1]["fade_s"] = 0.005  # type: ignore[index]
    with pytest.raises(ConfigError, match="multiple of 10 ms"):
        compile_config(data, image)
    data["panel"]["indicators"][1]["fade_s"] = 2.56  # type: ignore[index]
    with pytest.raises(ConfigError, match="fade: 256 doesn't fit"):
        compile_config(data, image)


def test_compile_dynet_mute() -> None:
    """System Builder's "DyNet mute" on button 1 cleared bit 5 of its recall's flags."""
    image = _paired_panel().image()
    data = _document(image)
    _buttons(data)[0]["function"]["dynet_mute"] = True  # type: ignore[index]
    result = compile_config(data, image)
    ((change,),) = [changes(image, result)]
    assert change.data == b"\xdf"
    assert image.data[change.address - 1] == 0x1D  # the recall opcode before it
    assert _buttons(_document(result))[0]["function"]["dynet_mute"] is True  # type: ignore[index]


def test_compile_enable_when_panel_disabled() -> None:
    """As System Builder wrote it for pantry button 2 (2026-12-01): flags bit 1."""
    image = _paired_panel().image()
    data = _document(image)
    assert _buttons(data)[1]["enable_when_panel_disabled"] is False
    _buttons(data)[1]["enable_when_panel_disabled"] = True
    result = compile_config(data, image)
    assert changes(image, result) == [Change(0x2189, b"\xfc")]
    shown = _buttons(_document(result))[1]
    assert (shown["flags"], shown["enable_when_panel_disabled"]) == (0xFC, True)


@pytest.mark.parametrize(
    ("key", "value", "change"),
    [
        # As System Builder wrote them on hall b3:54 (2026-11-30) and the
        # pantry sensor (2026-12-01).
        ("preset_fade_s", 3.0, Change(0x0A14, b"\x01\x2c")),
        ("ramp_down_level", "0x4b", Change(0x0A21, b"\x4b")),
        ("rc5_group", "B", Change(0x0A12, b"\x01")),
        # The rest as System Builder wrote them on the pantry sensor
        # (2026-12-01 12:03-12:04).
        ("switch_fade_s", 3.0, Change(0x0A1A, b"\x01\x2c")),
        ("ramp_fade_s", 4.0, Change(0x0A18, b"\x90")),
        ("ramp_wait_s", 0.7, Change(0x0A1C, b"\x46")),
        ("off_preset", 3, Change(0x0A20, b"\x03")),
        ("temperature_midpoint_c", 21, Change(0x0A1D, b"\x15")),
        ("enabled", False, Change(0x0A03, b"\xff")),
    ],
)
def test_compile_sensor_ir(key: str, value: object, change: Change) -> None:
    image = ir_sensor().image()
    data = _document(image)
    data["sensor"]["ir"][key] = value  # type: ignore[index]
    assert changes(image, compile_config(data, image)) == [change]


def test_sensor_ir_ramp_down_level_is_given_as_a_byte() -> None:
    image = ir_sensor().image()
    data = _document(image)
    data["sensor"]["ir"]["ramp_down_level"] = "30%"  # type: ignore[index]
    with pytest.raises(ConfigError, match="give a new level as a byte"):
        compile_config(data, image)
    data = _document(image)
    data["sensor"]["ir"]["rc5_group"] = "b"  # type: ignore[index]
    with pytest.raises(ConfigError, match="expected a letter"):
        compile_config(data, image)


def test_compile_day_rhythm_areas_in_either_place() -> None:
    image = ir_sensor().image()
    record = 0x90 + 0x1C + 14 * 22 + 6
    data = _document(image)
    data["sensor"]["day_rhythm_areas"][1] = 20  # type: ignore[index]
    assert changes(image, compile_config(data, image)) == [Change(record, b"\x14")]
    data = _document(image)
    _entry(data, 22)["area"] = 20
    assert changes(image, compile_config(data, image)) == [Change(record, b"\x14")]
    data["sensor"]["day_rhythm_areas"][1] = 21  # type: ignore[index]
    with pytest.raises(ConfigError, match=r"day_rhythm_areas\[1\]: 21 disagrees"):
        compile_config(data, image)


def _light_sensor(presets: int = 0) -> MemoryBuilder:
    """A sensor whose light section copies the pantry sensor's (2026-12-01).

    With `presets` closed-loop presets (each as System Builder's default),
    before the open-loop part.
    """
    builder = MemoryBuilder(device_code=0xB3, model_id=888, size=0x8000)
    builder.channels([(5, 0)] * 4)
    closed, records = 0x0620, 0x0630
    open_loop = records + 16 * presets
    builder.section(0x0600, DATA, b"", slot=5, size=open_loop + 0x10 - 0x0600)
    builder.put(0x0603, b"\xfb\xfc")
    builder.put(0x060A, bytes.fromhex("05 1e 00 10"))
    builder.put(0x0610, b"\x06\xfe" + closed.to_bytes(2) + open_loop.to_bytes(2))
    block = "dc 00 00 55 0f 0a 10 10 c8 c8 30 85 fc ff ff ff"
    builder.put(closed, bytes.fromhex(block))
    builder.put(closed + 2, bytes((presets,)))
    for index in range(presets):
        record = "fe 00 ff 00 ff 00 ff 00 01 90 02 58 01 b8 ff ff"
        builder.put(records + 16 * index, bytes.fromhex(record))
    builder.put(open_loop, b"\xfe\x00\x00" + (17000).to_bytes(2))
    return builder


def test_export_light_settings() -> None:
    light = _document(_light_sensor(1).image())["sensor"]["light"]  # type: ignore[index]
    assert {k: light[k] for k in ("reporting", "measurement", "control")} == {
        "reporting": False,
        "measurement": True,
        "control": True,
    }
    assert (light["presets_wraparound"], light["proceed_if_level_unknown"]) == (
        False,
        True,
    )
    assert (light["load_shedding"], light["dead_zone_lux"]) == (True, 100)
    assert light["day_rhythm_curve"] is None
    assert light["offset_rows"] == [
        {"enabled": False, "zero_level_pct": 79, "max_offset_pct": -19},
        {"enabled": False, "zero_level_pct": 79, "max_offset_pct": 53},
    ]
    assert light["closed_loop_presets"] == [
        {
            "preset": 1,
            "enabled": True,
            "target_lux": 400,
            "override_preset_level": False,
            "min_level_pct": 0,
            "max_level_pct": 100,
            "switch_off_allowed": True,
            "switch_off_lux": 600,
            "switch_on_allowed": True,
            "switch_on_lux": 440,
        }
    ]


@pytest.mark.parametrize(
    ("edit", "expected"),
    [
        # Each as System Builder wrote it on the pantry sensor (2026-12-01).
        ({"reporting": True}, [Change(0x0603, b"\xf9")]),
        ({"measurement": False}, [Change(0x0604, b"\xfd")]),
        ({"control": False}, [Change(0x0620, b"\xdd")]),
        ({"presets_wraparound": True}, [Change(0x0620, b"\xde")]),
        ({"proceed_if_level_unknown": False}, [Change(0x0620, b"\xcc")]),
        ({"load_shedding": False}, [Change(0x0620, b"\x5c")]),
        ({"dead_zone_lux": 120}, [Change(0x0625, b"\x0c")]),
        ({"day_rhythm_curve": 1}, [Change(0x062D, b"\x00")]),
    ],
)
def test_compile_light_settings(edit: Data, expected: list[Change]) -> None:
    image = _light_sensor().image()
    data = _document(image)
    data["sensor"]["light"].update(edit)  # type: ignore[index]
    result = compile_config(data, image)
    assert changes(image, result) == expected
    shown = _document(result)["sensor"]["light"]  # type: ignore[index]
    assert {k: shown[k] for k in edit} == edit


def test_compile_offset_rows() -> None:
    """As System Builder wrote them (2026-12-01 08:28:58 and 08:33:07)."""
    image = _light_sensor().image()
    data = _document(image)
    rows = data["sensor"]["light"]["offset_rows"]  # type: ignore[index]
    rows[0].update(enabled=True, max_offset_pct=19)
    assert changes(image, compile_config(data, image)) == [
        Change(0x0620, b"\xfc"),
        Change(0x062C, b"\xfd"),
    ]
    rows[0].update(zero_level_pct=90, max_offset_pct=-20)
    rows[1]["enabled"] = True
    assert changes(image, compile_config(data, image)) == [
        Change(0x0628, b"\xe4"),
        Change(0x062A, b"\x32"),
        Change(0x062C, b"\xff"),
    ]


def test_compile_closed_loop_presets() -> None:
    """As System Builder wrote them (2026-12-01 08:05:50 and 08:21:28)."""
    image = _light_sensor(1).image()
    data = _document(image)
    preset = data["sensor"]["light"]["closed_loop_presets"][0]  # type: ignore[index]
    preset["switch_on_allowed"] = False
    assert changes(image, compile_config(data, image)) == [Change(0x0631, b"\x04")]
    preset.update(
        switch_on_allowed=True,
        override_preset_level=True,
        min_level_pct=1,
        max_level_pct=99,
        target_lux=401,
        switch_off_lux=601,
        switch_on_lux=441,
    )
    result = compile_config(data, image)
    assert changes(image, result) == [
        Change(0x0630, b"\xfc"),
        Change(0x0632, b"\xfb\x02"),
        Change(0x0639, b"\x91"),
        Change(0x063B, b"\x59"),
        Change(0x063D, b"\xb9"),
    ]
    shown = _document(result)["sensor"]["light"]["closed_loop_presets"][0]  # type: ignore[index]
    assert (shown["min_level_pct"], shown["max_level_pct"]) == (1, 99)


def test_export_sensor_metrics() -> None:
    """A Motion Event Count, as System Builder added it (pantry sensor, 2026-12-01)."""
    builder = sensor()
    metric = bytes.fromhex("ff 00 13 01 2c 0e 10 01 2c") + b"\xff" * 7
    builder.section(0x1B00, DATA, b"", slot=8, size=0x30)
    builder.put(0x1B10, b"\x01\xff\x00\x01").put(0x1B20, metric)
    builder.section(0x1B80, DATA, b"", slot=9, size=0x10)  # the next section
    image = builder.image()
    data = _document(image)
    assert data["sensor"]["metrics"] == [  # type: ignore[index]
        {
            "type": "motion event count",
            "detection_s": 300,
            "reporting_s": 3600,
            "update_s": 300,
        }
    ]
    assert "metric: motion event count, detection 300 s, reporting every 3600 s" in (
        render(decode(image)).splitlines()
    )
    assert compile_config(data, image).data == image.data  # unchanged
    data["sensor"]["metrics"] = []  # type: ignore[index]
    removed = compile_config(data, image)
    assert decode(removed).metrics == []  # type: ignore[attr-defined]
    assert changes(image, removed) == [Change(0x1B02, b"\x20"), Change(0x1B13, b"\x00")]
    data["sensor"]["metrics"] = [  # type: ignore[index]
        {"type": "type 0x14", "detection_s": 60, "reporting_s": 300, "update_s": 60}
    ]
    added = decode(compile_config(data, image))
    assert added.metrics[0].type == 0x14  # type: ignore[attr-defined]
    data["sensor"]["metrics"][0]["type"] = "colour"  # type: ignore[index]
    with pytest.raises(ConfigError, match="expected one of motion event count"):
        compile_config(data, image)
    data["sensor"]["metrics"][0].update(type="motion event count", update_s=70000)  # type: ignore[index]
    with pytest.raises(ConfigError, match="70000 isn't from 0 to 65534"):
        compile_config(data, image)
    data["sensor"]["metrics"] = [data["sensor"]["metrics"][0] | {"update_s": 1}] * 20  # type: ignore[index]
    with pytest.raises(ConfigError, match="20 metrics don't fit"):
        compile_config(data, image)


# Edge cases of the 0.5.0 settings: left-out keys, bad values, devices
# without the parts a setting lives in.


def test_settings_left_out_inside_their_blocks_stay_as_they_are() -> None:
    image = _light_sensor(1).image()
    data = _document(image)
    light = data["sensor"]["light"]  # type: ignore[index]
    del light["day_rhythm_curve"], light["offset_rows"][0]["max_offset_pct"]
    del light["closed_loop_presets"][0]["min_level_pct"]
    assert compile_config(data, image).data == image.data
    del light["offset_rows"], light["closed_loop_presets"]
    assert compile_config(data, image).data == image.data
    panel_image = _features_panel().image()
    data = _document(panel_image)
    del data["panel"]["lightwash_area"]  # type: ignore[attr-defined]
    del data["channels"]
    for button in _buttons(data):
        del button["enable_when_panel_disabled"]
    assert compile_config(data, panel_image).data == panel_image.data
    data = _document(ir_sensor().image())
    del data["sensor"]["ir"]["ramp_down_level"], data["sensor"]["ir"]["rc5_group"]  # type: ignore[index]
    del data["sensor"]["ir"]["preset_fade_s"]  # type: ignore[index]
    assert compile_config(data, ir_sensor().image()).data == ir_sensor().image().data
    data = _document(temperature_panel().image())
    del data["panel"]["temperature"]["delta_c"]  # type: ignore[index]
    data["panel"]["temperature"]["flags"] = "0xfc"  # type: ignore[index]
    with pytest.raises(ConfigError, match="flags"):
        compile_config(data, temperature_panel().image())


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (
            lambda d: d["closed_loop_presets"][0].update(min_level_pct=101),
            "isn't from 0",
        ),
        (lambda d: d.update(day_rhythm_curve=0), "expected null or 1-255"),
        (lambda d: d.update(dead_zone_lux=125), "multiple of 10 lux"),
    ],
)
def test_bad_light_settings_are_refused(
    edit: Callable[[Data], None], message: str
) -> None:
    image = _light_sensor(1).image()
    data = _document(image)
    edit(data["sensor"]["light"])  # type: ignore[index]
    with pytest.raises(ConfigError, match=message):
        compile_config(data, image)


def test_light_settings_edge_values() -> None:
    image = _light_sensor(1).image()
    data = _document(image)
    light = data["sensor"]["light"]  # type: ignore[index]
    light["day_rhythm_curve"] = None  # already none: unchanged
    light["offset_rows"][0]["max_offset_pct"] = 0  # the sign stays
    light["closed_loop_presets"][0]["max_level_pct"] = 50
    result = compile_config(data, image)
    assert changes(image, result) == [
        Change(0x062A, b"\x00"),
        Change(0x0632, b"\x7f"),
    ]
    data = _document(result)
    data["sensor"]["light"]["closed_loop_presets"][0]["max_level_pct"] = 100  # type: ignore[index]
    assert changes(image, compile_config(data, result)) == [Change(0x062A, b"\x00")]


def test_bad_values_elsewhere_are_refused() -> None:
    image = _indicator_panel().image()
    data = _document(image)
    data["panel"]["indicators"][0]["fade_s"] = "slow"  # type: ignore[index]
    with pytest.raises(ConfigError, match="expected a number of seconds"):
        compile_config(data, image)
    image = _features_panel().image()
    data = _document(image)
    data["panel"]["lightwash_area"] = "pantry"  # type: ignore[index]
    with pytest.raises(ConfigError, match="lightwash_area: expected a whole number"):
        compile_config(data, image)
    data = _document(image)
    data["channels"].append({"index": 14, "area": 9})  # type: ignore[attr-defined]
    # A button's record (shown under the button): not a `channels` entry.
    with pytest.raises(ConfigError, match=r"can't write these \(yet\): channels"):
        compile_config(data, image)
    data = _document(image)
    _buttons(data)[0]["function"]["dynet_mute"] = "yes"  # type: ignore[index]
    with pytest.raises(ConfigError, match="dynet_mute 'yes' isn't true or false"):
        compile_config(data, image)
    data = _document(image)
    _buttons(data)[0]["function"]["join"] = 300  # type: ignore[index]
    with pytest.raises(ConfigError, match="join 300 isn't a number from 0 to 255"):
        compile_config(data, image)


def test_settings_without_a_channel_section() -> None:
    builder = MemoryBuilder(device_code=0xB3, model_id=888, size=0x8000)
    builder.section(0x50, DATA, SETTINGS, slot=1, size=0x33)
    image = builder.image()
    data = _document(image)
    assert "area_link_optional_opcodes" not in data["settings"]  # type: ignore[operator]
    data["settings"]["default_dynet2"] = False  # type: ignore[index]
    assert compile_config(data, image).data == image.data
    assert (
        "comms: area zero transmit off, default to DyNet2 off"
        in render(decode(image)).splitlines()
    )


def test_render_panel_settings_and_temperature() -> None:
    builder = _settings_panel()
    body = bytes.fromhex("0f" + "ff" * 12 + "01 fd 00 1e 03 84 02 ff")
    builder.section(0x0E30, 0x02, body, slot=9, size=0x20)
    builder.put(0x90 + 0x1C + 14 * 5 + 4, b"\xff")
    lines = render(decode(builder.image())).splitlines()
    assert "start-up preset: previous" in lines
    assert "start delay: 1 s" in lines
    assert (
        "comms: area zero transmit off, default to DyNet2 off, area link for "
        "optional opcodes on"
    ) in lines
    assert any(
        "control disabled, not answering requests, offset +1.5 °C" in line
        for line in lines
    )


def test_encode_refuses_settings_a_panel_has_no_place_for() -> None:
    image = _paired_panel().image()
    for name, value in (("proximity_timeout_s", 5), ("lightwash", True)):
        memory = decode(image)
        assert isinstance(memory, Panel)
        setattr(memory, name, value)
        with pytest.raises(EncodeError, match="the panel has no"):
            encode(memory, image)
    builder = MemoryBuilder().section(0x0E30, 0x02, TEMPERATURE, slot=9, size=0x20)
    image = builder.image()
    memory = decode(image)
    assert isinstance(memory, Panel)
    assert memory.temperature is not None
    assert memory.temperature.respond is None
    memory.temperature = replace(memory.temperature, respond=False)
    with pytest.raises(EncodeError, match="no temperature channel record"):
        encode(memory, image)


def test_more_left_out_and_missing_parts() -> None:
    image = temperature_panel().image()
    data = _document(image)
    temperature = data["panel"]["temperature"]  # type: ignore[index]
    del temperature["control"], temperature["respond"]
    assert compile_config(data, image).data == image.data
    data["panel"] = None  # the panel's settings are required
    with pytest.raises(ConfigError, match="panel"):
        compile_config(data, image)
    bare = MemoryBuilder().section(0x0E30, 0x02, TEMPERATURE, slot=9, size=0x20)
    image = bare.image()
    data = _document(image)
    assert data["panel"]["temperature"]["respond"] is None  # type: ignore[index]
    assert compile_config(data, image).data == image.data


def test_relay_controller_settings_and_channels() -> None:
    builder = MemoryBuilder(device_code=0x4C, model_id=949, size=0x8000)
    builder.channels([(1, n) for n in range(13)])
    blank_delay = bytearray(SETTINGS)
    blank_delay[7:10] = b"\xff\xff\xff"
    builder.section(0x50, DATA, bytes(blank_delay), slot=1, size=0x33)
    image = builder.image()
    data = _document(image)
    assert data["settings"]["start_delay_s"] is None  # type: ignore[index]
    assert "startup_preset" not in data["settings"]  # type: ignore[operator]
    assert data["channels"] == [  # the record after the 12 outputs: no role
        {"index": 12, "area": 1, "channel": 12, "join": 0xFF}
    ]
    assert not any(
        line.startswith("start delay") for line in render(decode(image)).splitlines()
    )


OUTPUT_RECORD_BYTES = bytes.fromhex("ff 00 00 fe 00 00 00 00 ff ff") + b"\xff" * 6


def _relays_with_outputs() -> MemoryBuilder:
    """Relay controller with output records in slot 4, laid out as Relays 2's."""
    builder = _relay_controller()
    builder.section(0x0430, DATA, b"", slot=4, size=0x20 + 16 * 12)
    builder.put(0x0440, b"\x02\xff\x00\x0c")
    for index in range(12):
        builder.put(0x0450 + 16 * index, OUTPUT_RECORD_BYTES)
    builder.put(0x0450 + 8, b"\x05\x10").put(0x0510, b"DS ex fan\x00")
    return builder.section(0x50, DATA, SETTINGS, slot=1, size=0x33)


def test_export_relay_outputs() -> None:
    outputs = _document(_relays_with_outputs().image())["relay_controller"]["outputs"]  # type: ignore[index]
    assert outputs[0] == {
        "number": 1,
        "area": 111,
        "channel": 1,
        "join": 0xFF,
        "name": "DS ex fan",
        "switching": False,
        "min_level_pct": 0,
        "max_level_pct": 100,
        "on_delay_s": 0,
        "off_delay_s": 0,
    }
    assert outputs[11]["name"] is None


@pytest.mark.parametrize(
    ("key", "value", "change"),
    [
        # As System Builder wrote them for Relays 2's output 12 (2026-12-01).
        ("min_level_pct", 10, Change(0x0502, b"\x19")),
        ("max_level_pct", 90, Change(0x0503, b"\xe4")),
        ("on_delay_s", 2, Change(0x0505, b"\x02")),
        ("off_delay_s", 3, Change(0x0507, b"\x03")),
        ("switching", True, Change(0x0500, b"\xfe")),
    ],
)
def test_compile_relay_output(key: str, value: object, change: Change) -> None:
    image = _relays_with_outputs().image()
    data = _document(image)
    data["relay_controller"]["outputs"][11][key] = value  # type: ignore[index]
    result = compile_config(data, image)
    assert changes(image, result) == [change]
    assert _document(result)["relay_controller"]["outputs"][11][key] == value  # type: ignore[index]
    data["relay_controller"]["outputs"][11]["max_level_pct"] = 100  # type: ignore[index]
    assert decode(compile_config(data, image)).outputs[11].max_level == 0xFE  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("key", "value", "change"),
    [
        # As System Builder wrote them on Relays 2 (2026-12-01).
        ("area_zero_transmit", True, Change(0x70, b"\x03")),
        ("default_dynet2", True, Change(0x61, b"\xfe")),
    ],
)
def test_compile_relay_settings(key: str, value: object, change: Change) -> None:
    image = _relays_with_outputs().image()
    data = _document(image)
    data["settings"][key] = value  # type: ignore[index]
    assert changes(image, compile_config(data, image)) == [change]


def test_relay_output_without_a_record() -> None:
    image = _relay_controller().image()
    data = _document(image)
    assert "switching" not in data["relay_controller"]["outputs"][0]  # type: ignore[index]
    memory = decode(image)
    assert isinstance(memory, RelayController)
    memory.outputs[0] = replace(memory.outputs[0], switching=True)
    with pytest.raises(EncodeError, match="output 1: it has no settings record"):
        encode(memory, image)


def test_compile_button_join() -> None:
    """Button 3's join, as System Builder wrote it on the pantry (2026-12-01)."""
    image = _paired_panel().image()
    data = _document(image)
    assert _buttons(data)[2]["join"] == 0xFF
    _buttons(data)[2]["join"] = 0x0F
    result = compile_config(data, image)
    assert changes(image, result) == [
        Change(0x0195, b"\x0f"),
        Change(0x06D5, b"\x0f"),
    ]
    assert _buttons(_document(result))[2]["join"] == 0x0F
    del _buttons(data)[2]["join"]  # left out: stays as it is
    assert compile_config(data, image).data == image.data


def _programs(memory: object) -> list[object]:
    assert isinstance(memory, Sensor)
    return [(p.on_motion, p.on_no_motion) for p in memory.presets]


def test_resize_motion_presets() -> None:
    """Add a preset (blank) and remove presets from the end; programs move along."""
    image = sensor().image()
    before = decode(image)
    data = _document(image)
    data["sensor"]["presets"].append({"preset": 5, "enabled": False})  # type: ignore[index]
    grown = decode(compile_config(data, image))
    assert isinstance(grown, Sensor)
    assert len(grown.presets) == 5
    assert grown.presets[4].blank
    assert [
        [i.raw for i in p or []]
        for pair in _programs(grown)[:4]
        for p in pair  # type: ignore[attr-defined]
    ] == [[i.raw for i in p or []] for pair in _programs(before) for p in pair]  # type: ignore[attr-defined]
    data = _document(image)
    del data["sensor"]["presets"][2:]  # type: ignore[index]
    shrunk = decode(compile_config(data, image))
    assert isinstance(shrunk, Sensor)
    assert len(shrunk.presets) == 2


def test_resize_light_bands() -> None:
    image = sensor().image()
    data = _document(image)
    bands = data["sensor"]["light"]["bands"]  # type: ignore[index]
    bands.append({"number": 2, "low_lux": 0, "high_lux": 65535, "actions": None})
    grown = decode(compile_config(data, image))
    assert isinstance(grown, Sensor)
    assert grown.light is not None
    assert [(b.low_lux, b.high_lux) for b in grown.light.bands] == [
        (0, 100),
        (100, 0xFFFF),
        (0, 0xFFFF),
    ]
    assert grown.light.bands[0].actions is not None
    del bands[1:]
    shrunk = decode(compile_config(data, image))
    assert isinstance(shrunk, Sensor)
    assert shrunk.light is not None
    assert len(shrunk.light.bands) == 1


def test_resize_closed_loop_presets_moves_the_open_loop_part() -> None:
    image = _light_sensor().image()
    data = _document(image)
    data["sensor"]["light"]["closed_loop_presets"].append({"preset": 1})  # type: ignore[index]
    result = compile_config(data, image)
    assert result.data[0x0614:0x0616] == b"\x06\x40"  # the open-loop pointer
    assert result.data[0x0630:0x0640] == bytes.fromhex(
        "fe 00 ff 00 ff 00 ff 00 01 90 02 58 01 b8 ff ff"
    )
    light = _document(result)["sensor"]["light"]  # type: ignore[index]
    assert light["closed_loop_presets"][0]["target_lux"] == 400
    assert light["open_loop_update_ms"] == 17000
    data = _document(_light_sensor(1).image())
    data["sensor"]["light"]["closed_loop_presets"] = []  # type: ignore[index]
    smaller = compile_config(data, _light_sensor(1).image())
    assert smaller.data[0x0614:0x0616] == b"\x06\x30"


def test_resizing_needs_the_usual_layout() -> None:
    builder = _light_sensor()
    builder.put(0x0614, b"\x06\x50")  # open loop not right after the presets
    builder.put(0x0650, b"\xfe\x00\x00" + (17000).to_bytes(2))
    image = builder.image()
    data = _document(image)
    data["sensor"]["light"]["closed_loop_presets"].append({"preset": 1})  # type: ignore[index]
    with pytest.raises(ConfigError, match="don't follow the closed-loop presets"):
        compile_config(data, image)


@pytest.mark.parametrize(
    "resize", [resize_sensor_presets, resize_light_bands, resize_closed_loop_presets]
)
def test_resizers_need_their_sections(resize: Callable[[Image, int], Image]) -> None:
    image = MemoryBuilder(device_code=0xB3, model_id=888, size=0x8000).image()
    with pytest.raises(LinkError, match="the sensor has no"):
        resize(image, 1)
