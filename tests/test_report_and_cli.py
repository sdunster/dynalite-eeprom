import io
import json
from pathlib import Path

import pytest

from dynalite_eeprom import (
    Channel,
    End,
    PresetToArea,
    Unknown,
    decode,
    describe,
    render,
    to_data,
)
from dynalite_eeprom.cli import EXIT_ERROR, EXIT_OK, main, run
from dynalite_eeprom.program import (
    Branch,
    Delay,
    Op,
    Operand,
    RampToLevel,
    RunLocalTask,
    SendPacket,
)

from .builder import END, MemoryBuilder
from .test_devices import PACKET, cascading_panel, panel, sensor, temperature_panel


def test_describe_resolves_channels() -> None:
    channels = [Channel(index=0, area=5, channel=0, raw=b""), Channel(1, 27, 3, b"")]
    ramp = RampToLevel(
        address=0, raw=b"", join=0xFF, channel=1, level=0x19, time_ms=5000
    )
    assert describe(ramp, channels) == (
        "ramp area 27 channel 3 to 10% over 5 s, join 0xff"
    )
    assert describe(ramp) == "ramp logical channel 1 to 10% over 5 s, join 0xff"
    assert describe(End(address=0, raw=b"\x00")) == "end"
    lda = Op(address=0, raw=b"", mnemonic="LDA", operand=Operand("port", 0x1A, 0))
    assert describe(lda, channels) == "LDA port 0x1a of area 5 all channels"
    port_without_channel = Operand("port", 0x1A)
    assert describe(
        Op(address=0, raw=b"", mnemonic="LDA", operand=port_without_channel)
    ) == ("LDA port 0x1a of logical channel -1")
    assert (
        describe(
            Op(address=0, raw=b"", mnemonic="CMP", operand=Operand("immediate", 4))
        )
        == "CMP #4"
    )
    assert (
        describe(Op(address=0, raw=b"", mnemonic="STA", operand=Operand("memory", 2)))
        == "STA ~2"
    )
    assert describe(Op(address=0, raw=b"", mnemonic="INC", operand=None)) == "INC"
    assert (
        describe(Branch(address=0, raw=b"", mnemonic="BRZ", target=0x44EA))
        == "BRZ 0x44ea"
    )
    assert describe(Delay(address=0, raw=b"", ms=2500)) == "delay 2.5 s"
    assert describe(Unknown(address=0, raw=b"\xab\xff")) == "unknown: ab ff"
    action = PresetToArea(address=0, raw=b"", join=0xFF, area=93, preset=1, fade_ms=0)
    assert describe(action) == (
        "recall preset 1 on area 93 (preset to area), fade 0 s, join 0xff"
    )
    assert describe(RunLocalTask(address=0, raw=b"", task=0)) == "run local task 1"


def test_describe_packets() -> None:
    preset_9 = bytes.fromhex("1c 05 64 00 00 01 ff")
    assert describe(SendPacket(address=0, raw=b"", packet=preset_9)) == (
        "send 1c 05 64 00 00 01 ff  (area 5: preset 9, fade 2 s, join 0xff)"
    )
    level = bytes.fromhex("1c 13 80 81 ff 23 ff")
    assert describe(SendPacket(address=0, raw=b"", packet=level)) == (
        "send 1c 13 80 81 ff 23 ff  (area 19 channel 2: 50%, fade 0.7 s, join 0xff)"
    )
    for packet, text in [
        ("1c 13 02 72 c0 0a ff", "area 19 channel 3: 25%, fade 10 s, join 0xff"),
        ("1c 13 ff 71 01 05 ff", "area 19 all channels: 100%, fade 0.5 s, join 0xff"),
        ("1c 13 0a 17 00 00 ff", "area 19: Panic, fade 0.2 s"),
        ("1c 13 00 66 00 00 ff", "area 19: SaveCurrentPreset"),
        ("1c 13 ff 31 00 00 ff", "area 19: OccupancySuspend"),
        ("1c 13 ff 11 00 01 ff", "area 19: PEResume"),
    ]:
        described = describe(
            SendPacket(address=0, raw=b"", packet=bytes.fromhex(packet))
        )
        assert described == f"send {packet}  ({text})"
    physical = bytes.fromhex("5c dc 5a 10 01 00 00")
    assert describe(SendPacket(address=0, raw=b"", packet=physical)) == (
        "send 5c dc 5a 10 01 00 00"
    )
    other_opcode = bytes.fromhex("1c 05 00 15 00 00 ff")
    assert describe(SendPacket(address=0, raw=b"", packet=other_opcode)) == (
        "send 1c 05 00 15 00 00 ff"
    )


def test_render_panel() -> None:
    text = render(decode(panel().stamp(0x0392FFD5).image()))
    lines = text.splitlines()
    assert (
        lines[0]
        == "device 0xfd box 7 'Hall': model 864, firmware 3.23, PCB 2.3, 64 KiB read"
    )
    assert lines[1] == "programmed: 2026-11-26 01:03:17 UTC"
    assert "button 1 (On):" in lines
    assert (
        "    0x219b  recall preset 1 on area 5 all channels, fade 2 s, join 0xff"
        in lines
    )
    assert "  on hold:" in lines
    assert "indicator 1: mode 0x30, preset 1" in lines
    assert "indicator 2: mode 0xff, LED disabled, never lights" in lines
    assert "  task 1" in lines
    assert any(line.startswith("text sub-section at 0x") for line in lines)


def test_render_button_without_programs() -> None:
    builder = MemoryBuilder()
    builder.buttons(0x2150, [[None]])
    assert "  no programs" in render(decode(builder.image())).splitlines()


def test_render_sensor_relay_gateway_and_notes() -> None:
    text = render(decode(sensor().image()))
    assert "programmed: no stamp" in text
    assert "motion LED: on" in text
    assert "no-motion timeout: 300 s" in text
    lines = text.splitlines()
    assert "preset 1: disabled" in lines
    assert "light reporting: every 5-30 s, on a change of 16 lux" in lines
    assert (
        "closed loop: update every 17 s, switch off after 15 min of daylight, "
        "steps down 16 / up 16"
    ) in lines
    assert "open loop: enabled, update every 17 s, 2 band(s)" in lines
    assert "  band 0: 0-100 lux" in lines
    assert "  band 1: 100-65535 lux" in lines
    assert "preset 3: flags 0xfe, timeout 30 s" in lines
    assert (
        "    0x025c  recall preset 3 on area 26 all channels, fade 5 s, join 0xff"
        in lines
    )
    assert "  on motion: no action" in lines
    assert "preset 4: flags 0xee, timeout global" in lines
    bare = render(decode(MemoryBuilder(device_code=0xB3, size=0x8000).image()))
    assert "motion LED: unknown" in bare

    relay = MemoryBuilder(device_code=0x4C, model_id=949, size=0x8000)
    relay.channels([(111, 1)] + [(1, 2)] * 11)
    relay.text(0x2D00, {"A111": "Exhaust fan"})
    lines = render(decode(relay.image())).splitlines()
    assert "output 1: area 111 channel 1 (Exhaust fan)" in lines
    assert "output 2: area 1 channel 2" in lines

    gateway = MemoryBuilder(device_code=0xDC)
    gateway.text(0x2370, {"T1": "Bye"})
    gateway.tasks(19, 0x1600, [PACKET + b"\x00"])
    assert "  task 1 (Bye)" in render(decode(gateway.image())).splitlines()

    unknown = render(decode(MemoryBuilder(device_code=0x64).image()))
    assert unknown.endswith("note: layout of device code 0x64 isn't known")


def test_to_data() -> None:
    data = to_data(decode(panel().stamp(1).image()))
    assert isinstance(data, dict)
    assert data["type"] == "Panel"
    assert "sections" not in data
    assert data["stamp"] == "2025-01-01T00:00:01+00:00"
    header = data["header"]
    assert isinstance(header, dict)
    assert header["type"] == "Header"
    json.dumps(data)  # everything is JSON-ready
    assert to_data((b"\x01", 2)) == ["01", 2]


@pytest.fixture
def dumps(tmp_path: Path) -> tuple[Path, Path]:
    first, second = tmp_path / "panel.bin", tmp_path / "sensor.bin"
    first.write_bytes(panel().image().data)
    second.write_bytes(sensor().image().data)
    return first, second


def test_cli_text(dumps: tuple[Path, Path]) -> None:
    out, err = io.StringIO(), io.StringIO()
    assert run([str(dumps[0])], out, err) == EXIT_OK
    assert out.getvalue().startswith("device 0xfd box 7 'Hall'")
    out = io.StringIO()
    assert run([str(p) for p in dumps], out, err) == EXIT_OK
    assert out.getvalue().startswith(f"== {dumps[0]}\n")
    assert err.getvalue() == ""


def test_cli_json(dumps: tuple[Path, Path]) -> None:
    out = io.StringIO()
    assert run(["--json", str(dumps[1])], out, io.StringIO()) == EXIT_OK
    (result,) = json.loads(out.getvalue())
    assert result["file"] == str(dumps[1])
    assert result["memory"]["type"] == "Sensor"


def test_cli_errors(tmp_path: Path, dumps: tuple[Path, Path]) -> None:
    short = tmp_path / "short.bin"
    short.write_bytes(b"\xfd")
    out, err = io.StringIO(), io.StringIO()
    status = run([str(tmp_path / "missing.bin"), str(short), str(dumps[0])], out, err)
    assert status == EXIT_ERROR
    assert err.getvalue().count("dynalite-eeprom: ") == 2
    assert "device 0xfd box 7" in out.getvalue()


def test_main(monkeypatch: pytest.MonkeyPatch, dumps: tuple[Path, Path]) -> None:
    monkeypatch.setattr("sys.argv", ["dynalite-eeprom", str(dumps[1])])
    with pytest.raises(SystemExit) as exit_info:
        main()
    assert exit_info.value.code == EXIT_OK


def test_undecoded_text_never_appears_in_output() -> None:
    gateway = MemoryBuilder(device_code=0xDC)
    gateway.text(0x2370, {"D": "Gateway"}, extra=[b"\x01\x00\x0csecret-key=="])
    memory = decode(gateway.image())
    assert "secret" not in render(memory)
    assert "secret" not in json.dumps(to_data(memory))
    assert memory.other_text_sections


def test_render_persistent_memory() -> None:
    builder = panel()
    builder.section(0xFED0, 0x01, b"", slot=17, size=0x120)
    builder.put(0xFEF0, b"\xa5").put(0xFEF1, b"\x01")
    builder.text(0x3A00, {"PMN0": "index 0"})
    lines = render(decode(builder.image())).splitlines()
    assert "$0 = 0xa5 (index 0)" in lines
    assert "$1 = 0x01" in lines


def test_render_listeners() -> None:
    panel_ = MemoryBuilder()
    panel_.tasks(
        11,
        0x4400,
        [END],
        listeners=[
            bytes.fromhex("ff 10 01 15 1c f1 0a 00 00 00 ff"),
            bytes.fromhex("ff 10 02 35 1c f2 0a 01 00 00 01"),
            bytes.fromhex("ff 10 03 25 1c f3 ff 63 ff ff ff"),
            bytes.fromhex("ff 13 06 ff 00 00 81"),
        ],
    )
    lines = render(decode(panel_.image())).splitlines()
    assert "listeners:" in lines
    assert "  start task 1 on 1c f1 x 00 x 00 x  (area 241 preset 1, any join)" in lines
    assert (
        "  start task 2 on 1c f2 x 01 x 00 01  (area 242 preset 2, join 0x01)" in lines
    )
    assert "  start task 3 on 1c f3 x 63 x x ff  (packet pattern)" in lines
    assert any(
        line.startswith("  start text task 6 on text pattern, raw ff 13")
        for line in lines
    )

    gateway = MemoryBuilder(device_code=0xDC)
    gateway.tasks(
        19, 0x1600, [END], listeners=[bytes.fromhex("ff 10 01 07 5c ee 07 10")]
    )
    text = render(decode(gateway.image()))
    assert "  start task 1 on 5c ee 07 10 x x x  (packet pattern)" in text


def test_render_area_cascading() -> None:
    text = render(decode(cascading_panel().image()))
    assert (
        "area cascading unoccupied: area 20 all channels at presets 3 after 60 s:"
        in text
    )
    assert "area cascading occupied: area 20 all channels at presets 4:" in text
    assert (
        "area cascading child: area 20 all channels, occupied at presets 1-3, 5-7, "
        "heartbeat every 30 s to parent area 19 all channels"
    ) in text


def test_render_panel_temperature() -> None:
    text = render(decode(temperature_panel().image()))
    assert (
        "temperature: broadcast on, every 30-900 s on a change of 0.2 °C (flags 0xfc)"
        in text
    )


def test_render_proximity_timeout() -> None:
    body = bytes.fromhex("ff" * 13 + "01 fe 0e 80 0e f6 00 05")
    builder = panel().section(0x0E60, 0x01, body, slot=6, size=0xB4)
    assert "proximity timeout: 5 s" in render(decode(builder.image()))


def test_render_lightwash() -> None:
    body = bytes.fromhex("ff" * 13 + "01 ff ff 00 02 ff ff ff ff ff")
    builder = panel().section(0x0FC0, 0x01, body, slot=5, size=0x22)
    assert "lightwash: off" in render(decode(builder.image()))
    builder.put(0x0FD9, b"\xfe")
    assert "lightwash: on" in render(decode(builder.image()))
